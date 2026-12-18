import json
import re
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path

from agent_charter.bootstrap.render import managed, expected
from agent_charter.foundation.config import cutover
from agent_charter.workflow.ledger import gates, rules, runs


def waiting(ctx, coordinator, cutoff=""):
    boundary = cutover(cutoff)
    alerts, info = [], []
    blocked = {
        r["item"]
        for r in runs.auto_blocked(
            {p: v for p, v in ctx.runs.items() if v[0]["id"] == "item" + v[0].get("source", "")[5:]}
        )
        if r["reason"] == "needs_you"
    }
    for fields, body in ctx.runs.values():
        if fields["owner"].casefold() == coordinator.casefold():
            continue
        if fields["status"] in rules.OPEN and (
            fields.get("orca_status") == "needs_you"
            or not fields.get("orca_status")
            and fields["id"] in blocked
        ):
            alerts.append(fields["id"] + " needs_you")
        else:
            times = re.findall(
                r"^- (\d{4}-\d\d-\d\d \d\d:\d\d(?::\d\d)?) .*Orca status: .* \(needs_you\)", body, re.M
            )
            latest = max((datetime.fromisoformat(at).astimezone() for at in times if recent(at, 24)), default=None)
            if latest:
                target = alerts if boundary and latest >= boundary else info
                target.append(fields["id"] + " entered needs_you")
    return alerts, info


def recent(at, hours=48):
    now = datetime.now().astimezone()
    return bool(at and now - timedelta(hours=hours) <= datetime.fromisoformat(at).astimezone() <= now)


ACTOR = re.compile(rf"(?<![a-z0-9_-])(?:[a-z0-9_-]+-)?(?:{gates.SENTINEL_SHORT}|sentinel)(?![a-z0-9_-])|哨兵", re.I)
ACTION = re.compile(
    r"复测|重跑|复跑|回归|审验|审签|签核|复核|评审|审查代码|代码审查|\b(?:retest|rerun|reran|review)(?:ed|ing|s)?\b",
    re.I,
)
POLICY = re.compile(
    r"规则|政策|纠偏|讨论|修订|剔除|移除|取消|禁止|不|勿|严禁|未|无需|没有|沿用|待回报|已派|已请|建议|"
    r"停止|避免|制止|杜绝|撤销|严令|约束|拒绝|尚待|计划|要求|拟议|"
    r"\b(?:policy|prohibit\w*|forbid\w*|never|not|no|without|avoid|should|must|discuss\w*)\b",
    re.I,
)


RESULT = re.compile(r"已|通过|发现|阻断|完成|pass|fail|ran|tested|reviewed", re.I)


def sentinel_action(members, writer, text):
    own = gates.sentinel(members, writer)
    for clause in re.split(r"[，,。；;！？]|\.\s+", text):
        clause = re.sub(r"(?:^|\s)[^\s/]*[/][^\s]*", "", clause)
        for action in ACTION.finditer(clause):
            before = clause[: action.start()]
            after = clause[action.end() :]
            if POLICY.search(before) or re.match(
                r"单|规则|政策|权限|职责|机制|流程|边界|要求|禁令|\s+(?:policy|is forbidden)", after
            ):
                continue
            if own:
                return True
            for actor in ACTOR.finditer(before):
                if action.start() - actor.end() <= 32 and RESULT.search(clause[actor.end() :]):
                    return True
    return False


