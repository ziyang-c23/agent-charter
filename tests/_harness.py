import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch
from agent_charter.core import rules
from agent_charter.cli import main
from agent_charter.store.ledger import root_at, read, save

class LedgerTestCase(unittest.TestCase):
    internal_read = ("--exempt", "read only", "--notify-exempt", "internal task")

    digest = "ab" * 32

    receipt = "lark:om_" + "ab" * 16

    approve = ("task", "review", "42", "--by", "qa", "--verdict", "pass")

    models = ("--author-model", "gpt-6.3-astra", "--reviewer-model", "gemini-4-pro")

    closing = ("task", "close", "42", "--summary", "done", "--evidence", "tests")

    def setUp(self):
        tmp = Path.home() / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=tmp)
        self.addCleanup(self.temp.cleanup)
        # Keep R4 sibling discovery and home workspace claims inside this fixture.
        home = Path(self.temp.name)
        isolated_home = patch.dict(os.environ, HOME=str(home))
        isolated_home.start()
        self.addCleanup(isolated_home.stop)
        self.root = home / "project"
        self.root.mkdir()
        self.base = self.root / ".charter"
        isolated = patch("agent_charter.adapters.bots.default_dir", return_value=self.root / "bots")
        isolated.start()
        self.addCleanup(isolated.stop)
        self.call("setup", "init")

    def call(self, *args, code=0, root=None):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            try:
                result = main(["--root", str(root or self.root), "--date", "2026-12-12", *args])
            except SystemExit as exc:
                result = exc.code
        self.assertEqual(result, code, out.getvalue())
        return out.getvalue()

    def report(self, code=0, *args):
        return json.loads(self.call("check", "--json", *args, code=code))

    def start(self):
        self.call("task", "start", "ITEM42", "--owner", "bot", "--title", ' text: "true"\n\u96ea ')

    def decide(self, slug, *args, title="Review", day="2026-12-12", root=None, code=0):
        root = root or self.root
        self.call("decide", "add", "--date", day, "--slug", slug, "--title", title,
                  "--why", "evidence", "--conclusion", "ship", *args, code=code, root=root)
        return root / ".charter" / "decisions" / f"{day}-{slug}.md"

    def priors(self, *args):
        return json.loads(self.call("decide", "search", *args, "--json"))

    def orca_page(self, items, cursor=None):
        result = dict(items=items, nextCursor=cursor)
        return subprocess.CompletedProcess([], 0, json.dumps(dict(result=result)))

    def bot_list(self, *names):
        result = dict(bots=[dict(name=name) for name in names], unreachable=[])
        return subprocess.CompletedProcess([], 0, json.dumps(dict(ok=True, result=result)))

    def bot_pages(self, *names, pages):
        """Route mock responses by CLI arguments, independent of worker scheduling."""
        routes = {("bot", "list", "--json"): self.bot_list(*names)}
        for (name, cursor), response in pages.items():
            command = ("bot", "item", "list", "--bot", name, "--json")
            if cursor is not None:
                command += ("--cursor", cursor)
            routes[command] = response
        return routes

    @staticmethod
    def bot_response(routes, args):
        result = routes[tuple(args[1:])]
        if isinstance(result, Exception):
            raise result
        return result

    def add(self, ident, *args, code=0, root=None):
        return self.call("team", "add", ident, "--name", "Bot", "--role", "Review | QA", *args, code=code, root=root)

    def roster(self):
        return json.loads(self.call("team", "list", "--json"))

    def local_bot(self, directory, **fields):
        path = self.root / "bots" / directory
        path.mkdir(parents=True)
        (path / "bot.json").write_text(json.dumps(fields))
        (path / "MEMORY.md").write_text("unrelated")

    def sync_bots(self, *flags):
        return json.loads(self.call("team", "sync-orca", "--bots-dir", str(self.root/"bots"),
                                    "--json", *flags))

    def sync_item(self, *args, status="waiting", cursor="e2", events=(), code=0):
        item = dict(number=42, title="Review", createdAt=1797075956542, status=status,
                    description="Notes", links=[dict(kind="dispatch", ref="docs")], doneMeans="QA", lastEventId=cursor,
                    closedAt=None, closeNote="Resolved")
        response = json.dumps(dict(ok=True, result=dict(item=item, events=events)))
        with patch.dict(os.environ, ORCA_CLI_COMMAND="local-orca"), patch(
                "subprocess.run", return_value=subprocess.CompletedProcess([], 0, response)) as run:
            self.call("task", "sync", "orca", "42", *args, code=code)
            return run.call_args.args[0] if run.called else None

    def snapshot(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.base.rglob("*.md")}

    def subproject(self, name):
        sub = self.root / "tools" / name
        sub.mkdir(parents=True)
        (sub / name).touch()
        with patch.object(self, "root", sub):
            return self.init_repo()

    def team(self):
        self.add("bot")
        self.add("qa")
        return self.base/"runs"/"2026-12-12-item42.md"

    def open_run(self, *args, ident="42", code=0):
        return self.call("task", "start", ident, "--owner", "bot", "--title", "work", *args, code=code)

    def finish(self, *args, code=0):
        return self.call(*self.closing, "--notify-exempt", "internal task", *args, code=code)

    def check_committed_models(self, *flags, blocked=True):
        self.team()
        self.open_run()
        sha = self.init_repo()
        self.call(*self.approve, "--commit", sha, *flags, code=2 if blocked else 0)
        if blocked:
            self.finish("--commit", sha, code=2)
            self.finish("--commit", sha, "--exempt", "legacy record")
            path = next((self.base/"runs").iterdir())
            fields, body = read(path)
            fields.update(review="pass", reviewer="qa", reviewed_sha=sha)
            fields.update({k[2:].replace("-", "_"): v for k, v in zip(flags[::2], flags[1::2])})
            save(path, fields, body)
        else:
            self.finish("--commit", sha)
        return self.report(0, "--all-history")["checks"]["R7"]

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True).strip()

    def init_repo(self):
        self.git("init", "-q", "-b", "main")
        (self.root/"tracked").touch()
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "initial")
        return self.git("rev-parse", "HEAD")

    def check_shared_ledger(self, profiles):
        if profiles:
            (self.base/"members").mkdir()
            (self.base/"members"/"bot.md").touch()
            self.add("bot", "--profile", "members/bot.md")
        rules = ".charter/*\n!.charter/members/\n" if profiles else ".charter/\n"
        (self.root/".gitignore").write_text(rules)
        self.init_repo()
        self.start()
        linked = self.root/"linked"
        self.git("worktree", "add", "-q", "-b", "feature", str(linked))
        if profiles:
            self.assertEqual(list((linked/".charter").iterdir()), [linked/".charter"/"members"])
        else:
            self.assertFalse((linked/".charter").exists())
        # Keep the child active: a clean, already merged branch is stale under R3.
        (linked/"tracked").write_text("in progress")
        nested = linked/"nested"
        nested.mkdir()
        original = subprocess.run
        def listed(args, **kwargs):
            if args[1:4] == ["bot", "list", "--json"]:
                return self.bot_list("bot", "other")
            if args[1:4] == ["bot", "item", "list"]:
                self.assertEqual(kwargs["cwd"], self.root)
                return self.orca_page([dict(number=42, title=self.root.name)])
            return original(args, **kwargs)

        for cwd in (self.root, linked, nested):
            with self.subTest(cwd=cwd), patch("pathlib.Path.cwd", return_value=cwd):
                self.assertEqual(root_at(None), self.root)
                self.assertEqual(root_at(str(linked)), linked)
                out = io.StringIO()
                with redirect_stdout(out), patch("subprocess.run", side_effect=listed):
                    result = main(["check", "--json", "--orca-sync", "--stale-hours", "999999"])
                self.assertEqual(result, 0, out.getvalue())
                checks = json.loads(out.getvalue())["checks"]
                for rule in ("R1", "R2", "R3", "R4", "R5", "R6", "R7"):
                    self.assertEqual(checks[rule]["status"], "PASS", rule)

    def scan(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = main(list(args))
        self.assertEqual(result, code, err.getvalue())
        return out.getvalue(), err.getvalue()

    def schedule(self, ident="patrol", *args, code=0):
        return self.call("task", "schedule", "add", ident, "--owner", "bot", "--every", "15m",
                         "--max-age", "2h", *args, code=code)

    def heartbeat(self, status="ok", *args, code=0):
        return self.call("task", "schedule", "heartbeat", "patrol", "--bot", "qa", "--status", status, *args, code=code)

    def schedules(self):
        return json.loads(self.call("next", "--board", "--json"))["schedules"]


def fixtures():
    suffix = "synthetic" * 4
    return [prefix + suffix for prefix in ("sk-", "Bearer ", "AIza", "ya29.", "ghp_", "AKIA")] + [
        "worker" + "@" + "domain.invalid", ".".join(["192", "0", "2", "35"]),
        "-"*5 + "BEGIN PRIVATE KEY" + "-"*5 + "\n" + suffix,
    ]


class ObservationTestCase(LedgerTestCase):
    def setUp(self):
        super().setUp()
        self.home = self.root.parent
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {"HOME": str(self.home)}, clear=True))
