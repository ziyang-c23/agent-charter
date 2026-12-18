"""Scan added lines for hardcoded personal macOS home paths and default temp-dir paths."""

import ast
import re
import shlex
import subprocess
import sys
from pathlib import Path

ALLOW_MARKER = "charter:allow"
ARCHIVES = {"journal", "runs", "decisions"}
NOISE_EXEMPT = {
    "pyproject.toml", "package.json", "package-lock.json", "cargo.toml", "cargo.lock",
    "setup.cfg", "setup.py", "go.mod", "go.sum", "pom.xml", "build.gradle",
    "build.gradle.kts", "composer.json", "gemfile", "chart.yaml",
    "changelog.md", "changes.md", "history.md", "release_notes.md",
}
HEADING = re.compile(
    r"^#{1,6}\s+(?:changelog|change\s+log|version\s+history|release\s+notes|revision\s+history|"
    r"\u53d8\u66f4\u5386\u53f2|\u7248\u672c\u6f14\u8fdb|\u66f4\u65b0\u65e5\u5fd7|\u4fee\u6539\u8bb0\u5f55)\b",
    re.I)
TRANSITION = re.compile(r"\bv\d+(?:\.\d+)*\s*(?:->|=>|\u2192)\s*v\d+(?:\.\d+)*\b", re.I)
COMMENT = re.compile(r"^\s*(?:#|//|/\*|--|;)")
EDIT_NOTE = re.compile(
    r"\b(?:fixed|updated|changed|modified|added|removed|patched)\s+(?:(?:in|by|for|on)\s+)?"
    r"(?:(?:item|pr|issue)\s*#?\d+|#\d+|\d{4}-\d{2}-\d{2})\b", re.I)


PLACEHOLDER_USERS = frozenset(
    {
        "example",
        "alice",
        "bob",
        "user",
        "username",
        "yourname",
        "your-name",
        "your_name",
        "tester",
        "demo",
        "placeholder",
        "shared",
    }
)

HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
USER_PATH_RE = re.compile(
    r'(?<![A-Za-z0-9_.-])/Use\x72s/([A-Za-z0-9._-]+)(?=/|$|[\s"\'`)\]}:,;])'
)
DEFAULT_TMP_RE = re.compile(
    r'(?:(?<=^)|(?<=[\s=:"\'`(\[{,;|<>])|(?<=file://)|\$\{[A-Za-z0-9_]+:?[-=+?])/'
    r'tmp(?=/|$|[\s"\'`)\]}:,;])'
)


DOC_SUFFIXES = {".md", ".mdx", ".markdown", ".rst", ".adoc"}
HOME_TMP_RE = re.compile(r"^(?:~|\$HOME|\$\{HOME\})/tmp(?:/|$)")
TEMP_CALL_RE = re.compile(r"\b(TemporaryDirectory|mktemp)\s*\(([^)]*)\)")
# API -> (positional dir index, diagnostic rule)
TEMPFILE_APIS = {
    "TemporaryDirectory": (2, "bare-temporary-directory"),
    "mkdtemp": (2, "bare-mkdtemp"),
    "mkstemp": (2, "bare-mkstemp"),
    "SpooledTemporaryFile": (7, "bare-spooled-temporary-file"),
    "NamedTemporaryFile": (6, "bare-named-temporary-file"),
}
TEMP_HINTS = {
    rule: f'Use tempfile.{api}(dir=Path.home() / "tmp") under $HOME/tmp. Avoid dir=None.'
    for api, (_, rule) in TEMPFILE_APIS.items()
}
TEMP_HINTS.update({
    "bare-mktemp": 'Use TMPDIR="$HOME/tmp" mktemp -d or a "$HOME/tmp/name.XXXXXX" template.',
    "default-tmp-path": 'Use ~/tmp or Path.home() / "tmp" for temporary files.',
})


