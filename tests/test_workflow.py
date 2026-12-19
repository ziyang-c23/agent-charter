import json
from datetime import datetime, timedelta
from _harness import LedgerTestCase
from agent_charter.store.ledger import read, save


class Workflow(LedgerTestCase):
    def test_w1(self):
        path = self.team()
        self.start()
        fields, body = read(path)
        fields.update(source="orca:42", status="blocked", orca_status="needs_you")
        save(path, fields, body)
        self.assertFalse(self.report(0, "--rules", "W1")["workflow_alerts"])
        self.assertEqual(json.loads(self.call("check", "--watch", "--json", code=1))["reason"], "noop")

    def test_w2(self):
        self.add("bot", "--model", "gpt-5")
        self.add("qa", "--model", "gemini-4")
        self.start()
        self.call(*self.approve, code=2)
        self.call(*self.approve, *self.models)

    def test_w3(self):
        self.team()
        self.call("team", "set", "qa", "--role", "sentinel")
        self.start()
        sha = self.init_repo()
        self.call(*self.approve, *self.models, "--commit", sha, code=2)
        self.call(*self.approve, *self.models, "--commit", sha, "--role-override-reason", "docs", code=2)

    def test_w4(self):
        self.team()
        self.start()
        self.call(*self.approve, *self.models, "--artifact-sha256", self.digest)
        self.finish(code=2)
        self.finish("--artifact-sha256", self.digest)

    def test_w5(self):
        self.team()
        self.start()
        self.call("team", "mark-former", "qa")
        self.call(*self.approve, *self.models, code=2)
        self.call("task", "handoff", "42", "--to", "qa", code=2)
        self.report(0, "--rules", "R1")

    def test_w6(self):
        self.call("setup", "render", "--check")
        (self.root / "AGENTS.md").write_text("drift")
        self.assertTrue(self.report(1, "--rules", "W6")["workflow_alerts"])
        self.call("setup", "render")
        self.report(0, "--rules", "W6")

    def test_w1_orca_recent_and_coordinator(self):
        import sqlite3
        from unittest.mock import patch
        from agent_charter.adapters import orca

        db = self.root.parent / "Library/Application Support/Orca/bot-items.sqlite"
        db.parent.mkdir(parents=True)
        with sqlite3.connect(db) as conn:
            conn.executescript("""
            CREATE TABLE items (uid,number,owner_bot_id,status);
            CREATE TABLE item_events (item_uid,kind,data,created_at);
            INSERT INTO items VALUES (1,42,'a','needs_you'),(2,43,'b','done'),(3,44,'b','done'),(4,45,'b','needs_you');
            """)
            now = datetime.now()
            for uid, hours in ((2, 23), (3, 25)):
                at = int((now - timedelta(hours=hours)).timestamp() * 1000)
                conn.execute(
                    "INSERT INTO item_events VALUES (?,?,?,?)", (uid, "status", '{"to":"needs_you"}', at)
                )
        conn.close()
        with patch.object(
            orca, "bot_listing", return_value=([dict(id="a", name="Lead"), dict(id="b", name="Dev")], [])
        ):
            cutoff = (now - timedelta(hours=23)).astimezone().replace(microsecond=0)
            alerts, notes = orca.transitions(self.root, "lead", cutoff.isoformat())
            self.assertIn("item43 Dev entered needs_you", alerts)
            self.assertFalse(notes)
            self.assertEqual(
                orca.transitions(self.root, "lead"), (["item45 Dev needs_you"], ["item43 Dev entered needs_you"])
            )

            (self.base / "config.toml").write_text('coordinator="lead"\n[runtime]\nprovider="orca"')
            self.report(1, "--rules", "W1")
            self.assertEqual(json.loads(self.call("check", "--watch", "--json"))["reason"], "needs_you")
            with sqlite3.connect(db) as conn:
                conn.execute("UPDATE items SET status='active' WHERE number=45")
            conn.close()
            result = self.report(0, "--rules", "W1")
            self.assertEqual(result["hygiene_info"], ["W1 item43 Dev entered needs_you"])
            self.assertEqual(json.loads(self.call("check", "--watch", "--json", code=1))["reason"], "noop")

            db.unlink()
            with patch.object(orca, "all_bots", return_value=([], [])):
                self.assertIn("history unavailable", self.report(0, "--rules", "W1")["hygiene_info"][0])
                self.assertEqual(json.loads(self.call("check", "--watch", "--json", code=1))["reason"], "noop")

    def test_w2_research_and_w3_audit(self):
        path = self.team()
        self.start()
        fields, body = read(path)
        now = datetime.now()
        fields.update(
            title="Research and code", kind="research", retested_by="qa", reviewed_sha="a"*40,
            status="closed",
            closed_at=now.date().isoformat(),
            author_model="gpt-5",
            reviewer_model="gemini-4",
            finished_at=now.isoformat(),
        )
        self.call("team", "set", "qa", "--role", "sentinel")
        body += f"\n- {now:%Y-%m-%d %H:%M} [project-sentinel] retest\n"
        save(path, fields, body)
        self.assertEqual(len(self.report(1, "--rules", "W2,W3")["workflow_alerts"]), 2)
        save(path, fields, body + "claude-opus-5-5")
        self.report(1, "--rules", "W2")
        save(path, dict(fields, research_models="claude-opus-5-5"), body)
        self.report(0, "--rules", "W2")

    def test_info_probe_is_nonblocking(self):
        from agent_charter.store.config import user_file
        import sys

        user_file().parent.mkdir(parents=True)
        argv = [sys.executable, "-c", 'print(\'{"workflow_alerts":[],"hygiene_info":["old backup"]}\')']
        user_file().write_text('[[check.extra_probes]]\nname="fixture"\ncommand=' + json.dumps(argv))
        self.assertIn("old backup", self.report()["hygiene_info"])

    def test_global_checks_once(self):
        from unittest.mock import patch
        from agent_charter.adapters import orca
        from agent_charter.engine.audit.checks import workflow

        other = self.root.parent / "other"
        other.mkdir()
        self.call("setup", "init", root=other)
        for root in (self.root, other):
            (root / ".charter/config.toml").write_text('[runtime]\nprovider="orca"')
        with patch.object(orca, "transitions", return_value=(["event"], [])) as events, \
             patch.object(workflow, "probes", return_value=([], ["probe"])) as probes:
            result = self.report(1, "--scan-dir", str(self.root.parent))
            self.assertEqual(len(result["repositories"]), 2)
            self.assertEqual(result["workflow_alerts"].count("W1 event"), 1)
            self.assertEqual(result["hygiene_info"].count("probe"), 1)
            events.assert_called_once()
            probes.assert_called_once()
