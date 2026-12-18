"""Read and write the Markdown subset used by the ledger."""
from agent_charter.foundation.paths import ledger
import json
import re
import subprocess
from datetime import date
from html import escape, unescape
from pathlib import Path
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from agent_charter.foundation._common import PATTERNS


def leak_rules(line):
    for rule, pattern in PATTERNS.items():
        for match in pattern.finditer(line):
            if not re.search(r"EXAMPLE|REDACTED", match[0], re.I) and not line[match.end():].startswith(("***","<")):
                yield rule


def git(root, *args, **kwargs):
    return subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args],
                          capture_output=True, text=True, **kwargs)


def checkout_at(explicit=None):
    if explicit is not None:
        return Path(explicit).resolve()
    try:
        top = git(Path.cwd(), "rev-parse", "--show-toplevel")
        if not top.returncode:
            return Path(top.stdout.rstrip("\n")).resolve()
    except FileNotFoundError:
        pass
    return root_at(None)


def inspection_roots(explicit):
    primary = root_at(explicit)
    checkout = checkout_at(explicit)
    if checkout == primary and (not (checkout / ".git").is_file() or (checkout / ".charter").exists()):
        return primary, primary
    result = git(checkout, "rev-parse", "--show-toplevel", "--git-common-dir")
    lines = result.stdout.splitlines()
    if result.returncode or len(lines) != 2 or Path(lines[0]).resolve() != checkout:
        return primary, primary
    directory = (checkout / lines[1]).resolve()
    if explicit is not None and directory.name == ".git":
        primary = directory.parent
    if directory != primary / ".git" or not directory.is_dir():
        return primary, primary
    return primary, checkout


def root_at(explicit):
    if explicit is not None:
        return Path(explicit).resolve()
    cwd = Path.cwd()
    # A linked worktree may have tracked role cards but no local ledger.
    try:
        git = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=cwd,
                             capture_output=True, text=True)
    except FileNotFoundError:
        git = None
    if git is not None and not git.returncode:
        common_dir = (cwd / git.stdout.rstrip("\n")).resolve()
        if common_dir.name == ".git":
            return common_dir.parent

    for parent in (cwd, *cwd.parents):
        if (ledger(parent)).is_dir():
            return parent
    if git is not None and not git.returncode:
        # A nonstandard Git directory may live outside the checkout.
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                             capture_output=True, text=True)
        if not top.returncode:
            return Path(top.stdout.rstrip("\n"))
    return cwd


def valid_date(value):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("expected YYYY-MM-DD")
    date.fromisoformat(value)
    return value


def slug(value):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", value):
        raise ValueError("invalid bot or slug")
    return value


def item(value):
    ident = re.sub("^item", "", value, count=1, flags=re.I)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", ident):
        raise ValueError("invalid item")
    return "item" + ident


def row(values):
    return "| " + " | ".join(escape(v, quote=False).replace("|", "&#124;") for v in values) + " |"


def cells(line, name):
    line = line.strip()
    if not line.startswith("|") or not line.endswith("|"):
        raise ValueError(f"invalid {name} table")
    return tuple(unescape(v.strip()) for v in line[1:-1].split("|"))


def table_rows(lines, columns, name):
    if len(lines) < 2 or cells(lines[0], name) != columns:
        raise ValueError(f"invalid {name} header")
    separator = cells(lines[1], name)
    if len(separator) != len(columns) or not all(re.fullmatch(":?-{3,}:?", v) for v in separator):
        raise ValueError(f"invalid {name} separator")
    for line in lines[2:]:
        values = cells(line, name)
        if len(values) != len(columns):
            raise ValueError(f"invalid {name} row")
        yield values


def read(path):
    return parse(path.read_text(encoding="utf8"))


def parse(text):
    parts = re.split(r"^---\n", text, maxsplit=2, flags=re.M)
    if len(parts) != 3 or parts[0]:
        raise ValueError("invalid frontmatter")
    fields = {}
    for line in parts[1].splitlines():
        key, sep, value = line.partition(":")
        if not sep or key in fields:
            raise ValueError("invalid frontmatter field")
        value = value.strip()
        fields[key] = json.loads(value) if value.startswith('"') else (True if value == "true" else value)
    return fields, parts[2]


def section(body, name):
    match = re.search(r"^## " + name + r"[ \t]*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    return match[1].strip() if match else ""


_changes = ContextVar("changes", default=None)


@contextmanager
def transaction(base):
    """Serialize through the caller's root lock; restore touched paths on failure."""
    changes = {}
    token = _changes.set(changes)
    try:
        yield
    except Exception:
        for path, original in reversed(list(changes.items())):
            if original is None:
                path.unlink(missing_ok=True)
                parent = path.parent
                while parent != base.parent and parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent
            else:
                atomic_write(path, original)
        raise
    finally:
        _changes.reset(token)


def atomic_write(path, data):
    stage = path.with_name("." + uuid4().hex)
    try:
        stage.write_bytes(data)
        stage.replace(path)
    finally:
        stage.unlink(missing_ok=True)


def write_text(path, text):
    changes = _changes.get()
    if changes is not None and path not in changes:
        changes[path] = path.read_bytes() if path.exists() else None
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, text.encode("utf8"))


QUOTED = {"source_cursor", "artifact_sha256", "reviewed_artifact_sha256", "notify_exempt"}


def save(path, fields, body):
    lines = ["---"]
    for key, value in fields.items():
        scalar = json.dumps(value, ensure_ascii=False)
        if key not in QUOTED and isinstance(value, str) and re.fullmatch("[a-z][a-z0-9_-]*", value) and value not in ("true","false","null","yes","no","on","off"):
            scalar = value
        lines.append(f"{key}: {scalar}")
    write_text(path, "\n".join([*lines, "---", "", body.strip(), ""]))


def new_run(ident, title, owner, day, criteria):
    fields = dict(id=ident, title=title, owner=owner, status="active", created_at=day, closed_at="")
    return fields, f"## Done Means\n\n{criteria}\n\n## Log\n\n## Result"


def append_log(body, lines):
    prefix, sep, result = body.partition("\n## Result")
    if not sep:
        raise ValueError("missing Result section")
    return prefix.rstrip() + "\n" + lines + "\n" + sep + result


def find_run(base, ident, *, optional=False):
    paths = list((base / "runs").glob("????-??-??-" + ident + ".md"))
    if not paths and optional:
        return None
    if len(paths) != 1:
        raise ValueError("expected exactly one run for " + ident)
    return paths[0]


def journal(base, bot, day, entry):
    path = base / "journal" / slug(bot) / (day + ".md")
    fields, body = read(path) if path.exists() else (dict(bot=bot, date=day), "")
    save(path, fields, body.rstrip() + "\n" + entry)
    return path
