import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from agent_charter.adapters import orca
from agent_charter.engine import task as runs
from agent_charter.core import rules
from agent_charter.store.ledger import root_at, read, save

from _harness import LedgerTestCase


class TestRuns(LedgerTestCase):
    def test_subrepo_fingerprints(self):
        path = self.team()
        self.open_run()
        foo, bar = self.subproject("foo"), self.subproject("bar")
        args = ("--subrepo-commit", "foo="+foo, "--subrepo-commit", "bar="+bar)
        review = (*self.approve, "--author-model", "gpt-6.3-astra", "--reviewer-model", "gemini-4-neon")
        self.call(*review, *args, "--model-exempt", "waived", code=2)
        self.call(*review, *args)
        self.assertIn("reviewed_subrepo_commits", read(path)[0])
        self.call("git", "verify-merge", "42", "--subrepo", "foo", "--commit", foo)
        self.call("git", "verify-merge", "42", "--subrepo", "foo", "--commit", "b"*40, code=2)
        for bad in ((), args[:2], args*2, (*args, "--subrepo-commit", "x="+"a"*40),
                    (*args[:3], "bar="+"c"*40)):
            self.finish(*bad, code=2)
        for bad in (args*2, ("--subrepo-commit", "foo=abcd123")):
            self.call(*review, *bad, code=2)
        self.call(*review)
        self.assertNotIn("reviewed_subrepo_commits", read(path)[0])
        self.call(*review, *args)
        self.finish(*args[2:], *args[:2])
        fields = read(path)[0]
        self.assertEqual(fields["subrepo_commits"], fields["reviewed_subrepo_commits"])

    def test_reject_generic_review(self):
        self.team()
        self.open_run()
        for name in ("codex-openai", "antigravity", "unknown", "gpt", "claude-opus", "google", "o3"):
            self.call(*self.approve, "--author-model", name, "--reviewer-model", "gemini-4", code=2)

    def test_history_cutoff(self):
        path = self.team()
        self.open_run()
        self.call(*self.approve, "--author-model", "gpt-5", "--reviewer-model", "gemini-4")
        self.finish()
        fields, body = read(path)
        fields["reviewer_model"] = "gpt-5"
        save(path, fields, body)
        rule = self.report()["checks"]["R7"]
        self.assertEqual(rule["status"], "WARN")
        self.assertEqual(self.report(0, "--all-history")["checks"]["R7"]["status"], "WARN")
        self.assertIn("same model", self.call("check", "--all-history"))
        fields["closed_at"] = "2026-12-16"
        save(path, fields, body)
        self.call("next", "--board")
        self.assertIn("same model", self.call("check"))

    def test_select_rules_no_sibling_reads(self):
        with patch("agent_charter.adapters.orca.bot_listing", return_value=([], [])), \
             patch("agent_charter.adapters.orca.workspace_claims", side_effect=AssertionError), \
             patch("agent_charter.store.ledger.records", side_effect=AssertionError):
            self.assertEqual(list(self.report(0, "--rules", "R9", "--orca-sync")["checks"]), ["R9"])
        self.assertEqual(set(self.report(0, "--rules", "R1,R2")["checks"]), {"R1", "R2"})
        self.call("check", "--rules", "R9,R99", code=2)

    def test_init(self):
        self.assertEqual(list(self.base.iterdir()), [self.base/"BOARD.md"])
        self.call("setup", "init", code=3)
        self.call("setup", "init", "--force", "--root", str(self.root))

    def test_root(self):
        with patch("pathlib.Path.cwd",return_value=self.base):
            self.assertEqual(root_at(None),self.root)

    def test_run(self):
        self.start()
        path = next((self.base/"runs").iterdir())
        self.assertEqual(read(path)[0]["title"], ' text: "true"\n\u96ea ')
        self.call("task", "start","42","--owner","bot","--title","again",code=2)
        self.call("task", "log","42","--bot","bot","first")
        self.call("task", "log","--item","42","--bot","bot","second")
        self.call("task", "log","--bot","bot","daily")
        self.call("task", "close","42",*self.internal_read, "--summary","done","--evidence","test")
        self.call("task", "close","42",*self.internal_read, "--summary","again","--evidence","test",code=2)
        self.assertEqual(read(path)[0]["status"], "closed")
        self.report()

    def test_invalid(self):
        self.call("task", "log","43","--bot","bot","missing",code=2)
        self.call("task", "log","--bot","../bot","invalid",code=2)
        self.call("task", "log","--bot","bot"," ",code=2)
        self.assertFalse((self.base/"journal").exists())
        self.call("next", "--board","--date","2026-02-29",code=2)
        self.call("task", "start","../id","--owner","bot","--title","a",code=2)

    def test_sync_active_handoff_survives_waiting(self):
        path = self.team()
        self.sync_item("--owner", "bot", status="waiting")
        self.call("task", "handoff", "42", "--to", "qa", "--author", "qa", "--status", "active")
        event = dict(id="e3", kind="commented", data=dict(text="progress"), at=1797075956542)
        self.sync_item(status="Waiting", cursor="e3", events=[event])
        fields, body = read(path)
        self.assertEqual((fields["status"], fields["source_cursor"]), ("active", "e3"))
        self.assertIn("progress", body)
        self.sync_item(status="waiting", cursor="e3")
        self.assertEqual(read(path)[0]["status"], "active")
        self.sync_item(status="needs_you", cursor="e4")
        self.assertEqual(read(path)[0]["status"], "blocked")

    def test_sync_incremental(self):
        self.add("bot")
        self.add("other")
        note = dict(id="e2", kind="status", data=dict(note="waiting"), at=1797075956542)
        cmd = self.sync_item("--owner", "bot", "--bot", "other", events=[note])
        self.assertEqual(cmd, ["local-orca", "bot", "item", "show", "42", "--json"])
        path = self.base/"runs"/"2026-12-12-item42.md"
        fields, body = read(path)
        self.assertEqual((fields["status"], fields["source"], fields["source_cursor"]), ("blocked", "orca:42", "e2"))
        for part in ("QA", "Notes", "docs", "[orca:orca] e2", "waiting"):
            self.assertIn(part, body)
        self.call("task", "log", "42", "--bot", "bot", "manual")
        event = dict(id="e3", actor={"name":"other"}, kind="commented", data=dict(text="new\n## Result"), at=1797075956542)
        self.assertEqual(self.sync_item(cursor="e3", events=[event])[-2:], ["--after", "e2"])
        body = read(path)[1]
        self.assertIn("manual", body)
        self.assertIn("[orca:other] e3", body)
        self.assertEqual(body.count("\n## Result"), 1)
        before = self.snapshot()
        self.sync_item(cursor="e3")
        self.assertEqual(before, self.snapshot())
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        original = subprocess.run
        def listed(args, **kwargs):
            if args[1:4] == ["bot", "list", "--json"]:
                return self.bot_list("bot", "other")
            if args[1:4] == ["bot", "item", "list"]:
                return self.orca_page([dict(number=42, title=self.root.name)])
            return original(args, **kwargs)
        with patch("subprocess.run", side_effect=listed):
            checks = self.report(0, "--orca-sync", "--strict-orca")["checks"]
            for rule in ("R1", "R2", "R3", "R4", "R5", "R6"):
                self.assertEqual(checks[rule]["status"], "PASS")
            self.assertIn(checks["R7"]["status"], ("PASS", "WARN"))

    def test_sync_state_even_without_new_events(self):
        path = self.team()
        self.sync_item("--owner", "bot", "--author", "qa", status="Needs you")
        for state, expected in (("needs-you", "blocked"), ("In progress", "active"),
                                ("WAITING", "blocked"), ("unknown", "blocked"), ("in_progress", "active")):
            self.sync_item(status=state)
            fields = read(path)[0]
            self.assertEqual((fields["status"], fields["author"]), (expected, "qa"))
        self.finish("--exempt", "read only")
        before = self.snapshot()
        self.assertIsNone(self.sync_item("--touch", status="waiting", cursor="e3"))
        self.assertEqual(self.snapshot(), before)

    def test_watchdog_preserves_cursor_and_wakes_on_uncertain_wait(self):
        path = self.team()
        self.sync_item("--owner", "bot", "--author", "qa", status="in_progress")
        def poll(state, **extra):
            fields = read(path)[0]
            with patch.object(orca, "lookup", return_value=dict(item=dict(number=42, status=state, **extra))):
                out = self.call("task", "sync", "orca", "42", "--watchdog", fields["updated_at"])
            return json.loads(out)["action"]

        before = self.snapshot()
        for extra in ({}, {"stuck": True}, {"wait": {"text": "等待处理，worker 卡死"}}):
            self.assertEqual(poll("waiting", **extra), "stale")
        self.assertEqual(poll("in_progress"), "stale")
        self.call("task", "sync", "orca", "42", "--watchdog", "old", code=2)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(poll("Waiting", wait={"text": "等待审批"}), "waiting")
        self.assertEqual(read(path)[0]["status"], "blocked")
        self.assertEqual(poll("needs_you"), "still_needs_you")
        self.assertEqual(poll("In progress"), "resumed")
        fields = read(path)[0]
        self.assertEqual((fields["status"], fields["source_cursor"], fields["author"]), ("active", "e2", "qa"))

    def test_watchdog_recent_activity_never_touches_ledger_or_board(self):
        path = self.team()
        self.sync_item("--owner", "bot", status="in_progress")
        fields, body = read(path)
        now = datetime.now().astimezone()
        fields["updated_at"] = (now - timedelta(hours=1)).isoformat(timespec="seconds")
        save(path, fields, body)
        before = self.snapshot()

        def event(seconds, previous="needs-you", target="in_progress"):
            return dict(kind="status", at=int((now.timestamp() - seconds) * 1000),
                        data={"from": previous, "to": target})

        def poll(events):
            item = dict(number=42, status="in_progress", updatedAt=int(now.timestamp() * 1000))
            with patch.object(orca, "lookup", return_value=dict(item=item, events=events)):
                out = self.call("task", "sync", "orca", "42", "--watchdog", fields["updated_at"])
            self.assertEqual(self.snapshot(), before)
            return json.loads(out)["action"]

        for origin in ("needs-you", "needs_you", "waiting", "planned"):
            with self.subTest(origin=origin):
                self.assertEqual(poll([event(2, origin)]), "recent_activity")
        for events in ([], [event(1800)], [event(-60)], [event(2, "in_progress")],
                       [event(2, target="waiting")], [dict(event(2), kind="commented")],
                       [dict(event(2), at="bad")], [dict(event(2), data={})]):
            with self.subTest(events=events):
                self.assertEqual(poll(events), "stale")
        with patch.object(rules, "STALE_MINUTES", 1):
            self.assertEqual(poll([event(61)]), "stale")

    def test_sync_close(self):
        self.add("bot")
        event = dict(id="e2", kind="commented", data=dict(text="verified"), at=1797075956542)
        self.sync_item("--owner", "bot", status="done", events=[event])
        path = next((self.base/"runs").iterdir())
        self.assertEqual(read(path)[0]["status"], "active")
        self.assertIn("Remote orca:42 is done; close with charter task close item42 --notify-receipt", read(path)[1])

        before = self.snapshot()
        self.sync_item(status="done")
        self.assertEqual(before, self.snapshot())
        self.sync_item(status="done", cursor="e3", events=[dict(event, id="e3")])
        self.assertEqual(before, self.snapshot())
        self.call("task", "close", "42", "--exempt", "read only", "--notify-receipt", "slack:1734251234.000100",
                  "--summary", "verified", "--evidence", "orca:42 (e3)")
        self.sync_item(status="done", cursor="e4")
        self.assertIn("- Summary: verified\n- Evidence: orca:42 (e3)", read(path)[1])
        self.assertEqual(read(path)[1].count("- Summary:"), 1)
        self.assertEqual(next((self.base/"journal").rglob("*.md")).read_text().count("Closed:"), 1)
        self.report()

    def test_remote_terminal_is_read_only(self):
        path = self.team()
        self.sync_item("--owner", "bot", status="in_progress")
        fields, body = read(path)
        stamp = (datetime.now().astimezone() - timedelta(hours=1)).isoformat(timespec="seconds")
        save(path, dict(fields, updated_at=stamp), body)
        before = self.snapshot()
        for state in ("done", "cancelled", "unknown"):
            remote = dict(number=42, status=state)
            with patch.object(orca, "lookup", return_value=dict(item=remote)), patch.object(
                    orca, "fetch", return_value=dict(remote_status=state)):
                for options in (("--watchdog", stamp), ("--touch",)):
                    out = self.call("task", "sync", "orca", "42", *options, code=2 if state == "unknown" else 0)
                    if state != "unknown":
                        self.assertEqual(json.loads(out), dict(action="remote_closed_ledger_open",
                            item="item42", root=str(self.base.parent), status="active", remote_status=state))
                    self.assertEqual(before, self.snapshot())

        with patch.object(orca, "lookup", return_value=dict(item=dict(number=42, status="active"))):
            self.call("task", "sync", "orca", "42", "--watchdog", stamp, code=2)
        watch = json.loads(self.call("check", "--watch", "--json"))
        self.assertEqual(watch["reason"], "stale_wakeup")
        self.assertEqual(watch["stale"][0]["item"], "item42")
        self.assertEqual(before, self.snapshot())

    def test_cancel_manual_run(self):
        self.add("bot")
        self.start()
        self.call("task", "log", "42", "--bot", "bot", "manual")
        before = self.snapshot()
        self.sync_item(status="cancelled")
        self.assertEqual(before, self.snapshot())

    def test_sync_by_source(self):
        self.add("bot")
        self.sync_item("--owner", "bot")
        path = next((self.base/"runs").iterdir())
        path.write_text(path.read_text().replace("id: item42", "id: item99"))
        path.rename(path.with_name("2026-12-12-item99.md"))
        self.assertEqual(self.sync_item(cursor="e3")[-2:], ["--after", "e2"])
        self.assertEqual(len(list((self.base/"runs").iterdir())), 1)
        with patch.object(orca, "open_items", return_value=[dict(number=42, title=self.root.name)]):
            self.assertEqual(orca.reconcile(self.base, False), ("PASS", []))
        self.report()

    def test_sync_failures(self):
        self.call("task", "sync", "orca", "42", "--owner", "bot", code=2)
        self.add("bot")
        before = self.snapshot()
        with patch("subprocess.run") as run:
            for args in [("other", "42"), ("orca", "../42", "--owner", "bot"), ("orca", "42"),
                         ("orca", "42", "--owner", "bad"), ("orca", "42", "--owner", "bot", "--bot", "bad")]:
                self.call("task", "sync", *args, code=2)
            run.assert_not_called()
            run.return_value = subprocess.CompletedProcess([], 0, '{"result":null}')
            self.call("task", "sync", "orca", "42", "--owner", "bot", code=2)
            for error in (FileNotFoundError(), subprocess.CalledProcessError(1, "orca"), subprocess.TimeoutExpired("orca", 5)):
                run.side_effect = error
                self.assertIn("orca", self.call("task", "sync", "orca", "42", "--owner", "bot", code=2))
        with patch("agent_charter.cli.write.render", side_effect=OSError("disk error")):
            self.sync_item("--owner", "bot", code=2)
        self.assertEqual(before, self.snapshot())
        self.report()

    def test_source_schema(self):
        self.start()
        path = next((self.base/"runs").iterdir())
        original = path.read_text().replace("source: manual\n", "")
        for field in ('source: "invalid"', 'source: ":42"', 'source_cursor: " "', 'source_cursor: true'):
            path.write_text(original.replace("---\n", "---\n"+field+"\n", 1))
            self.assertEqual(self.report(1)["checks"]["R1"]["status"], "FAIL")

    def test_updated_at_on_run_writes(self):
        path = self.team()
        commands = [
            ("task", "start", "42", "--title", "work", "--owner", "bot", "--reviewer", "qa"),
            ("task", "log", "42", "--bot", "bot", "progress"),
            ("task", "log", "--item", "42", "--bot", "bot", "more"),
            ("task", "handoff", "42", "--to", "qa"),
            ("task", "review", "42", "--by", "qa", "--verdict", "pass", *self.models),
            ("task", "close", "42", "--notify-exempt", "internal task", "--summary", "done", "--evidence", "tests"),
        ]
        for second, command in enumerate(commands):
            now = datetime(2026, 12, 13, 12, 0, second, 123456)
            with patch.object(runs, "datetime", wraps=datetime) as clock:
                clock.now.return_value = now
                self.call(*command)
            self.assertEqual(read(path)[0]["updated_at"], now.astimezone().isoformat(timespec="seconds"))

    def test_updated_at_sync(self):
        path = self.team()
        with patch.object(runs, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 12, 13)
            self.sync_item("--owner", "bot")
            self.assertEqual(read(path)[0]["updated_at"], clock.now.return_value.astimezone().isoformat())
            before = self.snapshot()
            clock.now.return_value += timedelta(hours=1)
            self.sync_item()
            self.assertEqual(self.snapshot(), before)
            self.sync_item(cursor="e3")
            self.assertEqual(read(path)[0]["updated_at"], clock.now.return_value.astimezone().isoformat())

    def test_sync_touch(self):
        path = self.team()
        note = dict(id="e2", kind="commented", data=dict(text="progress"), at=1797075956542)
        with patch.object(runs, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 12, 13)
            self.sync_item("--owner", "bot", "--reviewer", "qa", events=[note])
            fields, body = read(path)
            before = self.snapshot()
            clock.now.return_value += timedelta(hours=1)
            self.sync_item("--touch", events=[note])
            fields["updated_at"] = clock.now.return_value.astimezone().isoformat()
            self.assertEqual(tuple(read(path)), (fields, body))
            after = self.snapshot()
            self.assertEqual([p for p in after if after[p] != before[p]], [path])

    def test_legacy_activity(self):
        path = self.team()
        self.start()
        stamp = datetime(2020, 1, 2, 3, 4)
        fields = dict(synced_at="2020-01-02 03:04", date="2000-01-01")
        self.assertEqual(rules.last_activity(fields, path.stat().st_mtime), stamp.astimezone())
        fields.update(updated_at="bad", synced_at="2021-01-01T02:00:00+02:00")
        self.assertEqual(rules.last_activity(fields, path.stat().st_mtime), datetime(2021, 1, 1, tzinfo=timezone.utc))
        fields = dict(date="2000-01-01")
        os.utime(path, (stamp.timestamp(), stamp.timestamp()))
        self.assertEqual(rules.last_activity(fields, path.stat().st_mtime), stamp.astimezone())
        self.assertEqual(rules.last_activity(fields), datetime(2000, 1, 1).astimezone())
        fields.update(updated_at="2026-01-01", synced_at="invalid")
        self.assertEqual(rules.last_activity(fields, path.stat().st_mtime), stamp.astimezone())

    def test_stale_legacy_file(self):
        path = self.team()
        self.start()
        old = datetime(2001, 2, 3, 4, 5)
        lines = [line for line in path.read_text().splitlines(keepends=True) if not line.startswith("updated_at:")]
        for synced in (True, False):
            text = "".join(lines)
            if synced:
                text = text.replace("---\n", "---\nsynced_at: 2001-02-03 04:05\n", 1)
            path.write_text(text)
            if not synced:
                os.utime(path, (old.timestamp(), old.timestamp()))
            row = json.loads(self.call("next", "--stale", "--json"))["stale"][0]
            self.assertEqual(row["updated_at"], old.astimezone().isoformat())
            self.assertIn("R7 stale item42", str(self.report(0, "--all-history")["warnings"]))

    def test_board_json(self):
        self.team()
        self.start()
        self.finish("--exempt", "read only")
        self.open_run("--reviewer", "qa", ident="43")
        self.call("task", "handoff", "43", "--to", "qa")
        self.call("decide", "add", "--slug", "ship", "--title", "Ship", "--owner", "bot",
                  "--why", "tested", "--conclusion", "ready")
        board = self.base/"BOARD.md"
        board.write_text("unchanged")
        before = self.snapshot()
        data = json.loads(self.call("next", "--board", "--json"))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(data["root"], str(self.root))
        self.assertEqual(data["counts"], dict(active=1, closed=1, decisions=1, members=2))
        self.assertEqual(data["active"][0]["status"], "in_review")
        self.assertEqual(data["closed"][0]["id"], "item42")
        self.assertEqual(data["decisions"][0]["slug"], "ship")
        self.assertEqual([m["id"] for m in data["members"]], ["bot", "qa"])
        board.unlink()
        self.assertEqual(data, json.loads(self.call("next", "--board", "--json")))
        self.assertFalse(board.exists())

    def test_stale_empty_ledger(self):
        report = json.loads(self.call("next", "--stale", "--json", "--fail-on-stale", code=0))
        self.assertEqual(report["stale"], [])

    def test_stale(self):
        path = self.team()
        now = datetime(2026, 12, 13, 12)
        with patch.object(runs, "datetime", wraps=datetime) as clock:
            clock.now.return_value = now - timedelta(minutes=42)
            self.open_run("--branch", "feat/a", "--reviewer", "qa")
            self.call("task", "handoff", "42", "--to", "qa")
            self.open_run(ident="44")
            self.call("task", "handoff", "44", "--to", "qa", "--status", "blocked")
            self.open_run(ident="45")
            self.call("task", "close", "45", *self.internal_read, "--summary", "done", "--evidence", "tests")
            clock.now.return_value = now - timedelta(minutes=30)
            for ident in ("43", "41"):
                self.open_run(ident=ident)
            clock.now.return_value += timedelta(seconds=1)
            self.open_run(ident="40")
            clock.now.return_value = now
            before = self.snapshot()
            report = json.loads(self.call("next", "--stale", "--json", "--fail-on-stale", code=3))
            self.assertEqual(report["threshold_minutes"], 30)
            self.assertEqual([r["item"] for r in report["stale"]], ["item42", "item41", "item43"])
            updated = (now - timedelta(minutes=42)).astimezone().isoformat()
            self.assertEqual(report["stale"][0], dict(item="item42", status="in_review", owner="bot",
                             reviewer="qa", idle_minutes=42, updated_at=updated, branch="feat/a",
                             source="manual", path=str(path)))
            line = self.call("next", "--stale", "--minutes", "30").splitlines()[0]
            for part in ("item42", "in_review", "bot", "qa", "42m", updated, "feat/a", "manual"):
                self.assertIn(part, line)
            included = self.call("next", "--stale", "--include-blocked", "--fail-on-stale", code=3)
            self.assertIn("item44", included)
            self.assertNotIn("item45", included)
            self.assertEqual(self.call("next", "--stale", "--minutes", "43", "--fail-on-stale").strip(),
                             "OK: no stale runs (>= 43m)")
            self.assertEqual(before, self.snapshot())

    def test_stale_minutes_validation(self):
        for value in ("0", "-1", "bad"):
            self.call("next", "--stale", "--minutes", value, "--fail-on-stale", code=2)
        self.call("check", "--stale-minutes", "-1", code=2)
        self.scan("next", "--stale", "--minutes", "0", "--scan-dir", str(self.root), code=2)

    def test_check_stale_minutes(self):
        path = self.team()
        self.start()
        path.write_text(path.read_text().replace(read(path)[0]["updated_at"], "2001-01-01T00:00:00Z"))
        self.assertIn("WARN R7 stale item42", self.call("check", "--stale-minutes", "30"))
        result = self.report()
        self.assertTrue(result["ok"])
        self.assertEqual(result["checks"]["R7"]["status"], "WARN")
        self.assertIn("R7 stale item42", str(result["warnings"]))
        disabled = self.report(0, "--stale-minutes", "0", "--stale-hours", "999999")
        self.assertEqual(disabled["checks"]["R7"]["status"], "PASS")
        self.assertEqual(result["errors"], disabled["errors"])

    def test_workload(self):
        self.team()
        for ident in ("41", "42", "43"):
            self.open_run(ident=ident)
            self.call("task", "handoff", ident, "--to", "qa", "--status", "in_review" if ident == "42" else "active",
                      "--date", "2001-01-01")
        self.call("task", "handoff", "43", "--to", "qa", "--status", "blocked")
        result = self.report(0, "--wip-limit", "1", "--stale-hours", "2")
        self.assertEqual(result["checks"]["R7"]["status"], "WARN")
        for word in ("qa", "WIP", "stale", "blocked", "item42"):
            self.assertIn(word, str(result["warnings"]))
        self.assertNotIn("WIP", self.call("check", "--wip-limit", "2"))
        self.call("check", "--stale-hours", "-1", code=2)

    def test_sync_collaboration(self):
        path = self.team()
        sha = self.init_repo()
        self.sync_item("--owner", "bot", "--branch", "feat/a", "--lock", "main",
                       "--reviewer", "qa", "--require-review", status="in_progress")
        self.sync_item(status="done", cursor="e3")
        self.assertEqual(read(path)[0]["status"], "active")
        for i in range(2):
            self.call("task", "handoff", "42", "--to", "qa")
            self.sync_item(cursor=f"e{4+i}")
            self.assertEqual(read(path)[0]["status"], "in_review")
            self.call("task", "review", "42", "--by", "qa", "--verdict", "reject", "--finding", "S1:module:defect:fix error")
        self.sync_item(status="in_progress", cursor="e6")
        self.assertEqual(read(path)[0]["review"], "reject")
        self.sync_item(status="done", cursor="e6")
        self.assertEqual(read(path)[0]["status"], "blocked")
        self.call("task", "handoff", "42", "--to", "qa")
        self.call("task", "review", "42", "--by", "qa", "--verdict", "pass", "--commit", sha, "--author-model", "gpt-5", "--reviewer-model", "claude-opus-5-5")
        self.finish("--commit", sha)
        self.sync_item(status="done", cursor="e7")
        fields = read(path)[0]
        for key, value in dict(assignee="qa", reviewer="qa", review="pass", reject_rounds="2",
                               branch="feat/a", locks="main", commit=sha, status="closed").items():
            self.assertEqual(fields[key], value)
        self.report()

    def test_collaboration_rollback(self):
        self.team()
        self.start()
        before = self.snapshot()
        with patch("agent_charter.cli.write.render", side_effect=OSError("disk error")):
            self.call("task", "handoff", "42", "--to", "qa", code=2)
            self.call("task", "review", "42", "--by", "qa", "--verdict", "reject", "--finding", "S1:module:defect:fix error", code=2)
        self.assertEqual({p:v[0] for p,v in self.snapshot().items()}, {p:v[0] for p,v in before.items()})
        self.assertFalse((self.base/"journal").exists())

    def test_manual_and_legacy_source(self):
        path = self.team()
        self.start()
        board = self.base/"BOARD.md"
        self.assertEqual(read(path)[0]["source"], "manual")
        self.assertIn("manual", board.read_text())
        path.write_text(path.read_text().replace("source: manual\n", ""))
        board.write_text("<!-- AUTO-GENERATED by charter next --board; DO NOT EDIT -->\n# Agent Charter\n\n## Active Runs\n\n"
                         "| Item | Title | Owner | Created | Latest |\n| --- | --- | --- | --- | --- |\n"
                         '| [item42](runs/2026-12-12-item42.md) |  text: "true" \u96ea  | bot | 2026-12-12 |  |\n\n'
                         "## Recent Closed & Decisions\n\n\n## Bots Recent Activity\n\n" +
                         board.read_text().split("## Bots Recent Activity\n\n")[1])
        self.assertEqual(self.report(1)["checks"]["R5"]["status"], "FAIL")
        board.write_text(board.read_text().replace("\u96ea", "other"))
        self.assertEqual(self.report(1)["checks"]["R5"]["status"], "FAIL")
        self.call("next", "--board")
        self.assertIn("manual", board.read_text())
        self.finish("--exempt", "read only")
        self.assertIn("manual", board.read_text().split("## Recent Closed")[1])
        self.report()

    def test_source_retained(self):
        path = self.team()
        self.sync_item("--owner", "bot", "--reviewer", "qa")
        board = self.base/"BOARD.md"
        self.assertIn("orca:42", board.read_text().split("## Recent Closed")[0])
        self.sync_item("--date", "2026-12-13", cursor="e3")
        synced = read(path)[0]["synced_at"]
        self.assertRegex(synced, r"^2026-12-13 \d\d:\d\d$")
        self.call("task", "log", "42", "--bot", "bot", "progress")
        self.call("task", "handoff", "42", "--to", "qa")
        self.call("task", "review", "42", "--by", "qa", "--verdict", "pass", *self.models)
        self.finish()
        fields = read(path)[0]
        self.assertEqual((fields["source"], fields["source_cursor"], fields["synced_at"]), ("orca:42", "e3", synced))
        self.assertIn("orca:42", board.read_text().split("## Recent Closed")[1])
        self.report()

    def test_default_workload_and_recent_log(self):
        for ident in ("41", "42", "43", "44"):
            self.open_run(ident=ident)
        self.assertIn("bot WIP 4 > 3", self.call("check"))
        self.finish("--exempt", "read only")
        self.assertNotIn("WIP", self.call("check"))
        self.call("task", "log", "41", "--bot", "bot", "work", "--date", "2000-01-01")
        self.assertIn("stale item41", self.call("check"))
        self.call("task", "log", "41", "--bot", "bot", "updated", "--date", "2099-01-01")
        self.assertNotIn("stale item41", self.call("check"))

    def test_primary_from_linked_worktree(self):
        self.init_repo()
        primary = self.root
        linked = primary/"feature"
        self.git("worktree", "add", "-q", "-b", "feature", str(linked))
        self.root = linked
        self.base = linked/".charter"
        self.start()
        self.report()
        (primary/"tracked").write_text("dirty")
        self.assertEqual(self.report(1)["checks"]["R6"]["status"], "FAIL")

    def test_sync_review_and_locks(self):
        path = self.team()
        self.open_run("--lock", "main", ident="1")
        self.sync_item("--owner", "bot", "--lock", "main", code=2)
        self.sync_item("--owner", "bot", "--reviewer", "bot", code=2)
        self.assertFalse(path.exists())
        self.sync_item("--owner", "bot", "--reviewer", "qa")
        self.call("task", "handoff", "42", "--to", "qa")
        self.sync_item(status="done", cursor="e3")
        self.assertEqual(read(path)[0]["status"], "in_review")
        self.call("task", "review", "42", "--by", "qa", "--verdict", "pass", *self.models)
        self.sync_item(status="done", cursor="e3")
        self.assertEqual(read(path)[0]["status"], "in_review")
        self.finish()
        self.assertEqual(read(path)[0]["status"], "closed")
        self.report()

    def test_author_distinct_from_owner(self):
        for ident in ("lead", "tester", "builder"):
            self.add(ident, "--model", "gpt-6.3-astra" if ident == "builder" else "gemini-4-neon")
        for owner in ("lead", "tester"):
            self.call("task", "start", owner, "--owner", owner, "--title", "code", "--author", "builder",
                      "--reviewer", "tester")
            self.call("task", "review", owner, "--by", "builder", "--verdict", "pass", code=2)
            self.call("task", "review", owner, "--by", "tester", "--verdict", "pass",*self.models)
            fields, _ = read(self.base/"runs"/f"2026-12-12-item{owner}.md")
            self.assertEqual(fields["author_model"], "gpt-6.3-astra")
        self.assertEqual(self.report(0, "--stale-hours", "999999")["checks"]["R7"]["status"], "PASS")

    def test_author_updates(self):
        path = self.team()
        self.add("dev")
        self.open_run("--author", "unknown", code=2)
        self.open_run()
        self.call("task", "handoff", "42", "--to", "dev", "--author", "dev")
        self.assertEqual(read(path)[0]["owner"], "bot")
        self.call("task", "review", "42", "--by", "bot", "--author", "qa", "--verdict", "pass", *self.models)
        self.assertEqual(read(path)[0]["author"], "qa")
        self.finish("--author", "bot", code=2)
        self.finish("--author", "dev", code=2)
        self.finish("--author", "qa")
        self.open_run(ident="43")
        self.call("task", "review", "43", "--by", "qa", "--verdict", "pass", *self.models)
        self.call("task", "close","43","--summary","ok","--evidence","ok","--author","dev","--notify-exempt","internal",code=2)
        self.call("task", "review","43","--by","qa","--author","dev","--verdict","pass",*self.models)
        self.call("task", "close", "43", "--summary", "ok", "--evidence", "ok", "--author", "dev",
                  "--notify-exempt", "内部子单")
        self.assertEqual(read(path.with_name("2026-12-12-item43.md"))[0]["author"], "dev")

    def test_family_aliases(self):
        for family, names in {
            "openai": "gpt-6.3-astra OpenAI/GPT-5 o3-mini antigravity/gpt-5",
            "google": "gemini-4-neon",
            "anthropic": "claude-opus-5-5 anthropic/claude-sonnet-4",
            "": "DeepSeek-R1 o12 codex-openai agy/custom antigravity cc claude-opus",
        }.items():
            for name in names.split():
                self.assertEqual(rules.model_family(name), family, name)

    def test_default_model_engine_family(self):
        self.team()
        self.call("team", "set", "qa", "--engine", "codex", "--model", "default", "--orca-bot", "qa")
        self.open_run()
        for model in ("gpt-6.3-astra", "gemini-4-neon"):
            self.call("task", "review", "42", "--by", "qa", "--verdict", "pass", "--author-model", "claude-opus-5", "--reviewer-model", model)
            self.assertEqual("differs from MEMBERS.md" in str(self.report(0, "--all-history")["warnings"]), model.startswith("gemini"))
