"""Check managed files in a checkout, Git index or candidate tree."""
import ast
from fnmatch import fnmatchcase
from importlib.util import resolve_name
import posixpath
import re
import subprocess
import tomllib
from urllib.parse import unquote, urlsplit

from .topology import git
from ..config import config_path

CONFIG = "charter.repo.toml"


def rules(data):
    table = data.get("invariants", {})
    if not isinstance(table, dict):
        raise ValueError("expected invariants table")
    for name, field in (("import_boundaries", "forbid"), ("forbid_patterns", "pattern")):
        rows = table.get(name, [])
        if not isinstance(rows, list):
            raise ValueError("expected array " + name)
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("expected table in " + name)
            paths = row.get("paths", row.get("glob"))
            values = row.get(field)
            paths = [paths] if isinstance(paths, str) else paths
            values = [values] if isinstance(values, str) else values
            for items in (paths, values):
                if not isinstance(items, list) or not items or not all(isinstance(x, str) and x.strip() for x in items):
                    raise ValueError(f"expected paths and {field} for {name}")
            for value in values:
                if field == "pattern":
                    try:
                        re.compile(value)
                    except re.error as exc:
                        raise ValueError("invalid forbid_patterns regex") from exc
                yield name, paths, value
    links = table.get("check_doc_links", False)
    if type(links) is not bool:
        raise ValueError("expected boolean check_doc_links")
    if links:
        yield "check_doc_links", ["*.md", "*.markdown"], "local Markdown links"


def matches(path, globs):
    return any(fnmatchcase(path, g) or ("/**/" in g and fnmatchcase(path, g.replace("/**/", "/")))
               for g in globs)


def hints(root, changed):
    path = config_path(root)
    if not changed or not path.is_file() or path.is_symlink():
        return []
    return [dict(rule=name, paths=globs, value=value) for name, globs, value in rules(tomllib.loads(path.read_text()))
            if any(matches(p, globs) for p in changed)]


def imports(text, path):
    package = posixpath.dirname(path.removeprefix("src/")).replace("/", ".")
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            for entry in node.names:
                yield node.lineno, entry.name
        if isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            yield node.lineno, base
            for entry in node.names:
                yield node.lineno, base + "." + entry.name


def anchors(text):
    seen = set()
    for title in re.findall(r"^#{1,6}\s+(.+)$", text, re.M):
        slug = re.sub(r"[^\w -]", "", title.lower().strip()).replace(" ", "-")
        label, count = slug, 0
        while label in seen:
            count += 1
            label = f"{slug}-{count}"
        seen.add(label)
    return seen


def violations(files, checks):
    for name, globs, value in checks:
        for path, text in files.items():
            if not matches(path, globs):
                continue
            if name == "forbid_patterns":
                for number, line in enumerate(text.splitlines(), 1):
                    if re.search(value, line):
                        yield f"{path}:{number} forbidden pattern"
            elif name == "import_boundaries" and path.endswith(".py"):
                try:
                    for line, target in imports(text, path):
                        if target == value or target.startswith(value + ".") or fnmatchcase(target, value):
                            yield f"{path}:{line} forbidden import {value}"
                            break
                except (SyntaxError, ImportError, ValueError):
                    yield f"{path} cannot parse imports"
            elif name == "check_doc_links":
                for link in re.findall(r"\]\(([^)\s]+)(?:\s+[^)]*)?\)", text):
                    url = urlsplit(link)
                    if url.scheme or url.netloc:
                        continue
                    dest = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(url.path))) if url.path else path
                    if dest not in files and not url.fragment and any(p.startswith(dest + "/") for p in files):
                        continue
                    if dest not in files or url.fragment and unquote(url.fragment) not in anchors(files[dest]):
                        yield f"{path} broken local link {link}"


def issues(root, revision=None):
    """Use the same snapshot for the policy, content and link targets."""
    try:
        policy = None
        if revision is not None:
            spec = (revision if revision != "index" else "") + ":" + CONFIG
            result = git(root, "show", spec)
            if result.returncode:
                listing = git(root, "ls-files", "--", CONFIG) if revision == "index" else git(root, "ls-tree", revision, "--", CONFIG)
                if listing.returncode or listing.stdout:
                    raise ValueError("cannot read policy snapshot")
            else:
                policy = result.stdout
        if policy is None:
            path = config_path(root)
            if revision is not None and path.name == CONFIG:
                return  # Never use an unstaged shared policy for a snapshot.
            if path.parent.is_symlink() or path.is_symlink():
                raise ValueError("unsafe repository configuration")
            if not path.exists():
                return
            policy = path.read_text()
        checks = list(rules(tomllib.loads(policy)))
        if not checks:
            return
        files = {}
        if revision is None:
            result = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
            if result.returncode:
                raise ValueError("cannot list managed files")
            for name in filter(None, result.stdout.split("\0")):
                path = root / name
                if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root.resolve()):
                    files[name] = path.read_text(errors="replace") if any(matches(name, g) for _, g, _ in checks) else ""
        else:
            listing = git(root, "ls-files", "-s", "-z") if revision == "index" else git(root, "ls-tree", "-r", "-z", revision)
            if listing.returncode:
                raise ValueError("cannot list Git snapshot")
            requests = {}
            for entry in filter(None, listing.stdout.split("\0")):
                meta, name = entry.split("\t", 1)
                if not meta.startswith("100"):
                    if name == CONFIG:
                        raise ValueError("unsafe repository configuration")
                    continue
                files[name] = ""
                if any(matches(name, g) for _, g, _ in checks):
                    requests[name] = meta.split()[1 if revision == "index" else 2]
            with subprocess.Popen(["git", "--no-replace-objects", "cat-file", "--batch"], cwd=root,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
                for name, sha in requests.items():
                    proc.stdin.write((sha + "\n").encode())
                    proc.stdin.flush()
                    header = proc.stdout.readline().split()
                    if len(header) != 3 or header[1] != b"blob":
                        raise ValueError("unreadable managed object")
                    files[name] = proc.stdout.read(int(header[2])).decode(errors="replace")
                    proc.stdout.readline()
                proc.stdin.close()
        yield from violations(files, checks)
    except (OSError, ValueError) as exc:
        yield f"hygiene: {exc}"