def history(ctx, key, cutoff):
    alerts, info = [], []
    boundary = date.fromisoformat(cutoff[:10]) if cutoff and key in ("W2", "W3", "W4") else None
    for fields, body in ctx.runs.values():
        ident = fields["id"]
        closed = fields["status"] == "closed"
        day = fields.get("closed_at", "")
        finished = fields.get("finished_at") or day
        try:
            historical = (closed and boundary and day and date.fromisoformat(day) < boundary
                          and datetime.fromisoformat(finished).date() < boundary)
        except ValueError:
            historical = False
        target = info if historical else alerts
        if key == "W2" and (fields["status"] in rules.OPEN or closed and recent(finished)):
            if re.search(r"调研|research|survey", fields["title"], re.I):
                text = " ".join([body, fields.get("author_model", ""), fields.get("reviewer_model", "")])
                families = {
                    rules.model_family(m)
                    for m in re.findall(r"(?:gpt|gemini|claude|o[134])-[\w.-]+", text, re.I)
                }
                if len(families - {""}) < 3:
                    target.append(ident + " missing three recorded model families")
        if key == "W3" and gates.code_run(fields):
            override = fields.get("role_override_reason")
            reviewer = fields.get("reviewer", "")
            signed = fields.get("review") in ("pass", "reject") and gates.sentinel(ctx.members, reviewer)
            if signed and not override and (not closed or recent(finished)):
                target.append(ident + " sentinel code review")
            for line in body.splitlines():
                match = re.match(r"^- (\d{4}-\d\d-\d\d \d\d:\d\d) \[([\w-]+)\] (.*)", line)
                if not match or not recent(match[1]):
                    continue
                if match[2] == reviewer and (signed or override) and match[3].startswith("Review: "):
                    continue
                if sentinel_action(ctx.members, match[2], match[3]):
                    target.append(f"{ident} sentinel code audit or repeat test at {match[1]}")
        if (
            key == "W4"
            and (closed or any(fields.get(k) for k in ("commit", "subrepo_commits", "artifact_sha256")))
            and fields.get("review") == "pass"
        ):
            if any(
                fields.get(a, "").lower() != fields.get(b, "").lower()
                for a, b in (
                    ("commit", "reviewed_sha"),
                    ("artifact_sha256", "reviewed_artifact_sha256"),
                    ("subrepo_commits", "reviewed_subrepo_commits"),
                )
            ):
                target.append(ident + " reviewed and delivered fingerprints differ")
    return alerts, info


def membership(ctx, check):
    allowed = check.get("allowed_members", {}).get(ctx.base.parent.name)
    for member in (ctx.members or {}).values():
        if allowed is not None and member.status == "active" and member.id not in allowed:
            yield "unauthorized active member " + member.id


NEGATED = re.compile(r"禁|勿|不得|不再|不要|不可|废弃|停用|删除|移除|never|deprecated|do not|must not", re.I)
LOCAL = re.compile(
    r"(?<![\w./:~-])((?:~|\.{1,2}|[\w.-]+)/[\w./-]+\.[a-zA-Z0-9]+)(?![\w/-])", re.ASCII
)


def instruction_issues(root, tokens, repo_name=None):
    path = root / "AGENTS.md"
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
        line = re.split(r"例如|比如|，如\s|示例[：:]|\bfor example\b", line, maxsplit=1, flags=re.I)[0]
        label = f"{path}:{number} "
        for token in tokens:
            if token.casefold() in line.casefold():
                yield label + "deprecated instruction token " + token
        links = re.findall(r"\]\(([^)\s#]+)(?:#[^)]*)?\)", line)
        explicit = re.findall(r"`((?:~|\.{1,2})/[^`#]+)(?:#[^`]*)?`", line)
        # A command may include subcommands before its flags. Preserve paths with spaces.
        explicit = [value.split()[0] if re.search(r"\s+-", value) else value for value in explicit]
        for value in sorted(set(links + explicit + LOCAL.findall(line))):
            if value.startswith(("/", "#")) or ":" in value or not value.strip():
                continue
            relative = value.removeprefix((repo_name or root.name) + "/")
            if not (root / Path(relative).expanduser()).exists():
                yield label + "missing local reference " + value


def instructions(ctx, check, bots_dir, checkout=None, repositories=(), first=lambda key: True):
    root = ctx.base.parent
    instruction_root = checkout or root
    for folder in dict.fromkeys([instruction_root, *(Path(p).expanduser() for p in repositories)]):
        if folder == root and instruction_root != root:
            continue
        if first(("W6", folder)):
            name = root.name if folder == instruction_root else folder.name
            yield from instruction_issues(folder, check["deprecated_memory_tokens"], name)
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
        if not path.is_file() or path.is_symlink():
            continue
        data = path.read_text()
        if path.name == "SOUL.md":
            if re.search(
                r"(?:gpt|claude|gemini|o[134])-(?:\w+-)?\d|动态授权|临时授权|本次授权|已获授权|本轮授权",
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
                for token in check["deprecated_memory_tokens"]:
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
