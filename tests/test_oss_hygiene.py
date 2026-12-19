"""Scan checked-in and new material, and enforce package boundaries."""
import ast
from importlib.util import resolve_name
import os
from pathlib import Path
import re
import subprocess
import unittest
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT/"src/agent_charter"
# Split literals keep test fixtures under the same scanner as release files.
NAMES = ("K"+"GB","Do"+"ck","Br"+"eak","Fe"+"int","Pr"+"ism","Ec"+"helon",
         "aka"+"ri","aka"+"lin","embodied"+"-daily","ping"+"zhun","zhu"+"shan",
         "un"+"bo","ix"+"in","mi"+"hou","qian"+"zhang","am"+"i","mer"+"cury","sis"+"yphus",
         "ody"+"ssey","gt"+"a6","cuiu"+"nbo","yin"+"xin","T"+"a")
ROLES = ("水"+"星", "安"+"博", "隐"+"心", "铸"+"山", "平"+"准", "阿"+"米")
OLD = ("t"+"w", "team"+"work", "git"+"-guard", "git"+"_guard", "compat"+"-legacy",
       "prune"+"-legacy", "charter "+"migrate")
RETIRED = re.compile(r"(?i)(?<![a-z0-9])(?:" + "|".join(OLD) + r")(?![a-z0-9])")
PRIVATE = re.compile(
    r"(?i)(?<![a-z0-9])(?:"+"|".join(NAMES)+r")(?![a-z0-9])|"
    r"/Use[r]s/|~/orc[a]/|o[ucm]_[a-z0-9]{32}|"
    r"(?<![\d.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\d.])|"
    r"\b[\w-]+\.(?:internal|corp|intranet|lan|local)\b(?!\()|"
    r"(?:sk-|gh[pous]_|github[_]pat_|xox[baprs]-)[a-z0-9_-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)

def violations(text):
    for match in RETIRED.finditer(text):
        yield match.start()
    for role in ROLES:
        if role in text:
            yield text.index(role)
    for match in PRIVATE.finditer(text):
        # Lowercase loop control is a language keyword.
        if match.group()!="break":
            yield match.start()

def files():
    names = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT)
    return [ROOT / os.fsdecode(name) for name in names.split(b"\0") if name]


def contents(path):
    if path.is_symlink():
        return os.readlink(path)
    data = path.read_bytes()
    if b"\0" in data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return ""


def anchors(text):
    result = set()
    for title in re.findall(r"^#{1,6}\s+(.+)$", text, re.M):
        slug = re.sub(r"[^\w -]", "", title.lower().strip()).replace(" ", "-")
        candidate, count = slug, 0
        while candidate in result:
            count += 1
            candidate = f"{slug}-{count}"
        result.add(candidate)
    return result


def public_identity(name, address):
    return bool(name.strip() and not list(violations(name + " " + address))
                and re.fullmatch(r"(?:contributors@example\.org|(?:\d+\+)?[\w-]+@users\.noreply\.github\.com)",
                                 address, re.I))


def check_wheel(path):
    with ZipFile(path) as archive:
        files=archive.namelist()
        assert any(name.endswith("skill/agent-charter/SKILL.md") for name in files)
        assert any(name.endswith("hooks/pre-commit") for name in files)
        assert "agent_charter/cli/main.py" in files
        for name in files:
            assert "app" not in Path(name).parts
            assert re.match(r"^(agent_charter/|[^/]+\.dist-info/|[^/]+\.data/data/share/agent-charter/(hooks/|skill/agent-charter/))",name),name