def noise_exempt(path):
    parts = path.lower().split("/")
    return (parts[-1] in NOISE_EXEMPT or parts[-1].endswith(".gemspec")
            or not ARCHIVES.isdisjoint(parts[:-1]))


def evolution_note(line):
    return HEADING.match(line) or TRANSITION.search(line) or (COMMENT.match(line) and EDIT_NOTE.search(line))


def unsafe_command(words: list[str]) -> bool:
    safe_env = False
    for i, word in enumerate(words):
        if word in {"env", "command", "sudo", "then", "do", "if", "exec"}:
            continue
        if re.match(r"^\w+=", word):
            if word.startswith("TMPDIR="):
                safe_env = bool(HOME_TMP_RE.match(word.split("=", 1)[1]))
            continue
        if word.rsplit("/", 1)[-1] != "mktemp":
            return False
        for arg in words[i + 1:]:
            if re.match(r"^\d*[<>]", arg):
                break
            if HOME_TMP_RE.match(arg.removeprefix("--tmpdir=")):
                return False
        return not safe_env
    return False


def bare_shell_mktemp(line: str) -> bool:
    if "mktemp" not in line:
        return False
    # Scope TMPDIR and template arguments to one command, including $(...) and backticks.
    for part in re.split(r"[;&|`()]|(?:^|\s)#.*$", line):
        if "mktemp" not in part:
            continue
        try:
            words = shlex.split(part)
        except ValueError:  # A quote can span the command substitution.
            words = part.replace('"', "").replace("'", "").split()
        if unsafe_command(words):
            return True
    return False


