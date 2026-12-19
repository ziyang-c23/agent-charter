import json
import re
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path

from agent_charter.engine.instructions import managed, expected
from agent_charter.store.config import DEFAULTS, policy_at
from agent_charter.core.types import Finding
from agent_charter.engine import gates
from agent_charter.core import rules

LANG = DEFAULTS["instructions"]


def recent(at, hours=48):
    now = datetime.now().astimezone()
    return bool(at and now - timedelta(hours=hours) <= datetime.fromisoformat(at).astimezone() <= now)


def history(ctx, key, cutoff):
    alerts, info = [], []
    boundary = date.fromisoformat(cutoff[:10]) if cutoff else None
    policy = getattr(ctx.members, "policy", None)
    for fields, _ in ctx.runs.values():
        ident = fields["id"]
        closed = fields["status"] == "closed"
        day = fields.get("closed_at", "")
        finished = fields.get("finished_at") or day
        try:
            historical = (closed and boundary and day and date.fromisoformat(day) < boundary
                          and datetime.fromisoformat(finished).date() < boundary)
        except ValueError:
            historical = False
        def report(message):
            finding = Finding(key, message, bool(historical))
            (info if finding.historical else alerts).append(finding.message)

        if key == "W2" and fields.get("kind") == "research" and (not closed or recent(finished)):
            models = fields.get("research_models", "").split(",")
            models.extend(fields.get(k, "") for k in ("author_model", "reviewer_model"))
            families = set(map(rules.model_family, models)) - {""}
            minimum = (policy or policy_at(ctx.base.parent)).min_model_families
            if len(families) < minimum:
                report(f"{ident} missing {minimum} recorded model families")
        if key == "W3" and gates.code_run(fields) and (not closed or recent(finished)):
            if (fields.get("review") in ("pass", "reject")
                    and gates.restricted(ctx.members, fields.get("reviewer", ""))
                    and not fields.get("role_override_reason", "").strip()):
                report(ident + " sentinel code review")
            for actor in fields.get("retested_by", "").split(","):
                if actor and gates.restricted(ctx.members, actor):
                    report(f"{ident} restricted repeat test by {actor}")
        if key == "W4" and rules.fingerprint_drift(fields):
            report(ident + " reviewed and delivered fingerprints differ")
    return alerts, info


def membership(ctx, check):
    allowed = check.get("allowed_members", {}).get(ctx.base.parent.name)
    for member in (ctx.members or {}).values():
        if allowed is not None and member.status == "active" and member.id not in allowed:
            yield "unauthorized active member " + member.id


NEGATED = re.compile(LANG["negated"], re.I)
REFERENCES = re.compile(
    r"\]\(([^)\s#]+)(?:#[^)]*)?\)|"
    r"`((?:~|\.{1,2})/[^`#]+)(?:#[^`]*)?`|"
    r"(?<![\w./:~-])((?:~|\.{1,2}|[\w.-]+)/[\w./-]+\.[a-zA-Z0-9]+)(?![\w/-])", re.ASCII
)


def local_references(line):
    # Prefer the full Markdown target over an embedded filename. Leave the
    # label and any arguments visible to the deprecated-token check.
    for match in REFERENCES.finditer(line):
        start, stop = match.span(match.lastindex)
        value = line[start:stop]
        if match.lastindex == 2 and re.search(r"\s+-", value):
            value = value.split()[0]
        if value.strip() and ":" not in value:
            yield start, start + len(value), value