class Hygiene(unittest.TestCase):
    def test_release(self):
        bad = []
        for path in files():
            name = str(path.relative_to(ROOT))
            for i, line in enumerate([name, *contents(path).splitlines()]):
                if list(violations(line)):
                    bad.append((name, i))
        self.assertEqual(bad, [])

    def test_markdown_links(self):
        for doc in files():
            if doc.suffix.lower() != ".md":
                continue
            for link in re.findall(r"\]\(([^)\s]+)(?:\s+[^)]*)?\)", contents(doc)):
                url = urlsplit(link)
                if url.scheme or url.netloc:
                    continue
                path = (doc.parent / unquote(url.path)).resolve() if url.path else doc
                self.assertTrue(path.is_relative_to(ROOT) and path.exists(), (doc, link))
                if url.fragment:
                    self.assertIn(unquote(url.fragment), anchors(contents(path)), (doc, link))

    @unittest.skipUnless(os.getenv("CHARTER_CHECK_GIT_HISTORY") == "1", "release history only")
    def test_git_history_identity(self):
        shallow = subprocess.check_output(["git", "rev-parse", "--is-shallow-repository"], cwd=ROOT)
        self.assertEqual(shallow.strip(), b"false", "full history required")
        history = subprocess.check_output(
            ["git", "--no-replace-objects", "log", "--all", "HEAD", "--format=%H%x00%an%x00%ae%x00%cn%x00%ce"], cwd=ROOT)
        self.assertTrue(history)
        for line in history.decode().splitlines():
            commit, author, email, committer, contact = line.split("\0")
            with self.subTest(commit=commit):
                self.assertTrue(public_identity(author, email), "private author")
            with self.subTest(commit=commit):
                self.assertTrue(public_identity(committer, contact), "private committer")

    def test_detector(self):
        for value in ("T"+"W_BIN", "TEAM"+"WORK_APP", "GIT"+"_GUARD_REPOS", "agents-"+"team"+"work",
                      "--t"+"w-root", "t"+"w.status.v1", "t"+"w_contracts", "t"+"w-models.v1"):
            self.assertTrue(list(violations(value)))
        for prefix in ("gh"+"o_", "gh"+"u_", "gh"+"s_", "github"+"_pat_"):
            self.assertTrue(list(violations(prefix + "a"*24)))
        self.assertFalse(public_identity("Dev", "dev@"+"private.invalid"))
        self.assertTrue(public_identity("Contributor", "contributors@example.org"))
        self.assertTrue(public_identity("ziyang-c23", "123+ziyang-c23@"+"users.noreply.github.com"))
        for name in (*NAMES,*ROLES,*OLD,"/Use"+"rs/owner","~/orc"+"a/project","om_"+"a"*32,"10."+"4.5.6","demo."+"internal","sk-"+"a"*21):
            self.assertTrue(list(violations(name)))
        self.assertFalse(list(violations("orca feishu lark-cli slack webhook github gitlab gitleaks")))

    def test_layers(self):
        levels=dict(core=0, store=1, engine=2, adapters=3, cli=4)
        for file in SOURCE.rglob("*.py"):
            parts=file.relative_to(SOURCE).parts
            if parts[0] not in levels:
                continue
            package=".".join(("agent_charter",*parts[:-1]))
            for node in ast.walk(ast.parse(file.read_text())):
                if isinstance(node,ast.ImportFrom):
                    base=resolve_name("."*node.level+(node.module or ""),package)
                    modules=[base+"."+a.name for a in node.names]
                elif isinstance(node,ast.Import):
                    modules=[a.name for a in node.names]
                else:
                    continue
                for name in modules:
                    target=name.removeprefix("agent_charter.").split(".")[0]
                    self.assertLessEqual(levels.get(target,0),levels[parts[0]],(file,name))
                    if parts[0] != "cli":
                        self.assertFalse(name.startswith("agent_charter.cli"),(file,name))

    def test_wheel(self):
        import tomllib
        cfg=tomllib.loads((ROOT/"pyproject.toml").read_text())
        self.assertEqual(cfg["project"]["dependencies"],[])
        self.assertEqual(cfg["tool"]["setuptools"]["packages"]["find"]["include"],["agent_charter*"])
        for path in (ROOT/"dist").glob("*.whl"):
            check_wheel(path)
        if os.getenv("CHARTER_TEST_WHEEL"):
            check_wheel(os.environ["CHARTER_TEST_WHEEL"])