def pattern_literals(node):
    """Only exempt pattern data, never calls embedded in rule tables."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
        yield node
    elif isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict)):
        for child in ast.iter_child_nodes(node):
            yield from pattern_literals(child)


def python_word(arg: ast.expr) -> str:
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id == "str" and arg.args:
        arg = arg.args[0]
    while isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Div):
        if ast.unparse(arg) == "Path.home() / 'tmp'":
            return "$HOME/tmp"
        arg = arg.left
    return "<dynamic>"


def explicit_tmp_env(node: ast.Call) -> bool:
    for kw in node.keywords:
        if kw.arg == "env" and isinstance(kw.value, ast.Dict):
            for key, value in zip(kw.value.keys, kw.value.values):
                if isinstance(key, ast.Constant) and key.value == "TMPDIR":
                    return bool(HOME_TMP_RE.match(python_word(value)))
    return False


def scoped_nodes(scope: ast.AST, inherited: dict[str, str]):
    """Resolve imports across each scope without leaking local aliases to siblings."""
    names = inherited.copy()
    if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        for arg in ast.iter_child_nodes(scope.args):
            if isinstance(arg, ast.arg):
                names.pop(arg.arg, None)
    nested = []
    nodes = list(ast.iter_child_nodes(scope))
    for node in nodes:
        if isinstance(node, ast.Import):
            for item in node.names:
                local = item.asname or item.name.split(".", 1)[0]
                names[local] = "tempfile" if item.name == "tempfile" else ""
        elif isinstance(node, ast.ImportFrom):
            for item in node.names:
                is_api = (not node.level and node.module == "tempfile"
                          and (item.name in TEMPFILE_APIS or item.name == "mktemp"))
                names[item.asname or item.name] = item.name if is_api else ""
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            nested.append(node)
        else:
            nodes.extend(ast.iter_child_nodes(node))
    for node in nodes:
        yield node, names
    for child in nested:
        yield from scoped_nodes(child, names)


def tempfile_api(func: ast.expr, names: dict[str, str]) -> str:
    if isinstance(func, ast.Name):
        return names.get(func.id, "")
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        if names.get(func.value.id) == "tempfile":
            return func.attr
    return ""


def explicit_dir(call: ast.Call, index: int) -> bool:
    for keyword in call.keywords:
        if keyword.arg == "dir":
            value = keyword.value
            break
    else:
        if len(call.args) <= index or any(isinstance(a, ast.Starred) for a in call.args[:index + 1]):
            return False
        value = call.args[index]
    return not (isinstance(value, ast.Constant) and value.value is None)


def python_context(source: bytes):
    """Parse file content for call boundaries, including unchanged keyword lines."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return None  # Fall back to scanning complete calls on individual lines.
    hits = {}
    patterns = []
    # Preserve the canonical module spelling and legacy bare TemporaryDirectory.
    defaults = {"tempfile": "tempfile", "TemporaryDirectory": "TemporaryDirectory"}
    for node, names in scoped_nodes(tree, defaults):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and re.search(r"(?:^|_)(RULES|PATTERNS|REGEX)$", t.id.upper())
            for t in node.targets
        ):
            patterns.extend(pattern_literals(node.value))
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "attr", getattr(node.func, "id", ""))
        api = tempfile_api(node.func, names)
        if api in TEMPFILE_APIS:
            index, rule = TEMPFILE_APIS[api]
            if not explicit_dir(node, index):
                hits[node.lineno] = rule
        elif name == "compile" and node.args and ast.unparse(node.func) == "re.compile":
            patterns.extend(pattern_literals(node.args[0]))
        elif api == "mktemp" or name == "mktemp":
            if not any(k.arg == "dir" and not (isinstance(k.value, ast.Constant) and k.value.value is None)
                       for k in node.keywords):
                hits[node.lineno] = "bare-mktemp"
        elif name in {"run", "call", "check_call", "check_output", "Popen", "system", "popen"} and node.args:
            if explicit_tmp_env(node):
                continue
            cmd = node.args[0]
            if isinstance(cmd, ast.Constant) and isinstance(cmd.value, str):
                if bare_shell_mktemp(cmd.value):
                    hits[cmd.lineno] = "bare-mktemp"
            elif isinstance(cmd, (ast.List, ast.Tuple)) and cmd.elts:
                if unsafe_command([python_word(arg) for arg in cmd.elts]):
                    hits[cmd.elts[0].lineno] = "bare-mktemp"
    # AST columns are byte offsets. Preserve adjacent code and original line numbers.
    lines = source.split(b"\n")
    masked = {}
    for pattern in patterns:
        for n in range(pattern.lineno, pattern.end_lineno + 1):
            line = masked.setdefault(n, bytearray(lines[n - 1]))
            start = pattern.col_offset if n == pattern.lineno else 0
            end = pattern.end_col_offset if n == pattern.end_lineno else len(line)
            line[start:end] = b" " * (end - start)
    return hits, {n: line.decode("utf-8", "replace") for n, line in masked.items()}


def temp_rules(line: str, lineno: int, context):
    if line.lstrip().startswith(("#", "//", "* ")) or re.fullmatch(r"\s*/\*.*?\*/\s*", line):
        return
    if context is None:
        code = re.sub(r"""\bre\.compile\(\s*[rubf]*(['"])(.*?)\1""", "", line)
    else:
        calls, masked = context
        code = masked.get(lineno, line)
    if DEFAULT_TMP_RE.search(code):
        yield "default-tmp-path"
    if context is not None:
        if lineno in calls:
            yield calls[lineno]
        return
    for match in TEMP_CALL_RE.finditer(code):
        if not re.search(r"\bdir\s*=", match[2]):
            yield "bare-mktemp" if match[1] == "mktemp" else "bare-temporary-directory"
    if bare_shell_mktemp(code):
        yield "bare-mktemp"


def added_diff(commit=None) -> str:
    # Treat renames as additions, including moves from documentation to code.
    args = (["diff-tree", "--root", "--diff-merges=first-parent", "--no-commit-id",
             "-r", "-p", "--no-renames"] if commit else ["diff", "--cached"])
    proc = subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            *args,
            "--unified=0",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--diff-filter=ACMRT",
            *([commit, "--"] if commit else []),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return proc.stdout.decode("utf-8", errors="replace")


