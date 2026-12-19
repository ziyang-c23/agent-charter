import hashlib
import json
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta
from unittest.mock import patch
from agent_charter.adapters import orca
from agent_charter.store import schedules
from agent_charter.cli import main
from agent_charter.store.ledger import read

from _harness import LedgerTestCase


class TestMembersSchedules(LedgerTestCase):
    def test_member_upgrade(self):
        self.add("bot")
        header = (self.base/"MEMBERS.md").read_text().splitlines()[0]
        self.assertEqual(header, "| ID | Name | Role | Engine | Model | OrcaBot | Status | Profile |")
        self.assertEqual(self.roster(), [dict(id="bot", name="Bot", role="Review | QA",
                         status="active", profile="", engine="", model="—", orca_bot="")])
        for args in (("bot",), ("no", "--name", "x"), ("bot", "--engine", "a\nb"),
                     ("bot", "--profile", "unknown")):
            self.call("team", "set", *args, code=2)
        self.call("team", "set", "bot", "--name", "Dev", "--role", "QA", "--engine",
                  "codex", "--model", "gpt-5", "--orca-bot", "DevBot")
        self.assertEqual((self.base/"MEMBERS.md").read_text().splitlines()[0],
                         "| ID | Name | Role | Engine | Model | OrcaBot | Status | Profile |")
        self.assertIn("codex · gpt-5", (self.base/"BOARD.md").read_text())
        self.add("other")
        self.call("team", "set", "other", "--status", "inactive")
        self.assertEqual(self.roster()[1]["status"], "inactive")
        self.assertEqual(self.roster()[0]["orca_bot"], "DevBot")
        self.report()

    def test_member_placeholders(self):
        self.add("a", "--orca-bot", "A")
        self.add("b", "--orca-bot", "—")
        self.assertEqual([m["model"] for m in self.roster()], ["default", "—"])
        self.assertIn("| b | Review \\| QA | — | active |", (self.base/"BOARD.md").read_text())

    def test_member_sync(self):
        self.add("bot")
        self.add("alias", "--orca-bot", "qa")
        self.call("team", "set", "alias", "--model", "claude-opus-5-5")
        self.local_bot("bot", name="Bot", model="gpt-5", token="unrelated")
        bots = [dict(name="BOT", agent="codex", model=None), dict(name="QA", agent="claude"),
                dict(name="X-New", agent="codex"), dict(name="y"), dict(name="x-paused", paused=True)]
        with patch.object(orca, "lookup", return_value=dict(bots=bots)):
            before = self.snapshot()
            preview = self.sync_bots("--dry-run")
            self.assertEqual(before, self.snapshot())
            self.assertEqual(preview["updated"], ["bot", "alias"])
            self.assertNotIn("unrelated", str(preview))
            self.sync_bots()
            self.assertEqual([m["model"] for m in self.roster()], ["gpt-5", "claude-opus-5-5"])
            self.assertIn("codex · gpt-5", (self.base/"BOARD.md").read_text())
            bots[1]["model"] = "claude-sonnet"
            result = self.sync_bots("--add-missing", "--match-prefix", "x-")
            self.assertEqual(result["added"], ["x-new"])
            self.assertEqual([m["model"] for m in self.roster()], ["gpt-5", "claude-sonnet", "default"])
            self.assertEqual(self.sync_bots()["updated"], [])
            self.assertNotIn("unrelated", (self.base/"MEMBERS.md").read_text())

    def test_sync_failure_keeps_active(self):
        self.add("bot", "--orca-bot", "remote")
        self.add("local")
        self.local_bot("local", agent="codex")
        with patch.object(orca, "lookup", side_effect=FileNotFoundError()):
            self.assertTrue(self.sync_bots()["warnings"])
        self.assertEqual([m["status"] for m in self.roster()], ["active"] * 2)
        self.assertEqual(self.roster()[1]["model"], "default")

    def test_orca_drift(self):
        self.add("missing", "--orca-bot", "gone")
        self.add("dev", "--engine", "antigravity", "--model", "gpt-5", "--orca-bot", "Dev")
        self.add("blank", "--orca-bot", "blank", "--engine", "codex")
        self.call("team", "add", "boss", "--name", "Boss", "--role", "human")
        self.local_bot("gone", agent="codex")
        self.assertNotIn("R9", self.report()["checks"])
        bots = [dict(name="Dev", agent="claude", model="claude-opus-5-5"), dict(name="blank", agent="codex")]
        flags = ("--orca-sync", "--bots-dir", str(self.root/"bots"))
        with patch.object(orca, "lookup", return_value=dict(bots=bots, items=[])):
            for strict in (False, True):
                report = self.report(int(strict), *flags, *(["--strict-orca"] if strict else []))
                r9 = report["checks"]["R9"]
                self.assertEqual(r9["status"], "FAIL" if strict else "WARN")
                hard = {"missing_orca_bot", "engine_drift", "model_drift"}
                self.assertEqual({f["code"] for f in r9["findings"]}, hard | {
                    "model_engine_mismatch", "model_unset", "orphan_bot_dir"})
                for f in r9["findings"]:
                    self.assertNotEqual(f["member_id"], "boss")
                    self.assertEqual(f["severity"], "FAIL" if strict and f["code"] in hard else "WARN")
                    self.assertTrue({"message", "expected", "actual", "target"} <= f.keys())
                self.assertEqual(len(report["errors"]), 3 if strict else 0)

    def test_global_orphans_once(self):
        self.local_bot("obsolete", agent="codex")
        sibling = self.root/"second"
        sibling.mkdir()
        self.call("setup", "init", root=sibling)
        with patch.object(orca, "lookup", return_value=dict(bots=[], items=[])):
            result = self.report(0, "--root", str(sibling), "--orca-sync", "--strict-orca")
        self.assertEqual(len(result["repositories"]), 2)
        self.assertTrue(all(not r["checks"]["R9"]["findings"] for r in result["repositories"]))
        self.assertEqual(result["checks"]["R9-global"]["findings"], [
            dict(code="orphan_bot_dir", severity="WARN", member_id=None, target="obsolete",
                 expected="listed bot", actual=None, message="orphan_bot_dir obsolete directory absent from Orca list")])

    def test_partial_listing_and_symlinks(self):
        self.add("dev", "--orca-bot", "DEV")
        self.local_bot("local", name="DEV", agent="codex", model="gpt-5", paused=True)
        self.local_bot("gone", agent="claude")
        source = self.root/"bots"/"gone"/"bot.json"
        (self.root/"bots"/"linked").symlink_to(source.parent, target_is_directory=True)
        source.unlink()
        source.symlink_to(source.parent/"MEMORY.md")
        with patch.object(orca, "lookup", return_value=dict(items=[], bots=[], unreachable=["host"])):
            result = self.sync_bots()
            self.assertEqual(result["updated"], ["dev"])
            self.assertEqual(self.roster()[0]["model"], "gpt-5")
            report = self.report(0, "--orca-sync", "--strict-orca")
            self.assertEqual(report["checks"]["R9"]["findings"], [])
            self.assertEqual(len(report["warnings"]), 1)

    def test_bot_identity_and_redaction(self):
        self.add("alias", "--orca-bot", "local-id")
        self.local_bot("local-id", id="123", name="NewName", agent="codex", model="gpt-5")
        sensitive = "sk-" + "x"*24
        bots = [dict(name="Remote", id="123", agent="codex", model=sensitive, token=sensitive)]
        with patch.object(orca, "lookup", return_value=dict(bots=bots, items=[])):
            self.assertNotIn(sensitive, str(self.sync_bots("--add-missing")))
            self.assertEqual(len(self.roster()), 1)
            self.assertEqual(self.roster()[0]["model"], "gpt-5")
            self.assertEqual(self.report(0, "--orca-sync")["checks"]["R9"]["status"], "PASS")

    def test_active_profile_latest_chat_evidence(self):
        self.add("qa", "--engine", "codex", "--model", "gpt-5", "--orca-bot", "Dev")
        root = self.root.parent / "Library/Application Support/Orca"
        profile = root / "profiles/fixture"
        profile.mkdir(parents=True)
        (root / "orca-profile-index.json").write_text(json.dumps(dict(activeProfileId="fixture")))
        bot = dict(id="bot-id", name="Dev", agent="codex")
        row = dict(bot, chatSessionId="home", hostId="local", folderWorkspaceId="folder-id")
        with closing(sqlite3.connect(profile / "profile-state.db")) as db:
            db.execute("CREATE TABLE profile_state_documents(domain, payload)")
            db.execute("INSERT INTO profile_state_documents VALUES ('bots', ?)", (json.dumps([row]),))
            db.commit()
        with closing(sqlite3.connect(root / "orchestration.db")) as db:
            db.execute("CREATE TABLE bot_conversation_acts_for(session_id PRIMARY KEY)")
            db.executemany("INSERT INTO bot_conversation_acts_for VALUES (?)", [("home",), ("recent",), ("peer",)])
            db.commit()
        with closing(sqlite3.connect(root / "agent-session-domain.db")) as db, patch.object(
                orca, "lookup", return_value=dict(bots=[bot])):
            db.execute("CREATE TABLE agent_session_records(session_id PRIMARY KEY, record_json)")
            def check(model, workspace="folder:folder-id", provider="codex", code=0):
                session = dict(sessionId="home", provider=provider, options=dict(model=model),
                               lastTurn=dict(state="settled", outcome="success", at=10),
                               location=dict(workspaceId=workspace, executionHostId="local"))
                db.execute("INSERT OR REPLACE INTO agent_session_records VALUES ('home', ?)", (json.dumps(session),))
                db.commit()
                return self.report(code, "--rules", "R9", "--strict-orca")["checks"]["R9"]
            self.assertEqual(check("gpt-5")["status"], "PASS")
            self.assertEqual(check("gpt-6", code=1)["findings"][0]["code"], "model_drift")
            self.assertEqual(check(None)["status"], "SKIP")
            for value in ("default", "unknown", "codex", "sk-" + "x"*24):
                self.assertEqual(check(value)["status"], "SKIP")
            self.assertNotEqual(check("gpt-5", "folder:foreign")["status"], "PASS")
            self.assertNotEqual(check("gpt-5", provider="claude", code=1)["status"], "PASS")
            def insert(sid, model, at, state="settled", outcome="success", host="local"):
                value = dict(sessionId=sid, provider="codex", options=dict(model=model),
                             lastTurn=dict(state=state, outcome=outcome, at=at),
                             location=dict(workspaceId="folder:folder-id", executionHostId=host))
                db.execute("INSERT OR REPLACE INTO agent_session_records VALUES (?, ?)", (sid, json.dumps(value)))
            insert("recent", "gpt-5", 20)
            with closing(sqlite3.connect(root / "orchestration.db")) as dispatch:
                dispatch.executescript("""
                    CREATE TABLE dispatch_contexts(id, assignee_orca_session_id, creator_orca_session_id);
                    CREATE TABLE worker_dispatches(dispatch_id);
                    INSERT INTO dispatch_contexts VALUES ('job', 'worker', 'recent');
                    INSERT INTO worker_dispatches VALUES ('job');
                    INSERT INTO bot_conversation_acts_for VALUES ('worker');
                """)
            insert("worker", "gpt-6", 90)
            self.assertEqual(check("gpt-5")["model_evidence"]["qa"]["at"], 20)
            insert("uncorroborated", "gpt-6", 40)
            insert("peer", "gpt-6", 30, host="remote")
            self.assertEqual(check("gpt-6")["status"], "PASS")
            insert("peer", "gpt-6", 30, outcome="failure")
            self.assertEqual(check("gpt-6")["model_evidence"]["qa"]["at"], 20)
            insert("peer", None, 30, state="open", outcome=None)
            self.assertEqual(check("gpt-6")["model_evidence"]["qa"]["at"], 20)
            total = self.report(0, "--scan-dir", str(self.root.parent), "--rules", "R9")["checks"]["R9-global"]
            self.assertEqual(total["model_evidence"]["Dev"]["model"], "gpt-5")
            insert("peer", None, 30, outcome="failure")
            insert("recent", "gpt-6", 20)
            self.assertEqual(check("gpt-5", code=1)["findings"][0]["code"], "model_drift")
            insert("recent", None, 20)
            self.assertEqual(check("gpt-5")["status"], "SKIP")
            insert("recent", "gpt-5", 20, state="open", outcome=None)
            insert("peer", "gpt-6", 20, state="open", outcome=None)
            self.assertEqual(check("gpt-5", code=1)["findings"][0]["code"], "orca_evidence_conflict")
            insert("peer", "gpt-5", 35, state="open", outcome=None)
            bot["model"] = "gpt-6"
            self.assertEqual(check("gpt-5", code=1)["findings"][0]["code"], "orca_evidence_conflict")
            del bot["model"]
            bot["name"] = "dev"
            self.assertEqual(check("gpt-5", code=1)["findings"][0]["code"], "orca_evidence_conflict")
            bot["name"] = "Dev"
            with patch("agent_charter.adapters.orca_sessions.latest_chats", side_effect=sqlite3.DatabaseError):
                self.assertEqual(check("gpt-5")["status"], "WARN")
            bot["id"] = "other"
            self.assertEqual(check("gpt-5")["model_coverage"], "0/1")

    def test_provider_generation_model_is_structurally_bound(self):
        from agent_charter.adapters import orca_sessions
        root = self.root.parent
        sid = "fixture"
        native = "00000000-0000-4000-8000-000000000001"
        directory = root / "agy-sessions" / hashlib.sha256(sid.encode()).hexdigest()[:32] / "conversations"
        directory.mkdir(parents=True)
        with closing(sqlite3.connect(directory / (native + ".db"))) as db:
            db.execute("CREATE TABLE trajectory_meta(cascade_id)")
            db.execute("INSERT INTO trajectory_meta VALUES (?)", (native,))
            db.execute("CREATE TABLE gen_metadata(idx INTEGER PRIMARY KEY, data BLOB)")
            def sample(blob):
                db.execute("INSERT INTO gen_metadata(data) VALUES (?)", (blob,))
                db.commit()
                return orca_sessions.generation_model(root, sid, native)
            def response(model):
                field = b"\x9a\x01" + bytes([len(model)]) + model
                return b"\x0a" + bytes([len(field)]) + field
            self.assertEqual(sample(response(b"gemini-4-neon")), "gemini-4-neon")
            self.assertEqual(sample(b"\x1a\x80\x20" + bytes(4096) + response(b"gemini-5")), "gemini-5")
            self.assertEqual(sample(b"\x1a\x08gemini-7"), "gemini-5")
            self.assertEqual(sample(b"\x0a\x0a\x12\x08gemini-9"), "")
            self.assertEqual(sample(b"\x0a\x0a\x9a\x01\x0bgemini"), "")
            db.execute("UPDATE trajectory_meta SET cascade_id='other'")
            self.assertEqual(sample(response(b"gemini-4-neon")), "")

    def test_r9_unavailable(self):
        self.add("qa", "--engine", "codex", "--model", "gpt-5", "--orca-bot", "qa")
        with patch.object(orca, "lookup", return_value=dict(items=[], bots=[dict(name="qa", agent="codex")])):
            report = self.report(0, "--orca-sync", "--strict-orca")
            r9 = report["checks"]["R9"]
            self.assertEqual((r9["status"], r9["roster_status"], report["warnings"]), ("SKIP", "PASS", []))
            self.assertEqual((r9["model_coverage"], r9["model_checked"], r9["model_skipped"]), ("0/1", [], ["qa"]))
            text = self.call("check", "--rules", "R9")
            for field in ("SKIP R9", "roster_status=PASS", "model_coverage=0/1", "model_checked=", "model_skipped=qa"):
                self.assertIn(field, text)

    def test_r9_partial_and_global_deduplication(self):
        other = self.root/"second"
        other.mkdir()
        self.call("setup", "init", root=other)
        for ident, root in (("one", self.root), ("alias", other)):
            self.add(ident, "--orca-bot", "shared", "--engine", "codex", "--model", "gpt-5", root=root)
        self.add("two", "--orca-bot", "two", "--engine", "codex", "--model", "gpt-5")
        bots = [dict(name="shared", agent="codex", model="gpt-5"), dict(name="two", agent="codex")]
        with patch.object(orca, "lookup", return_value=dict(bots=bots)):
            report = self.report(0, "--rules", "R9", "--root", str(other))
        first, second = [r["checks"]["R9"] for r in report["repositories"]]
        self.assertEqual((first["status"], first["model_checked"], first["model_skipped"]), ("SKIP", ["one"], ["two"]))
        self.assertEqual((second["status"], second["model_coverage"]), ("PASS", "1/1"))
        total = report["checks"]["R9-global"]
        self.assertEqual((total["model_coverage"], total["model_checked"], total["model_skipped"]),
                         ("1/2", ["shared"], ["two"]))

    def test_r9_families(self):
        pairs = [("codex", m) for m in ("gpt-5", "o1-mini", "o3-mini", "o4-mini", "gpt-6.3-astra")]
        pairs += [("claude", "claude-sonnet-5"), ("antigravity", "gemini-4-pro"),
                  ("antigravity", "claude-opus-5-5"), ("antigravity", "antigravity/gpt-5")]
        bots = []
        for i, (engine, model) in enumerate(pairs):
            name = f"bot{i}"
            self.add(name, "--engine", engine, "--model", model, "--orca-bot", name)
            bots.append(dict(name=name, agent=engine, model=model))
        with patch.object(orca, "lookup", return_value=dict(bots=bots, items=[])):
            result = self.report(0, "--orca-sync", "--strict-orca")["checks"]["R9"]
            self.assertEqual([f["code"] for f in result["findings"]], ["model_engine_mismatch"])
            finding, = result["findings"]
            self.assertEqual(set(finding), {"code", "severity", "member_id", "target", "expected", "actual", "message"})
            self.assertEqual(finding["actual"], "antigravity/gpt-5")
            self.assertEqual(finding["severity"], "WARN")

    def test_no_model_inference(self):
        self.team()
        self.call("team", "set", "bot", "--orca-bot", "Bot", "--engine", "codex")
        self.open_run()
        self.call("task", "review", "42", "--by", "qa", "--verdict", "pass", code=2)
        fields, _ = read(next((self.base/"runs").iterdir()))
        self.assertFalse({"author_model", "reviewer_model"} & fields.keys())

    def test_review_roster(self):
        path = self.team()
        self.open_run()
        self.call("team", "set", "bot", "--model", "gpt-5")
        self.call("team", "set", "qa", "--model", "claude-opus-5-5")
        review = ("task", "review", "42", "--by", "qa", "--verdict", "pass")
        self.call(*review,code=2)
        self.call(*review,"--author-model","gpt-5","--reviewer-model","claude-opus-5-5")
        fields, body = read(path)
        self.assertEqual(fields["author_model"], "gpt-5")
        self.assertEqual(fields["reviewer_model"], "claude-opus-5-5")
        self.assertIn("reviewer_model=claude-opus-5-5", body)
        self.call(*review, "--author-model", "gemini-4-pro","--reviewer-model","claude-opus-5-5")
        self.assertIn("MEMBERS.md", str(self.report(0, "--all-history")["warnings"]))
        self.call(*review, "--author-model", "gemini-4-pro", "--model-exempt", "temporary",code=2)
        self.assertIn("MEMBERS.md", str(self.report(0, "--all-history")["warnings"]))

    def test_review_roster_snapshot(self):
        self.team()
        self.call("team", "set", "bot", "--model", "gpt-5")
        self.open_run()
        self.call("task", "review", "42", "--by", "qa", "--verdict", "pass", "--reviewer-model", "gemini-4","--author-model","gpt-5")
        self.call("team", "set", "bot", "--model", "gemini-4-pro")
        self.assertIn("MEMBERS.md", str(self.report(0, "--all-history")["warnings"]))

    def test_take_owner(self):
        path = self.team()
        self.open_run()
        cmd = ("task", "handoff", "42", "--to", "qa")
        self.call(*cmd)
        self.assertEqual(read(path)[0]["owner"], "bot")
        before = path.read_text()
        with patch("agent_charter.cli.write.journal", side_effect=OSError("disk error")):
            self.call(*cmd, "--take-owner", code=2)
        self.assertEqual(path.read_text(), before)
        self.call(*cmd, "--take-owner")
        fields, body = read(path)
        self.assertEqual(fields["owner"], "qa")
        self.assertNotIn("assignee", fields)
        self.assertIn("owner bot → qa", body)
        self.assertIn("owner bot → qa", (self.base/"BOARD.md").read_text())
        self.report()

    def test_members(self):
        card = self.base / "members" / "Human Card.md"
        card.parent.mkdir()
        card.write_text("# Original profile")
        self.add("bot", "--profile", "members/Human Card.md")
        self.add("bot", code=2)
        self.add("../bot", code=2)
        self.add("other")
        self.assertIn("—", self.call("team", "list", "--root", str(self.root)))
        self.assertIn("Human%20Card.md", (self.base/"BOARD.md").read_text())
        self.start()
        self.call("task", "log", "42", "--bot", "bot", "reviewed")
        self.call("team", "retire", "bot")
        self.call("team", "retire", "missing", code=2)
        board = (self.base/"BOARD.md").read_text()
        for part in ("other", "inactive", "reviewed", "2026-12-12"):
            self.assertIn(part, board)
        self.assertEqual(card.read_text(), "# Original profile")
        self.report()
        card.write_text("sk-" + "a"*24)
        self.assertEqual(self.report(1)["checks"]["R2"]["status"], "FAIL")
        card.unlink()
        self.assertEqual(len(self.report(1)["checks"]["R1"]["details"]), 2)

    def test_member_gates(self):
        self.add("bot")
        self.start()
        for args in [
            ("task", "start", "5", "--owner", "x", "--title", "t"),
            ("task", "log", "--bot", "x", "msg"),
            ("decide", "add", "--owner", "x", "--slug", "d", "--title", "t", "--why", "w", "--conclusion", "c"),
            ("task", "close", "42", "--bot", "x", *self.internal_read, "--summary", "s", "--evidence", "e"),
        ]:
            self.call(*args, code=2)
        self.call("task", "log", "42", "--bot", "bot", "note")
        self.call("decide", "add", "--owner", "bot", "--slug", "d", "--title", "t", "--why", "w", "--conclusion", "c")
        path = self.base/"MEMBERS.md"
        original = path.read_text()
        for malformed in (original + original.splitlines()[-1], original.replace("active", "typo"), "bad"):
            path.write_text(malformed)
            self.assertIn("member", self.call("check", code=2).lower())
        path.write_text(original.replace("| bot |", "| renamed |"))
        self.assertEqual(len(self.report(1)["checks"]["R1"]["details"]), 3)

    def test_linked_profile(self):
        main = self.root / "primary"
        main.mkdir()
        def git(*args):
            subprocess.run(["git", "-C", str(main), *args], capture_output=True, check=True)
        git("init")
        git("-c", "user.name=Test", "-c", "user.email=t@example.org", "commit", "--allow-empty", "-m", "init")
        self.root = self.root/"nested"/"work"
        git("worktree", "add", "-b", "linked", str(self.root))
        self.base = self.root/".charter"
        self.call("setup", "init")
        (main/".charter"/"members").mkdir(parents=True)
        (main/".charter"/"members"/"internal.md").touch()
        external = main.parent/"external.md"
        external.touch()
        self.add("bot", "--profile", "../../external.md")
        self.add("second", "--profile", "members/internal.md", code=2)
        self.report()
        external.unlink()
        self.assertIn("missing profile", self.report(1)["checks"]["R1"]["details"][0])

    def test_schedule_lifecycle(self):
        board = self.base/"BOARD.md"
        heading = "## Schedules & Heartbeats"
        self.assertNotIn(heading, board.read_text())
        self.assertEqual(self.schedules(), [])
        self.assertEqual(json.loads(self.call("task", "schedule", "list", "--json")), [])
        self.team()
        self.schedule("daily_1", "--every", "12h", "--max-age", "7d", "--desc", "a|b\nc",
                      "--check", r"checks\health.py")
        self.assertIn(heading, board.read_text())
        self.assertIn("daily_1", self.call("task", "schedule", "list"))
        entries = json.loads(self.call("task", "schedule", "list", "--json"))
        self.assertEqual(entries, self.schedules())
        self.assertEqual(entries[0]["desc"], "a|b c")
        self.assertEqual(entries[0]["check"], "checks/health.py")
        self.assertTrue(entries[0]["enabled"])
        self.assertEqual(entries[0]["health"], "never")
        self.call("task", "schedule", "disable", "daily_1")
        self.assertIn("disabled", board.read_text())
        self.assertFalse(self.schedules()[0]["enabled"])
        self.assertEqual(self.report(0, "--all-history")["warnings"], [])
        self.call("task", "schedule", "enable", "daily_1")
        self.assertNotIn("disabled", board.read_text())
        ledger = self.base/"SCHEDULES.md"
        ledger.write_text("".join(ledger.read_text().splitlines(True)[:2]))
        self.call("next", "--board")
        self.assertNotIn(heading, board.read_text())
        self.assertEqual(self.schedules(), [])
        self.report()

    def test_schedule_invalid(self):
        self.schedule(code=2)
        self.team()
        for ident in ("../escape", "a/b", "UPPER", "_id", ""):
            self.schedule(ident, code=2)
        for flag in ("--every", "--max-age"):
            for value in ("0m", "-1h", "1s", "2", "1.5h", "no"):
                self.schedule("bad", flag + "=" + value, code=2)
        for path in ("/file", r"C:\file", "D:script", r"\\share\file", "../test", "a/../b",
                     r"a\..\test", ".", "", "a\nb"):
            self.schedule("bad", "--check", path, code=2)
        self.schedule("bad", "--owner", "missing", code=2)
        self.assertFalse((self.base/"SCHEDULES.md").exists())
        self.schedule()
        before = self.snapshot()
        self.schedule(code=2)
        for action in ("enable", "disable"):
            self.call("task", "schedule", action, "missing", code=2)
        self.call("task", "schedule", "heartbeat", "missing", "--bot", "bot", "--status", "ok", code=2)
        self.heartbeat("ok", "--bot", "missing", code=2)
        self.heartbeat("invalid", code=2)
        self.assertEqual(before, self.snapshot())

    def test_heartbeat_overwrites_only_one_row(self):
        self.team()
        self.schedule("first")
        self.schedule()
        ledger = self.base/"SCHEDULES.md"
        other = ledger.read_text().splitlines()[:3]
        self.heartbeat("alert", "--note", "test | <a>\r\nline")
        self.assertIn("test &#124; &lt;a&gt; line", (self.base/"BOARD.md").read_text())
        entry = self.schedules()[1]
        self.assertEqual(entry["last_note"], "test | <a> line")
        self.assertEqual(entry["last_by"], "qa")
        self.assertRegex(entry["last_seen"], r"T\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertFalse((self.base/"runs").exists())
        self.assertFalse((self.base/"journal").exists())
        self.start()
        self.call("task", "log", "42", "--bot", "bot", "update")
        def history():
            return {p: v for p, v in self.snapshot().items() if p.parent != self.base}
        before = history()
        for status in ("error", "alert", "ok"):
            self.heartbeat(status)
            lines = ledger.read_text().splitlines()
            self.assertEqual(len(lines), 4)
            self.assertEqual(lines[:3], other)
            self.assertEqual(self.schedules()[1]["last_note"], "")
            self.assertEqual(self.schedules()[1]["health"], status)
        self.assertEqual(before, history())

    def test_heartbeat_linked_worktree(self):
        self.team()
        (self.root/".gitignore").write_text(".charter/*\n!.charter/checks/\n")
        (self.base/"checks").mkdir()
        (self.base/"checks"/"health.py").touch()
        self.init_repo()
        linked = self.root/"linked"
        self.git("worktree", "add", "-q", "-b", "feature", str(linked))
        with patch("pathlib.Path.cwd", return_value=linked/".charter"):
            self.scan("task", "schedule", "add", "patrol", "--owner", "bot", "--every", "1h", "--max-age", "1d")
            self.scan("task", "schedule", "heartbeat", "patrol", "--bot", "qa", "--status", "ok")
        self.assertEqual(self.schedules()[0]["last_by"], "qa")
        self.assertEqual(list((linked/".charter").iterdir()), [linked/".charter"/"checks"])

    def test_schedule_script(self):
        self.team()
        self.schedule("patrol", "--check", "checks/test.py")
        report = self.report(1)
        self.assertIn("checks/test.py", report["errors"][0])
        self.assertIn("never", report["warnings"][0])
        self.heartbeat()
        path = self.base/"checks"/"test.py"
        path.mkdir(parents=True)
        self.report(1)
        path.rmdir()
        path.write_text("raise RuntimeError()")
        self.assertEqual(self.report()["checks"]["R8"]["status"], "PASS")
        fallback = self.root/"checks"/"test.py"
        fallback.parent.mkdir()
        path.rename(fallback)
        self.report()
        path.symlink_to(self.root.parent/"outside.py")
        self.assertIn("unsafe", self.report(1)["errors"][0])
        path.unlink()
        fallback.unlink()
        self.call("task", "schedule", "disable", "patrol")
        fallback.symlink_to(self.root.parent/"outside.py")
        self.assertIn("unsafe", self.report(1)["errors"][0])

    def test_schedule_sensitive_note(self):
        self.team()
        self.schedule()
        token = "password=" + "X" * 24
        self.heartbeat("error", "--note", token)
        report = self.report(1)
        self.assertEqual(report["checks"]["R2"]["status"], "FAIL")
        self.assertNotIn(token, str(report))

    def test_schedule_health(self):
        self.team()
        self.schedule()
        self.assertIn("never", self.report(0, "--all-history")["warnings"][0])
        for status in ("alert", "error"):
            self.heartbeat(status, "--note", "inspect queue")
            warning = self.report(0, "--all-history")["warnings"][0]
            for part in ("patrol", status, "inspect queue", self.schedules()[0]["last_seen"]):
                self.assertIn(part, warning)
            self.call("task", "schedule", "disable", "patrol")
            self.assertEqual(self.report(0, "--all-history")["warnings"], [])
            self.call("task", "schedule", "enable", "patrol")
        self.heartbeat()
        seen = datetime.fromisoformat(self.schedules()[0]["last_seen"])
        board = self.base/"BOARD.md"
        before = self.snapshot()
        with patch.object(schedules, "datetime", wraps=datetime) as clock:
            clock.now.return_value = seen + timedelta(hours=2)
            self.assertEqual(self.report(0, "--all-history")["warnings"], [])
            clock.now.return_value += timedelta(seconds=1)
            self.assertIn("7201s > max_age 2h", self.report(0, "--all-history")["warnings"][0])
            self.assertTrue(self.schedules()[0]["stale"])
            self.assertEqual(self.snapshot(), before)
            self.call("next", "--board")
            self.assertIn("stale", board.read_text())
            self.report()
            board.write_text(board.read_text().replace("patrol", "wrong"))
            self.assertEqual(self.report(1)["checks"]["R5"]["status"], "FAIL")
            self.call("task", "schedule", "disable", "patrol")
            self.assertEqual(self.report(0, "--all-history")["warnings"], [])

    def test_schedule_schema_and_members(self):
        self.team()
        self.schedule("patrol", "--check", "script.py")
        self.heartbeat()
        self.call("task", "schedule", "disable", "patrol")
        ledger = self.base/"SCHEDULES.md"
        valid = ledger.read_text()
        ledger.write_text(valid.replace(" bot ", " absent ").replace(" qa ", " other "))
        errors = self.report(1)["checks"]["R8"]["details"]
        self.assertIn("owner", errors[0])
        self.assertIn("last_by", errors[1])
        seen = self.schedules()[0]["last_seen"]
        for text in ("", "bad", valid + valid.splitlines()[-1], valid.replace("15m", "0m"),
                     valid.replace("false", "no"), valid.replace("script.py", "../script.py"),
                     valid.replace(seen, seen[:-6]), valid.replace(" ok ", " broken ")):
            ledger.write_text(text)
            self.assertIn("SCHEDULES.md", self.call("check", "--json", code=2))

    def test_schedule_multi_repo(self):
        parent = self.root
        for name in ("a", "b"):
            self.root = parent/name
            self.root.mkdir()
            self.call("setup", "init")
            self.team()
            self.schedule("patrol", "--check", "script.py")
        (self.root/"script.py").touch()
        self.heartbeat("alert")
        for args in (("--scan-dir", str(parent)), ("--root", str(parent/"a"), "--root", str(parent/"b"))):
            out, _ = self.scan("check", *args, "--json", code=1)
            results = json.loads(out)["repositories"]
            self.assertEqual([r["exit_code"] for r in results], [1, 0])
            self.assertIn("script.py", results[0]["errors"][0])
            self.assertIn("alert", results[1]["warnings"][0])
        (self.root/".charter"/"SCHEDULES.md").write_text("broken")
        out, _ = self.scan("check", "--scan-dir", str(parent), "--json", code=2)
        self.assertEqual([r["exit_code"] for r in json.loads(out)["repositories"]], [1, 2])
