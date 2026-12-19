"""Executable contracts for the unified argparse tree and shipped files."""
import argparse
import ast
from pathlib import Path
import re
import shlex
import subprocess
import unittest

from agent_charter import cli
from agent_charter.store import ledger as store

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skill/agent-charter"
MODES = SKILL / "modes"
SOURCE = ROOT / "src/agent_charter"


def walk(parser, path=()):
    yield path, parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield from walk(child, path + (name,))


def private_findings(text):
    for number, line in enumerate(text.splitlines(), 1):
        line=re.sub(r"(?:git|sentinel)@(?:github\.com|gitlab\.example\.com)", "forge", line)
        for kind in store.leak_rules(line.replace("secrets.token_hex()", "")):
            yield number, kind
        if re.search(r"/(?:Users|home)/[\w.-]+", line):
            yield number, "home"
        if re.search(r"[\w.+-]+@(?!(?:example\.(?:org|invalid)|2x\.png)\b)[\w.-]+\.[A-Za-z]{2,}\b", line):
            yield number, "email"
        if re.search(r"(?<![\d.])(?!127\.0\.0\.1\b)(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", line):
            yield number, "address"


class Contracts(unittest.TestCase):
    def test_cli_help_completeness(self):
        tree = dict(walk(cli.parser()))
        self.assertIn(("task", "schedule", "heartbeat"), tree)
        self.assertIn(("next",), tree)
        for path, parser in tree.items():
            for action in parser._actions:
                if isinstance(action, argparse._SubParsersAction):
                    documented = {entry.dest for entry in action._choices_actions
                                  if entry.help and entry.help.strip() and entry.help != argparse.SUPPRESS}
                    self.assertEqual({id(v) for v in action.choices.values()}, {id(action.choices[k]) for k in documented}, path)
                else:
                    self.assertTrue(action.help and action.help.strip(), (path, action.dest))
    def test_docs_options_exist(self):
        tree = dict(walk(cli.parser()))
        for doc in [ROOT / "README.md", SKILL / "SKILL.md", *MODES.glob("*.md")]:
            for line in doc.read_text().splitlines():
                for snippet in re.findall(r"(?:^ *|`)(charter(?: [^`]*)?)(?=`|$)", line):
                    path = ()
                    tokens = iter(shlex.split(snippet)[1:])
                    for token in tokens:
                        if token.startswith("--"):
                            label, sep, _ = token.partition("=")
                            options = tree[path]._option_string_actions
                            self.assertIn(label, options, (doc, snippet))
                            if options[label].nargs != 0 and not sep:
                                next(tokens, None)
                        elif path + (token,) in tree:
                            path += (token,)
                        elif any(isinstance(a, argparse._SubParsersAction) for a in tree[path]._actions):
                            self.assertEqual(token, "<cmd>", (doc, snippet))

    def test_audit_rules_documented(self):
        tree = ast.parse((SOURCE / "engine/audit/checks/check.py").read_text())
        codes = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
                 and isinstance(n.value, str) and re.fullmatch(r"R\d+", n.value)}
        self.assertEqual(codes, {f"R{i}" for i in range(1, 12)})
        from agent_charter.engine.audit.rules import RULES
        self.assertEqual(codes,{k for k in RULES if k.startswith("R")})

    def test_kernel_has_no_host_plane(self):
        for path in ("app", "src/agent_charter/ops", "src/agent_charter/cli/model_args.py"):
            self.assertFalse((ROOT / path).exists())

    def test_private_data(self):
        files = subprocess.check_output(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                                        cwd=ROOT).decode().split("\0")
        findings = []
        for name in filter(None, files):
            path = ROOT / name
            if path.is_file() and not path.is_symlink():
                data = path.read_bytes()
                if b"\0" not in data:
                    findings.extend((name, *hit) for hit in private_findings(data.decode(errors="ignore")))
        self.assertEqual(findings, [])
        for example in ("/" + "Users/" + "owner", "agent@" + "private.invalid",
                        ".".join(["10", "20", "30", "40"]), "sk-" + "k" * 25):
            self.assertTrue(list(private_findings(example)))

    def test_skill_budget(self):
        route = SKILL / "SKILL.md"
        self.assertLessEqual(len(route.read_bytes()), 3500)
        self.assertLessEqual(len(route.read_text().splitlines()), 45)
        modes = list(MODES.glob("*.md"))
        self.assertEqual({p.stem for p in modes}, {"orient", "workflow", "ledger", "git", "review"})
        self.assertLessEqual(sum(p.stat().st_size for p in modes), 15000)
        for path in modes:
            self.assertLessEqual(path.stat().st_size, 4000, path)
            self.assertRegex(path.read_text(), r"(?s)^# .+\n\nOutcome.+\nDone when .+\n$")
        for path in [route, *modes, ROOT / "README.md", ROOT / "docs/architecture.md"]:
            for link in re.findall(r"\]\((?!https?://)([^)#]+)", path.read_text()):
                self.assertTrue((path.parent / link).is_file(), (path, link))
