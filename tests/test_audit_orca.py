import json
import os
import sqlite3
import subprocess
from datetime import datetime
from threading import Event
from unittest.mock import patch
from agent_charter.adapters import orca
from agent_charter.engine import task as runs
from agent_charter.store import ledger
from agent_charter.engine.gates import worktrees
from agent_charter.engine.context import WorkspaceContext

from _harness import LedgerTestCase


class TestAuditOrca(LedgerTestCase):
    def test_execution_child_requires_dispatch_and_bound_open_parent(self):
        self.add("dev", "--orca-bot", "Team-Dev")
        self.add("lead")
        self.sync_item("--owner", "lead", "--author", "dev", status="in_progress")
        link = dict(kind="dispatch", ref="ctx_demo", title="执行父单42 e19")
        def check(links, bot="Team-Dev", code=1, title="work"):
            child = dict(number=91, title=title, links=links, botName=bot)
            with patch.object(orca, "all_bots", return_value=([child], [])), patch.object(
                    orca, "bot_listing", return_value=([], [])):
                out, _ = self.scan("check", "--scan-dir", str(self.root.parent), "--rules", "R4",
                                   "--all-bots", "--json", code=code)
            return json.loads(out)["checks"]["R4-global"]["status"]
        for title in ("执行父单42 e19", "机主 item42 e19 授权", "机主42 e19本机授权", "item42 实施与送审"):
            self.assertEqual(check([dict(link, title=title)], code=0), "PASS")
        for title in ("参考 item42", "参考 item42 e19", "执行 item420 e19", "父单42，父单43"):
            self.assertEqual(check([dict(link, title=title)]), "WARN")
        retitled = dict(link, title="follow-up")
        self.assertEqual(check([retitled], title="work（父单 42）", code=0), "PASS")
        self.assertEqual(check([], title="work（父单 42）"), "WARN")
        self.assertEqual(check([link], title="work（父单 43）"), "WARN")
        self.assertEqual(check([dict(link, kind="url")]), "WARN")
        self.assertEqual(check([link], bot="Other", code=0), "WARN")
        self.call("task", "close", "42", *self.internal_read, "--summary", "done", "--evidence", "read")
        self.assertEqual(check([link]), "WARN")

    def test_board(self):
        self.start()
        board = self.base/"BOARD.md"
        expected = board.read_bytes()
        board.write_text("stale")
        self.assertEqual(self.report(1)["checks"]["R5"]["status"],"FAIL")
        self.call("next", "--board")
        self.assertEqual(board.read_bytes(),expected)

    def test_shell(self):
        (self.base/"journal"/"bot").mkdir(parents=True)
        self.assertEqual(self.report(1)["checks"]["R1"]["status"],"FAIL")

    def test_leaks(self):
        self.call("task", "log","--bot","bot","entry")
        path = next((self.base/"journal").rglob("*.md"))
        tokens = [prefix + "a"*24 for prefix in ["sk-","ghp_","glpat-","github_pat_","xoxb-","password="]]
        tokens += ["AKIA"+"X"*16, "-----BEGIN "+"OPENSSH PRIVATE KEY-----"]
        with path.open("a") as f:
            f.write("\n".join(tokens))
        result=self.report(1)["checks"]["R2"]
        self.assertEqual(len(result["details"]), len(tokens))
        for token in tokens:
            self.assertNotIn(token,str(result))

    def test_all_bots_local_sqlite_fast_path_and_fallback(self):
        orca_dir = self.root.parent / "Library/Application Support/Orca"
        profile_dir = orca_dir / "profiles/local-default"
        profile_dir.mkdir(parents=True)
        (orca_dir / "orca-profile-index.json").write_text(json.dumps(dict(activeProfileId="local-default")))
        with sqlite3.connect(profile_dir / "profile-state.db") as pdb:
            pdb.execute("CREATE TABLE profile_state_documents(domain TEXT, payload TEXT)")
            bots_payload = [
                dict(id="bot-local-1", name="Local-One", hostId="local"),
                dict(id="bot-local-2", name="Local-Two", hostId="local"),
                dict(id="bot-remote-1", name="Remote-One", hostId="ssh-host"),
            ]
            pdb.execute("INSERT INTO profile_state_documents VALUES ('bots', ?)", (json.dumps(bots_payload),))
        with sqlite3.connect(orca_dir / "bot-items.sqlite") as idb:
            idb.execute("""
                CREATE TABLE items(
                    uid TEXT PRIMARY KEY, number INTEGER, owner_bot_id TEXT, title TEXT,
                    description TEXT, done_means TEXT, status TEXT, updated_at INTEGER,
                    created_at INTEGER, last_activity_at INTEGER, assignee_kind TEXT
                )
            """)
            idb.execute("CREATE TABLE item_links(item_uid TEXT, kind TEXT, ref TEXT, added_event INTEGER)")
            idb.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
                ("u1", 101, "bot-local-1", "Open work", None, "done", "working", 2000, 1000, 2000, None),
                ("u2", 102, "bot-local-1", "Closed work", None, "done", "done", 2000, 1000, 2000, None),
                ("u3", 103, "bot-local-2", "Needs boss", "desc", None, "needs_you", 3000, 1000, 3000, None),
            ])
            idb.execute("INSERT INTO item_links VALUES ('u1', 'dispatch', 'ctx_1', 1)")
        with sqlite3.connect(orca_dir / "orchestration.db") as odb:
            odb.execute("CREATE TABLE dispatch_contexts(id TEXT PRIMARY KEY, task_id TEXT)")
            odb.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY, display_name TEXT, task_title TEXT)")
            odb.execute("INSERT INTO dispatch_contexts VALUES ('ctx_1', 't1')")
            odb.execute("INSERT INTO tasks VALUES ('t1', '执行父单42 e19', 'fallback')")

        listing = [
            dict(id="bot-local-1", name="Local-One", paused=False),
            dict(id="bot-local-2", name="Local-Two", paused=False),
            dict(id="bot-remote-1", name="Remote-One", paused=False),
        ]
        cli_calls = []

        def fake_open(root, bot=None, *, bot_id=None, deadline=None):
            cli_calls.append(bot)
            return [dict(number=201, botName=bot, status="waiting", title="Remote work")]

        with patch.object(orca, "open_items", side_effect=fake_open):
            items, problems = orca.all_bots(self.root, (listing, []))
        self.assertEqual(problems, [])
        self.assertEqual(cli_calls, ["Remote-One"])
        self.assertEqual([(i["number"], i["status"], i["botName"]) for i in items], [
            (101, "in_progress", "Local-One"),
            (103, "needs_you", "Local-Two"),
            (201, "waiting", "Remote-One"),
        ])
        self.assertEqual(items[0]["links"], [dict(kind="dispatch", ref="ctx_1", title="执行父单42 e19")])

        # ORCA_CLI_COMMAND override bypasses local SQLite and falls back to CLI.
        cli_calls.clear()
        with patch.dict(os.environ, ORCA_CLI_COMMAND="custom-orca"), \
                patch.object(orca, "open_items", side_effect=fake_open):
            orca.all_bots(self.root, (listing[:2], []))
        self.assertEqual(cli_calls, ["Local-One", "Local-Two"])

        # Missing orchestration.db with dispatch links transparently falls back to CLI.
        (orca_dir / "orchestration.db").unlink()
        cli_calls.clear()
        with patch.object(orca, "open_items", side_effect=fake_open):
            items, problems = orca.all_bots(self.root, (listing[:2], []))
        self.assertEqual(problems, [])
        self.assertEqual(cli_calls, ["Local-One", "Local-Two"])

        # Schema mismatch on bot-items.sqlite transparently falls back to CLI.
        with sqlite3.connect(orca_dir / "bot-items.sqlite") as idb:
            idb.execute("DROP TABLE items")
        cli_calls.clear()
        with patch.object(orca, "open_items", side_effect=fake_open):
            items, problems = orca.all_bots(self.root, (listing[:2], []))
        self.assertEqual(problems, [])
        self.assertEqual(cli_calls, ["Local-One", "Local-Two"])

    def test_all_bots_collapses_multiple_timeouts(self):
        listing = [dict(name=f"Bot-{i}") for i in range(22)]

        def fake_open(root, bot=None, *, bot_id=None, deadline=None):
            idx = int(bot.split("-")[1])
            if idx < 16:
                raise subprocess.TimeoutExpired("orca", 10)
            if idx == 16:
                raise ValueError("bad json")
            return [dict(number=idx + 1, botName=bot, status="waiting")]

        with patch.object(orca, "open_items", side_effect=fake_open):
            items, problems = orca.all_bots(self.root, (listing, []))
        self.assertEqual(len(items), 5)
        self.assertEqual(len(problems), 2)
        self.assertEqual(
            problems[0],
            "orca item lookup timed out for 16/22 bots (Bot-0, Bot-1, Bot-2, Bot-3, Bot-4, +11 more)",
        )
        self.assertEqual(problems[1], "orca item lookup failed for Bot-16 (ValueError)")

    def test_paused_bot_skipped(self):
        listing = ([dict(name="stop", paused=True), dict(name="active")], [])
        with patch.object(orca, "open_items", return_value=[]) as read:
            self.assertEqual(orca.all_bots(self.root, listing), ([], []))
            read.assert_called_once_with(self.root, "active", bot_id=None, deadline=None)

    def test_wrong_bot_page_is_reported_without_losing_other_bots(self):
        def lookup(root, *args):
            return dict(botName="second", botId="B", items=[dict(number=2)])
        with patch.object(orca, "lookup", side_effect=lookup):
            listing = [dict(name="first"), dict(name="second", id="A"), dict(name="second", id="B")]
            items, errors = orca.all_bots(self.root, (listing, []))
        self.assertEqual([i["number"] for i in items], [2])
        self.assertEqual(errors, ["orca item lookup failed for first (ValueError)",
                                  "orca item lookup failed for second (ValueError)"])

    def test_all_bots_requires_sync(self):
        self.assertIn("--all-bots requires --orca-sync", self.call("check", "--all-bots", code=2))

    def test_all_bots_scan(self):
        parent = self.root
        for name in ("alpha", "beta"):
            self.root = parent / name
            self.root.mkdir()
            self.call("setup", "init")
        self.start()
        pages = self.bot_pages("first", "second", pages={
            ("first", None): self.orca_page([dict(number=1, uid="one", title="alpha")], "next"),
            ("first", "next"): self.orca_page([dict(number=42, title="beta"), dict(number=3, status="done")]),
            ("second", None): self.orca_page([dict(number="1", title="alpha"), dict(number=2, uid="one", title="alpha"),
                                             dict(number=4, title="beta", owner=dict(name="owner"))], "next"),
            ("second", "next"): self.orca_page([dict(number=5, title="unknown")]),
        })
        original = subprocess.run
        commands = []

        def listed(args, **kwargs):
            if args[0] != "local-orca":
                return original(args, **kwargs)
            commands.append(tuple(args[1:]))
            return self.bot_response(pages, args)

        with patch.dict(os.environ, ORCA_CLI_COMMAND="local-orca"), patch("subprocess.run", side_effect=listed):
            out, _ = self.scan("check", "--scan-dir", str(parent), "--orca-sync", "--all-bots",
                               "--strict-orca", "--json", code=1)
        global_check = json.loads(out)["checks"]["R4-global"]
        self.assertEqual(global_check.pop("remediation")["tier"], "read")
        self.assertEqual(global_check, dict(status="WARN", details=[
            "unclaimed item1 (first) alpha", "unclaimed item4 (owner) beta", "unclaimed item5 (second) unknown"]))
        reports = [r["checks"]["R4"] for r in json.loads(out)["repositories"]]
        self.assertEqual([r["details"] for r in reports], [["item1 (first)"], ["item4 (owner)"]])
        for report in reports:
            self.assertFalse(report.get("warnings"))
        self.assertCountEqual(commands, [
            ("bot", "list", "--json"),
            ("bot", "item", "list", "--bot", "first", "--json"),
            ("bot", "item", "list", "--bot", "first", "--json", "--cursor", "next"),
            ("bot", "item", "list", "--bot", "second", "--json"),
            ("bot", "item", "list", "--bot", "second", "--json", "--cursor", "next"),
        ])

    def test_r4_prefers_unique_roster_then_text_and_groups_ambiguity(self):
        parent = self.root
        for name in ("alpha", "beta"):
            self.root = parent / name
            self.root.mkdir()
            self.call("setup", "init")
            self.add("shared", "--orca-bot", "Shared")
        self.add("project", "--orca-bot", "Project-Builder")
        self.add("generic", "--orca-bot", "Hub-Coordinator")
        self.call("team","set","generic","--role","coordinator")
        items = [dict(number=10, botName="project-builder", title="alpha", owner=dict(name="Other")),
                 dict(number=11, botName="Shared", description="alpha"),
                 dict(number=12, botName="Shared"),
                 dict(number=13, botName="Hub-Coordinator"),
                 dict(number=14, botName="Other", title="alpha and beta"),
                 dict(number=15, botName="Other"),
                 dict(number=16, botName="Project-Builder")]
        with patch.object(orca, "lookup", return_value=dict(items=items)):
            out, _ = self.scan("check", "--scan-dir", str(parent), "--orca-sync", "--rules", "R4",
                               "--json", code=1)
            report = json.loads(out)
        local = [r["checks"]["R4"] for r in report["repositories"]]
        self.assertEqual([r["details"] for r in local], [["item11"], ["item10", "item16"]])
        self.assertFalse(any(r.get("warnings") for r in local))
        for number in (12, 13, 14, 15):
            self.assertEqual(str(report["checks"]["R4-global"]["details"]).count(f"item{number} "), 1)

    def test_global_claims_and_current_bot(self):
        parent = self.root
        for name, ident in (("alpha", "42"), ("beta", "99")):
            self.root = parent / name
            self.root.mkdir()
            self.call("setup", "init")
            self.open_run(ident=ident)
        path = next((self.root/".charter"/"runs").glob("*.md"))
        path.write_text(path.read_text().replace("source: manual", 'source: "orca:43"'))
        self.call("task", "close", "99", *self.internal_read, "--summary", "done", "--evidence", "tests")
        args = ("check", "--scan-dir", str(parent), "--orca-sync", "--strict-orca")
        items = [dict(number=n, title="unrelated") for n in (42, 43)]
        with patch.object(orca, "lookup", return_value=dict(items=items)) as lookup:
            out, _ = self.scan(*args, "--json")
            self.assertNotIn("unclear repository", out)
            self.assertEqual(json.loads(out)["checks"]["R4-global"], dict(status="PASS", details=[]))
            self.assertEqual([c.args[1:] for c in lookup.call_args_list],
                             [("bot", "list", "--json"), ("bot", "item", "list", "--json")])
        with patch.object(orca, "open_items", return_value=items):
            self.assertEqual(orca.reconcile(self.root / ".charter", True), ("PASS", []))
        with patch.object(orca, "open_items", return_value=[dict(number=42, title="beta")]):
            self.assertEqual(orca.reconcile(self.root / ".charter", True), ("FAIL", ["item42"]))
        items.append(dict(number=44, title="other\nwork /workspaces/foreign"))
        with patch.object(orca, "lookup", return_value=dict(items=items, botName="current-bot")):
            out, _ = self.scan(*args)
            self.assertEqual(out.count("WARN R4-global"), 1)
            self.assertIn("unclaimed item44 (current-bot) other work", out)
            self.assertNotIn("R4-global", self.report(0, "--orca-sync")["checks"])
        self.assertNotIn("checks", json.loads(self.scan("check", "--scan-dir", str(parent), "--json")[0]))

    def test_global_partial_lookup(self):
        pages = self.bot_pages("first", "offline", pages={
            ("first", None): self.orca_page([dict(number=7, title="investigate")]),
            ("offline", None): ValueError(),
        })

        original = subprocess.run

        def listed(args, **kwargs):
            if args[0] != "local-orca":
                return original(args, **kwargs)
            return self.bot_response(pages, args)

        with patch.dict(os.environ, ORCA_CLI_COMMAND="local-orca"), patch("subprocess.run", side_effect=listed):
            report = self.report(1, "--scan-dir", str(self.root), "--orca-sync", "--all-bots", "--strict-orca")
        local = report["repositories"][0]["checks"]["R4"]
        self.assertEqual(local["status"], "PASS")
        self.assertNotIn("offline", str(local))
        self.assertEqual(report["checks"]["R4-global"].pop("remediation")["tier"], "read")
        self.assertEqual(report["checks"]["R4-global"], dict(status="FAIL", details=[
            "orca item lookup failed for offline (ValueError)", "unclaimed item7 (first) investigate"]))

    def test_all_bots_discovery_errors(self):
        for failure in (FileNotFoundError(), subprocess.CompletedProcess([], 0, "invalid"),
                        subprocess.CompletedProcess([], 0, '{"ok":false,"result":{"bots":[]}}'),
                        subprocess.CompletedProcess([], 0, '{"result":{"bots":{}}}')):
            for strict in (False, True):
                with patch("subprocess.run", side_effect=[failure]):
                    status, messages = orca.reconcile(self.base, strict, orca.all_bots(self.root))
                self.assertEqual(status, "FAIL" if strict else "WARN")
                self.assertIn("bot list", messages[0])

    def test_all_bots_partial_failure(self):
        for strict in (False, True):
            pages = self.bot_pages("first", "second", pages={
                ("first", None): self.orca_page([dict(number=1)], "next"),
                ("first", "next"): subprocess.TimeoutExpired("orca", 5),
                ("second", None): self.orca_page([dict(number=2)]),
            })
            second_ready = Event()

            def listed(args, **kwargs):
                # Force the second bot to reply first without mocking production pagination.
                bot = args[args.index("--bot")+1] if "--bot" in args else None
                if bot == "first":
                    self.assertTrue(second_ready.wait(3))
                response = self.bot_response(pages, args)
                if bot == "second":
                    second_ready.set()
                return response

            with patch("subprocess.run", side_effect=listed) as run:
                snapshot = orca.all_bots(self.root)
                result = orca.reconcile(self.base, strict, snapshot)
            self.assertCountEqual([tuple(call.args[0][1:]) for call in run.call_args_list], list(pages))
            self.assertEqual([(i["number"], i["botName"]) for i in snapshot[0]], [(1, "first"), (2, "second")])
            self.assertEqual(snapshot[1], ["orca item lookup failed for first (TimeoutExpired)"])
            self.assertEqual(result[0], "FAIL" if strict else "WARN")
            self.assertIn("first", next(x for x in result[1] if "TimeoutExpired" in x))
            self.assertEqual(sorted(x for x in result[-1] if x.startswith("item")),
                             ["item1 (first) (unclear repository)", "item2 (second) (unclear repository)"])

    def test_all_bots_strict_exit(self):
        for strict in (False, True):
            flags = ["--orca-sync", "--all-bots"]
            if strict:
                flags.append("--strict-orca")
            for pages in ([FileNotFoundError()], [dict(bots=[dict(name="first")]), ValueError()]):
                with patch.object(orca, "lookup", side_effect=pages):
                    report = self.report(int(strict), *flags)
                self.assertEqual(report["checks"]["R4"]["status"], "FAIL" if strict else "WARN")

    def test_all_bots_failed_response_and_repeated_cursor(self):
        pages = self.bot_pages("first", "second", pages={
            ("first", None): subprocess.CompletedProcess([], 0, '{"ok":false,"result":{"items":[]}}'),
            ("second", None): self.orca_page([], "same"),
            ("second", "same"): self.orca_page([], "same"),
        })
        with patch("subprocess.run", side_effect=lambda args, **kw: self.bot_response(pages, args)):
            status, messages = orca.Scan(True)(self.base, False)
        self.assertEqual(status, "WARN")
        self.assertEqual(len(messages), 2)
        self.assertIn("first", messages[0])
        self.assertIn("second", messages[1])

    def test_all_bots_cursor_limit(self):
        pages = [self.bot_list("first"), self.orca_page([], "one"), self.orca_page([], "two")]
        with patch.object(orca, "MAX_PAGES", 2), patch("subprocess.run", side_effect=pages):
            status, messages = orca.reconcile(self.base, False, orca.all_bots(self.root))
        self.assertEqual(status, "WARN")
        self.assertIn("first", messages[0])

    def test_orca_pagination(self):
        pages = [self.orca_page([dict(number=42), dict(number=3, status="done")], "123:42"), self.orca_page([dict(number=43)])]
        with patch.dict(os.environ, ORCA_CLI_COMMAND="local-orca"), patch("subprocess.run", side_effect=pages) as run:
            self.assertEqual([i["number"] for i in orca.open_items(self.root)], [42, 43])
            cmd = ["local-orca", "bot", "item", "list", "--json"]
            self.assertEqual([c.args[0] for c in run.call_args_list], [cmd, cmd + ["--cursor", "123:42"]])

    def test_orca_repeated_cursor(self):
        page = self.orca_page([], "same")
        for strict in (False, True):
            with patch("subprocess.run", side_effect=[page, page]) as run:
                status, details = orca.reconcile(self.base, strict)
                self.assertEqual(status, "FAIL" if strict else "WARN")
                self.assertIn("skipped", details[0])
                self.assertEqual(run.call_count, 2)

    def test_orca_partial_lookup(self):
        page = self.orca_page([dict(number=42, title=self.root.name)], "next")
        with patch("subprocess.run", side_effect=[page, subprocess.TimeoutExpired("orca", 5)]):
            status, missing, warnings = orca.reconcile(self.base, False)
            self.assertEqual((status, missing), ("FAIL", ["item42"]))
            self.assertIn("TimeoutExpired", warnings[0])

    @patch.object(orca, "bot_listing", return_value=([], []))
    def test_orca_ownership(self, listing):
        parent = self.root
        self.root = parent/"alpha-lib"
        self.root.mkdir()
        self.base = self.root/".charter"
        self.call("setup", "init")
        (parent/"beta-app"/".git").mkdir(parents=True)
        foreign = [dict(number=1, title="Update beta-app report"),
                   dict(number=2, description="~/worktrees/external/new")]
        unknown = [dict(number=497, title="Audit workflow"),
                   dict(number=4, title="alpha-lib-old"),
                   dict(number=5, title="alpha-lib and beta-app")]
        local = [dict(number=42, title="Fix alpha-lib"),
                 dict(number=43, links=[dict(ref=str(self.root/"README.md"))]),
                 dict(number=44, description="~/workspaces/alpha-lib/docs")]
        with patch.object(orca, "open_items", return_value=foreign):
            self.assertEqual(self.report(0, "--orca-sync")["checks"]["R4"]["status"], "PASS")
        with patch.object(orca, "open_items", return_value=unknown):
            report = self.report(0, "--orca-sync", "--strict-orca")
            self.assertEqual(report["checks"]["R4"]["status"], "WARN")
            self.assertEqual(len(report["warnings"]), 3)
        with patch.object(orca, "open_items", return_value=foreign + unknown + local):
            report = self.report(1, "--orca-sync")
            self.assertEqual(report["errors"], ["R4 item42", "R4 item43", "R4 item44"])
            self.assertEqual(len(report["warnings"]), 3)
            self.assertIn("WARN R4 item4", self.call("check", "--orca-sync", code=1))

    def test_orca_unavailable(self):
        from agent_charter.engine import gates
        with patch.dict(os.environ, PATH=str(self.root), ORCA_CLI_COMMAND="missing-orca"):
            with patch.object(gates, "worktrees", return_value=("SKIP", [])):
                self.assertTrue(self.report(0, "--orca-sync")["warnings"])
                self.report(1, "--orca-sync", "--strict-orca")

    def test_worktrees(self):
        def git(*args):
            subprocess.run(["git","-C",str(self.root),*args],check=True,capture_output=True)
        git("init")
        git("-c","user.name=Test","-c","user.email=test@example.org","commit","--allow-empty","-m","initial")
        wt=self.root/"secondary"
        git("worktree","add","-b","work",str(wt))
        self.assertEqual(worktrees(WorkspaceContext(self.base)), ("PASS", []))
        os.utime(wt / ".git", (1, 1))
        self.assertEqual(worktrees(WorkspaceContext(self.base)),("FAIL",[str(wt)]))
        (wt/"changed").touch()
        self.assertEqual(worktrees(WorkspaceContext(self.base)),("PASS",[]))

    def test_active_and_closed_worktrees(self):
        self.init_repo()
        self.team()
        self.open_run("--branch", "feature")
        for branch in ("feature", "wip/item42-fix", "wip/item420"):
            wt = self.root / branch
            self.git("worktree", "add", "-q", "-b", branch, str(wt))
            os.utime(wt / ".git", (1, 1))
        orphan = self.root / "wip/item420"
        self.assertEqual(worktrees(WorkspaceContext(self.base)), ("FAIL", [str(orphan)]))
        self.call("task", "handoff", "42", "--to", "qa", "--status", "in_review")
        self.assertEqual(worktrees(WorkspaceContext(self.base)), ("FAIL", [str(orphan)]))
        self.finish("--exempt", "no code")
        self.assertEqual(len(worktrees(WorkspaceContext(self.base))[1]), 3)
        (self.root / "wip/item42-fix" / "dirty").touch()
        self.assertEqual(len(worktrees(WorkspaceContext(self.base))[1]), 2)

    def test_rollback(self):
        self.start()
        run = next((self.base/"runs").iterdir())
        original = run.read_bytes()
        with patch("agent_charter.cli.write.journal", side_effect=OSError("disk error")):
            self.call("task", "close","42",*self.internal_read, "--summary","done","--evidence","test",code=2)
        self.assertEqual(original,run.read_bytes())
        self.report()

    def test_identifier_suffix(self):
        self.call("task", "start","nested-item42","--owner","bot","--title","other")
        self.start()
        self.call("task", "log","42","message","--bot","bot")
        self.report()

    def test_broken_closed_schema(self):
        self.start()
        self.call("task", "close","42",*self.internal_read, "--summary","done","--evidence","test")
        path = next((self.base/"runs").iterdir())
        path.write_text(path.read_text().replace("- Evidence: test","- Evidence: "))
        self.assertEqual(self.report(1)["checks"]["R1"]["status"],"FAIL")

    def test_missing_ledger_checks(self):
        missing = str(self.root/"missing")
        self.call("next", "--stale", "--root", missing, code=2)
        self.assertIn(missing, self.call("check", "--root", missing, code=2))

    def test_stale_missing_ledger(self):
        output = self.call("next", "--stale", "--root", str(self.root/"missing"), "--fail-on-stale", code=2)
        self.assertIn("missing .charter/", output)

    def test_stale_invalid_ledger(self):
        self.start()
        next((self.base/"runs").iterdir()).write_text("broken frontmatter")
        output = self.call("next", "--stale", "--json", "--fail-on-stale", code=2)
        self.assertIn("invalid frontmatter", output)

    def test_stale_io_error(self):
        with patch.object(ledger, "records", side_effect=FileExistsError("read error")):
            self.assertIn("read error", self.call("next", "--stale", "--fail-on-stale", code=2))

    def test_multi_root(self):
        parent = self.root
        (parent/"ignored"/"nested"/".charter").mkdir(parents=True)
        for name in ("beta", "alpha"):
            self.root = parent/name
            self.root.mkdir()
            self.call("setup", "init")
        roots = [str(parent/name) for name in ("alpha", "beta")]
        scan = ("--scan-dir", str(parent))
        explicit = ("--root", roots[0], "--root", roots[1])
        for cmd in ("check", "stale"):
            for flags in (scan, explicit, ("--root", roots[0] + "/.", *scan)):
                out, _ = self.scan(*(["check"] if cmd == "check" else ["next", "--stale"]), *flags, "--json")
                repos = json.loads(out)["repositories"]
                self.assertEqual([r["root"] for r in repos], roots)
                self.assertEqual([r["exit_code"] for r in repos], [0, 0])
                self.assertIn("checks" if cmd == "check" else "stale", repos[0])
                out, _ = self.scan(*(["check"] if cmd == "check" else ["next", "--stale"]), *flags)
                self.assertLess(out.index(roots[0]), out.index(roots[1]))
        self.scan("next", "--stale", *scan, "--fail-on-stale")
        with patch.object(runs, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2001, 1, 1)
            self.start()
        self.scan("next", "--stale", *scan)
        self.scan("next", "--stale", *scan, "--fail-on-stale", code=3)
        (self.root/".charter"/"BOARD.md").write_text("outdated")
        self.scan("check", *scan, code=1)
        bad = parent/"beta"/".charter"/"runs"
        bad.mkdir()
        (bad/"bad.md").write_text("broken")
        for cmd in (("next", "--stale", "--fail-on-stale"), ("check",)):
            for flags, target in [(scan, roots[1]), (("--root", roots[0], "--root", str(parent/"missing")), "missing"),
                                  (("--scan-dir", str(parent/"absent")), "absent")]:
                out, err = self.scan(*cmd, *flags, "--json", code=2)
                self.assertIn(target, err)
                self.assertIn(target, json.loads(out)["repositories"][-1]["root"])
                self.assertIn(target, self.scan(*cmd, *flags, code=2)[1])

    def test_multi_read_error(self):
        other = self.root/"other"
        other.mkdir()
        self.call("setup", "init", root=other)
        for command in ("check", "stale"):
            with patch.object(ledger, "records", side_effect=[PermissionError("denied"), {}]):
                out, err = self.scan("--root", str(self.root), *(["check"] if command == "check" else ["next", "--stale"]), "--root", str(other),
                                     "--json", code=2)
            self.assertIn("denied", err)
            self.assertIn(str(self.root), err)
            self.assertEqual([r["exit_code"] for r in json.loads(out)["repositories"]], [2, 0])
