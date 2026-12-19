"""Read and write the Markdown subset used by the ledger."""
import json
import re
import os
import fcntl
from dataclasses import dataclass
from agent_charter.core import fsm, rules
from agent_charter.core.types import Decision, Task
from datetime import date, datetime
from html import escape, unescape
from pathlib import Path
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from agent_charter.core.redact import leak_rules
from .git.topology import git, root_at, checkout_at, inspection_roots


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


@dataclass(frozen=True)
class Unchecked:
    fields: dict
    body: str


@dataclass(frozen=True)
class Checked:
    fields: dict
    body: str
    value: Task | Decision | None

    def __iter__(self):
        return iter((self.fields, self.body))

    def __getitem__(self, key):
        return (self.fields, self.body)[key]


def check(raw: Unchecked, path: Path) -> Checked:
    f, body = raw.fields, raw.body
    kind = path.parent.name
    if f.get("schema_version", "2") != "2":
        raise ValueError("unsupported schema_version")
    if any(not isinstance(v, str) for k, v in f.items() if k != "immutable" or kind != "decisions"):
        raise ValueError("expected string fields")
    value = None
    try:
        if kind == "runs":
            if (item(f["id"]) != f["id"] or not f["title"].strip()
                    or path.stem != valid_date(f["created_at"]) + "-" + f["id"]):
                raise ValueError("invalid run metadata or path")
            slug(f["owner"])
            if f.get("source", "manual") != "manual" and not re.fullmatch(r"[a-z][a-z0-9_-]*:\S+", f["source"]):
                raise ValueError("invalid source")
            if "source_cursor" in f and not f["source_cursor"].strip():
                raise ValueError("invalid source cursor")
            if "synced_at" in f:
                datetime.strptime(f["synced_at"], "%Y-%m-%d %H:%M")
            if f.get("kind", "") not in ("", "code", "research", "doc", "ops"):
                raise ValueError("invalid task kind")
            if "reviewed_tree_sha" in f:
                rules.full_sha(f["reviewed_tree_sha"])
            if f.get("status") != "closed":
                for name in ("reviewed_sha", "commit"):
                    if name in f:
                        rules.full_sha(f[name])
            rules.validate(f, None, audit=True, check_members=False)
            value = fsm.task(f)
        elif kind == "decisions":
            if path.stem != f["date"] + "-" + f["slug"]:
                raise ValueError("invalid decision path")
            value = Decision(f["slug"], f["title"], f["date"], f["owner"],
                             **validate_decision(f, body), supersedes=f.get("supersedes", ""),
                             tags=tuple(filter(None, f.get("tags", "").split(","))),
                             paths=tuple(json.loads(f.get("paths", "[]"))))
        elif path.parent.parent.name == "journal":
            if path.stem != valid_date(f["date"]) or kind != slug(f["bot"]):
                raise ValueError("invalid journal path")
    except KeyError as exc:
        raise ValueError(f"missing {exc} in {path.name}") from exc
    return Checked(f, body, value)


def read(path):
    return check(parse(path.read_text(encoding="utf8")), path)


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
    return Unchecked(fields, parts[2])


def section(body, name):
    match = re.search(r"^## " + name + r"[ \t]*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    return match[1].strip() if match else ""


@contextmanager
def shared_read(root):
    fd = os.open(root, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("ledger busy, retry after writer completes") from None
        yield
    finally:
        os.close(fd)


@contextmanager
def exclusive(base):
    fd = os.open(base.parent, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if base.is_symlink() or any(p.is_symlink() for p in base.rglob("*")):
            raise ValueError("unexpected symlink in .charter/")
        yield
    finally:
        os.close(fd)


_changes = ContextVar("changes", default=None)


@contextmanager
def transaction(base, *others):
    """Serialize through the caller's root lock; restore touched paths on failure."""
    boundaries = {root.parent for root in (base, *others)}
    changes = {}
    token = _changes.set(changes)
    try:
        yield
    except BaseException:
        for path, original in reversed(list(changes.items())):
            if original is None:
                path.unlink(missing_ok=True)
                parent = path.parent
                while parent not in boundaries and parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent
            else:
                atomic_write(path, original)
        raise
    finally:
        _changes.reset(token)


def atomic_write(path, data, *, mode=0o666):
    stage = path.with_name("." + uuid4().hex)
    try:
        with os.fdopen(os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        stage.replace(path)
    finally:
        stage.unlink(missing_ok=True)


def write_text(path, text):
    if path.is_symlink():
        raise ValueError("refusing linked file")
    data = text.encode("utf8")
    previous = path.read_bytes() if path.exists() else None
    if previous == data:
        return
    changes = _changes.get()
    if changes is not None and path not in changes:
        changes[path] = previous
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, data)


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
    fields = dict(schema_version="2", id=ident, title=title, owner=owner, status="active", created_at=day, closed_at="")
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


def normalize_tags(values):
    tags = (tag.strip().lower() for value in values for tag in value.split(","))
    return ",".join(dict.fromkeys(slug(tag) for tag in tags if tag))


def validate_decision(fields, body):
    slug(fields["slug"])
    slug(fields["owner"])
    valid_date(fields["date"])
    text = {key: section(body, key.title()) for key in ("lesson", "conclusion", "why", "impact")}
    if (not fields["title"].strip() or not text["conclusion"] or not text["why"]
            or fields["immutable"] is not True or not re.search(r"^## Impact$", body, re.M)):
        raise ValueError("invalid decision")
    if "paths" in fields:
        paths = json.loads(fields["paths"])
        if not isinstance(paths, list) or not all(isinstance(p, str) and p.strip() for p in paths):
            raise ValueError("invalid decision paths")
    if "tags" in fields:
        tags = fields["tags"]
        if not tags or normalize_tags([tags]) != tags:
            raise ValueError("expected normalized decision tags")
    if "supersedes" in fields and slug(fields["supersedes"]) == fields["slug"]:
        raise ValueError("a decision cannot supersede itself")
    if re.search(r"^## Lesson[ \t]*$\s*(?:^## |\Z)", body, re.M):
        raise ValueError("empty Lesson")
    return text


def records(base, reader=read):
    directory = base / "runs"
    try:
        paths = sorted(directory.iterdir())
    except FileNotFoundError:
        return {}
    return {path: reader(path) for path in paths if path.name.endswith(".md")}