def scan_diff(diff_text: str, read_source=None) -> list[tuple[str, int, str, str]]:
    findings: list[tuple[str, int, str, str]] = []
    current_path: str | None = None
    lineno = 0
    in_header = False
    saw_old_header = False
    contexts = {}

    for raw_line in diff_text.split("\n"):
        if raw_line.startswith("diff --git "):
            current_path = None
            lineno = 0
            in_header = True
            saw_old_header = False
            continue

        if in_header:
            if raw_line.startswith("--- "):
                saw_old_header = True
                continue
            if saw_old_header and raw_line.startswith("+++ "):
                if raw_line.startswith("+++ b/"):
                    current_path = raw_line[6:].rstrip("\t")
                elif raw_line.startswith('+++ "b/'):
                    current_path = ast.literal_eval(raw_line[4:].rstrip("\t"))[2:]
                else:
                    current_path = None
                exempt = not current_path or noise_exempt(current_path)
                lineno = 0
                saw_old_header = False
                continue
            if raw_line.startswith("@@ "):
                match = HUNK_RE.match(raw_line)
                lineno = int(match.group(1)) if match else 0
                in_header = False
                continue
            continue

        if raw_line.startswith("@@ "):
            match = HUNK_RE.match(raw_line)
            lineno = int(match.group(1)) if match else 0
            continue

        if current_path is None or not raw_line.startswith("+"):
            continue

        content = raw_line[1:]
        cur_line = lineno
        lineno += 1

        if ALLOW_MARKER in content or "hook:allow-path" in content:
            continue

        if not exempt and (note := evolution_note(content)):
            print(f"WARN {current_path}:{cur_line} [version-noise] {note[0][:80]!r}: "
                  "move evolution notes to the commit message; keep current truth in source.",
                  file=sys.stderr)

        for match in USER_PATH_RE.finditer(content):
            if match.group(1).lower() not in PLACEHOLDER_USERS:
                findings.append(
                    (
                        current_path,
                        cur_line,
                        "hardcoded-user-path",
                        "Use ~/ or an environment variable for personal paths.",
                    )
                )

        suffix = Path(current_path).suffix.lower()
        if suffix in DOC_SUFFIXES:
            continue
        # An added line can contain only an alias imported on an unchanged line.
        if suffix == ".py" and read_source:
            if current_path not in contexts:
                contexts[current_path] = python_context(read_source(current_path))
        elif "TemporaryDirectory" not in content and "mktemp" not in content and not DEFAULT_TMP_RE.search(content):
            continue
        for rule in temp_rules(content, cur_line, contexts.get(current_path)):
            findings.append((current_path, cur_line, rule, TEMP_HINTS[rule]))

    return findings


def main(revisions=None) -> int:
    try:
        commits = [""]  # An empty revision selects the index in :path.
        if revisions:
            commits = subprocess.check_output(
                ["git", "rev-list", revisions, "--"], stdin=subprocess.DEVNULL, text=True
            ).splitlines()
        failed = False
        for commit in commits:
            def read_source(path):
                return subprocess.check_output(
                    ["git", "cat-file", "blob", f"{commit}:{path}"], stdin=subprocess.DEVNULL)

            findings = scan_diff(added_diff(commit), read_source)
            if not findings:
                continue
            failed = True
            print(f"charter git: Found {len(findings)} {commit or 'staged'} path violation(s).", file=sys.stderr)
            for path, lineno, rule, hint in findings:
                print(f"  {path}:{lineno} [{rule}] {hint}", file=sys.stderr)
        if failed:
            print(f"  For approved exceptions, add {ALLOW_MARKER} to the affected line.", file=sys.stderr)
        return int(failed)
    except (OSError, subprocess.CalledProcessError, ValueError, SyntaxError):
        print("charter git: Cannot read Git changes.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