def instruction_issues(root, tokens, repo_name=None, path=None, primary=None):
    path = path or root / "AGENTS.md"
    if path.is_symlink():
        yield str(path) + " unexpected link"
        return
    if not path.is_file():
        return
    fence = ""
    for number, line in enumerate(path.read_text().splitlines(), 1):
        marker = re.match(r"\s*(`{3,}|~{3,})", line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence):
                fence = ""
            continue
        if fence or NEGATED.search(line):
            continue
        line = re.sub(r"(?:[a-z]+://|www\.)[^\s)`]+|[^\s`]*(?:<[^>]+>|\{[^}]+\}|(?<!\*)\*(?!\*))[^\s`]*", "", line, flags=re.I)
        line = re.split(LANG["examples"], line, maxsplit=1, flags=re.I)[0]
        label = f"{path}:{number} "
        visible = list(line)
        missing = set()
        for start, stop, value in local_references(line):
            relative = Path(value.removeprefix((repo_name or root.name) + "/")).expanduser()
            found = (root / relative).exists()
            # Only machine-local references in a linked checkout's AGENTS
            # may use the primary checkout. Never hide a deleted source file.
            if (not found and primary and path == root / "AGENTS.md" and ".." not in relative.parts
                    and (relative == Path("hosts/local.md") or relative.parts[:1] == (".charter",))):
                found = (primary / relative).exists()
            if found:
                visible[start:stop] = " " * (stop - start)
            else:
                missing.add(value)
        prose = "".join(visible).casefold()
        for token in tokens:
            if token.casefold() in prose:
                yield label + "deprecated instruction token " + token
        for value in sorted(missing):
            yield label + "missing local reference " + value


def instructions(ctx, check, bots_dir, checkout=None, repositories=(), first=lambda key: True):
    root = ctx.base.parent
    instruction_root = checkout or root
    for folder in dict.fromkeys([instruction_root, *(Path(p).expanduser() for p in repositories)]):
        if folder == root and instruction_root != root:
            continue
        if first(("W6", folder)):
            name = root.name if folder == instruction_root else folder.name
            primary = root if folder == instruction_root and instruction_root != root else None
            yield from instruction_issues(folder, check["deprecated_memory_tokens"], name, primary=primary)
    if managed(instruction_root):
        target = instruction_root / "AGENTS.md"
        if target.is_symlink() or not target.is_file() or target.read_bytes() != expected(instruction_root).encode():
            yield "AGENTS.md drift"
    directories = [root, ctx.base / "bots"]
    if bots_dir:
        directories.append(Path(bots_dir).expanduser())
    files = set()
    for folder in directories:
        for name in ("MEMORY.md", "SOUL.md"):
            files.add(folder / name)
            if folder != root:
                files.update(folder.glob("*/" + name))
    for path in sorted(files):
        if not path.is_file() or path.is_symlink() or not first(("W6-bot", path.resolve())):
            continue
        data = path.read_text()
        if path.name == "SOUL.md":
            yield from instruction_issues(path.parent, check["deprecated_memory_tokens"], path=path)
            if re.search(
                r"(?:gpt|claude|gemini|o[134])-(?:\w+-)?\d|" + LANG["temporary"],
                data,
                re.I,
            ):
                yield str(path) + " hardcoded model or temporary authorization"
        else:
            if (
                len(data.encode()) > check["memory_max_bytes"]
                or len(re.findall(r"^\s*(?:[-*+] |\d+\. |## )", data, re.M)) > check["memory_max_entries"]
            ):
                yield str(path) + " memory budget exceeded"
            for line in data.splitlines():
                if not NEGATED.search(line) and re.search(r"(?:gpt|claude|gemini|o[134])-(?:\w+-)?\d", line, re.I):
                    yield str(path) + " hardcoded model"
                for token in (*check["deprecated_memory_tokens"], "L3/L4"):
                    if token.casefold() in line.casefold() and not NEGATED.search(line):
                        yield str(path) + " deprecated memory token"


def probes(config):
    alerts, info = [], []
    for probe in config["check"].get("extra_probes", []):
        try:
            result = subprocess.run(
                [str(Path(p).expanduser()) for p in probe["command"]],
                capture_output=True,
                timeout=15,
                check=True,
            )
            obj = json.loads(result.stdout)
            alerts.extend(obj["workflow_alerts"])
            info.extend(obj["hygiene_info"])
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            alerts.append("probe failed: " + probe["name"])
    return alerts, info
