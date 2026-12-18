"""Executable contracts for the two actual argparse trees and shipped files."""
import argparse
import ast
from graphlib import TopologicalSorter
from pathlib import Path
import re
import shlex
import subprocess
import sys
import unittest

from agent_charter import cli
from agent_charter.workflow.git import cli as git_cli
from agent_charter.workflow.ledger import store
from agent_charter.ops.model import cli as model_cli

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skill/agent-charter"
MODES = SKILL / "modes"
SOURCE = ROOT / "src/agent_charter"


def walk(parser, path=()):
    yield path, parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                # The credential plane loads only on model dispatch.
                yield from walk(model_cli.parser() if path + (name,) == ("model",) else
                                git_cli.parser() if path + (name,) == ("git",) else child,
                                path + (name,))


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
    def test_nullable_accounts(self):
        from agent_charter.ops import quota
        primary, copies, _ = quota.orca_accounts(
            dict(codex=dict(accounts=None), rateLimits=dict(codex=dict(id="one"))), "codex")
        self.assertEqual(primary, quota.account_info(dict(id="one")))
        self.assertEqual(len(copies), 1)
        self.assertIsNone(quota.refresh_projection(dict(accounts=None))["bottleneck"])
        self.assertEqual(quota.presentation(dict(subscriptions=dict(codex=None, agy=None)))["accounts"], [])
        self.assertEqual(quota.orca_accounts(dict(codex=dict(accounts=[None]),
                                                 rateLimits=dict(codexAccounts=[None])), "codex"), ({}, [], {}))

    def test_cli_help_completeness(self):
        tree = dict(walk(cli.parser()))
        self.assertIn(("model", "service", "audit"), tree)
        self.assertIn(("next",), tree)
        for path, parser in tree.items():
            for action in parser._actions:
                if isinstance(action, argparse._SubParsersAction):
                    documented = {entry.dest for entry in action._choices_actions
                                  if entry.help and entry.help.strip() and entry.help != argparse.SUPPRESS}
                    self.assertEqual({id(v) for v in action.choices.values()}, {id(action.choices[k]) for k in documented}, path)
                else:
                    self.assertTrue(action.help and action.help.strip(), (path, action.dest))
            if path[:1] == ("model",):
                self.assertIn("--json", parser._option_string_actions, path)

    def test_model_json_between_ids(self):
        args = model_cli.parser().parse_args(["key", "test", "3", "--json", "5"])
        self.assertTrue(args.json)
        self.assertEqual(args.ids, [3, 5])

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
        tree = ast.parse((SOURCE / "governance/checks/check.py").read_text())
        codes = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
                 and isinstance(n.value, str) and re.fullmatch(r"R\d+", n.value)}
        self.assertEqual(codes, {f"R{i}" for i in range(1, 12)})
        from agent_charter.governance.rules import RULES
        self.assertEqual(codes,{k for k in RULES if k.startswith("R")})

    def test_architecture_boundaries(self):
        gateway = ROOT / "app/gateway/server.py"
        self.assertNotIn("sys.path", gateway.read_text())
        subprocess.run([sys.executable, "-EB", "-c",
                        "import sys, server; assert not any(k.startswith('agent_charter') for k in sys.modules)"],
                       cwd=gateway.parent, check=True)
        public = ROOT / "app/gateway/charter_contracts"
        self.assertEqual(public.resolve(), SOURCE / "foundation/contracts")
        files = [gateway, *sorted((SOURCE / "ops/quota").glob("*.py")),
                 *sorted(public.glob("*.py")), *(SOURCE / "ops/status" / (m + ".py") for m in ("status", "runtime", "view"))]
        for file in files:
            source = file.read_text()
            self.assertIsNone(re.search(r"credentials|models\.vault|CHARTER_BILLING_KEYS_FILE", ast.unparse(ast.parse(source))),
                              file)
            for node in ast.walk(ast.parse(source)):
                if not isinstance(node, (ast.ImportFrom, ast.Import)):
                    continue
                module = getattr(node, "module", "") or ""
                for entry in node.names:
                    qualified = (module + "." + entry.name).strip(".")
                    self.assertNotIn("models", qualified.split("."))
                    if file == gateway or file.parent == public:
                        self.assertNotIn("agent_charter", qualified.split("."))
                        self.assertLessEqual(getattr(node, "level", 0), 1)
                    if file == gateway:
                        self.assertIn(qualified.split(".")[0], {
                            "copy", "hashlib", "hmac", "json", "os", "secrets", "subprocess",
                            "threading", "time", "http", "pathlib", "charter_contracts", "sys"})

    def test_dependency_direction(self):
        self.assertLessEqual(len((SOURCE / "cli.py").read_text().splitlines()), 200)
        graph = TopologicalSorter()
        files = [SOURCE / ("workflow/ledger" if m in ("context","board","ledger_snapshot") else "ops/status") / (m + ".py") for m in ("context", "board", "ledger_snapshot", "view", "render", "status")]
        for file in [*files, *(SOURCE / "ops/quota").glob("*.py"), *(SOURCE / "foundation/contracts").glob("*.py")]:
            name = file.relative_to(SOURCE).with_suffix("").as_posix().replace("/", ".").removesuffix(".__init__")
            tree = ast.parse(file.read_text())
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom) or not node.level:
                    continue
                self.assertIn(node, tree.body, name)
                base = file.parents[node.level - 1].relative_to(SOURCE).parts
                modules = [node.module] if node.module else [entry.name for entry in node.names]
                for module in modules:
                    dependency = ".".join((*base, module))
                    if name == "context":
                        self.assertNotEqual(dependency, "board")
                    if name in ("render", "view") or name.startswith("quota"):
                        self.assertNotIn(dependency, ("view", "render", "status"))
                    graph.add(name, dependency)
        graph.prepare()  # Includes imports inside functions and package initializers.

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
        self.assertEqual({p.stem for p in modes}, {"orient", "workflow", "ledger", "git", "review", "ops"})
        self.assertLessEqual(sum(p.stat().st_size for p in modes), 15000)
        for path in modes:
            self.assertLessEqual(path.stat().st_size, 4000, path)
            self.assertRegex(path.read_text(), r"(?s)^# .+\n\nOutcome.+\nDone when .+\n$")
        for path in [route, *modes, ROOT / "README.md", ROOT / "docs/architecture.md"]:
            for link in re.findall(r"\]\((?!https?://)([^)#]+)", path.read_text()):
                self.assertTrue((path.parent / link).is_file(), (path, link))
