"""Regression cases for source evidence, receipts and derived ledger views."""
import json
from unittest.mock import patch

from _harness import LedgerTestCase
from agent_charter.adapters.notify import command, receipt_paths
from agent_charter.core.fsm import task, transition
from agent_charter.core.types import Block, Decision, State, Task
from agent_charter.store.config import user_file
from agent_charter.store.ledger import read, save


class Boundaries(LedgerTestCase):
    def test_policy_and_explicit_research(self):
        self.team()
        self.open_run("--kind", "research", "--research-model", "gpt-5",
                      "--research-model", "gemini-4")
        self.call("task", "log", "42", "--bot", "bot", "No claude-opus-5 in this study")
        self.report(1, "--rules", "W2")
        (self.base / "config.toml").write_text(
            '[policy.kind.research]\nmin_model_families=2\n[roles.observer]\n'
            'can_review_code=false\nmembers=["qa"]\nreview_only_paths=["policies/*.md"]\n')
        self.report(0, "--rules", "W2")
        self.call(*self.approve, *self.models, "--commit", "b" * 40, code=2)
        self.call("task", "log", "42", "--bot", "qa", "retest passed")
        self.report(0, "--rules", "W3")
        (self.base / "config.toml").write_text('[roles.observer]\ncan_review_code="false"\n')
        self.call("next", "--board", "--json", code=2)

    def test_task_and_decision_boundary(self):
        path = self.team()
        self.start()
        self.assertIsInstance(read(path).value, Task)
        self.add("boss")
        self.assertIsInstance(read(self.decide("record")).value, Decision)
        fields, body = read(path)
        for bad in (dict(schema_version="3"), dict(kind="unexpected"), dict(owner=True),
                    dict(reviewed_sha="0" * 7), dict(reviewed_subrepo_commits="repo=bad")):
            save(path, dict(fields, **bad), body)
            with self.assertRaises(ValueError):
                read(path)
            self.call("next", "--board", "--json", code=2)

    def test_approval_and_stale_author_or_tree(self):
        path = self.team()
        self.open_run()
        sha = self.init_repo()
        self.call(*self.approve, *self.models, "--commit", sha)
        fields, body = read(path)
        self.assertEqual(task(fields).state, State.APPROVED)
        self.assertEqual(task(fields, merged=True).state, State.MERGED)
        self.assertEqual(task(fields, tree="0"*40).state, State.OPEN)
        self.assertEqual(task(dict(fields, author="someone")).state, State.OPEN)
        with self.assertRaises(ValueError):
            transition(State.CLOSED, State.OPEN)
        for changes in (dict(reviewed_author="other"), dict(reviewed_tree_sha="0"*40)):
            save(path, dict(fields, **changes), body)
            self.call("git", "verify-merge", "42", "--commit", sha, code=2)
            self.finish("--match-reviewed", code=2)

    def test_live_branch_invalidates_approval(self):
        self.team()
        self.open_run("--branch", "work")
        sha = self.init_repo()
        self.git("switch", "-qc", "work")
        self.call(*self.approve, *self.models, "--commit", sha)
        self.call("git", "verify-merge", "42", "--commit", sha)
        (self.root / "tracked").write_text("changed")
        self.git("add", "tracked")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "advance")
        self.call("git", "verify-merge", "42", "--commit", sha, code=2)
        self.assertIn("needs_reverify", self.call("next", "--brief", "--item", "42", "--json"))
        self.git("switch", "-q", "main")
        self.finish("--match-reviewed", code=2)

    def test_block_source_is_metadata(self):
        path = self.team()
        self.sync_item("--owner", "bot", status="waiting")
        self.assertEqual(read(path).value.blocked, Block.EXTERNAL)
        self.call("task", "handoff", "42", "--to", "qa", "--status", "blocked")
        self.call("task", "log", "42", "--bot", "bot", "Orca status: blocked (needs_you)")
        self.assertEqual(read(path).value.blocked, Block.MANUAL)
        result = json.loads(self.call("next", "--stale", "--include-auto-blocked", "--json"))
        self.assertEqual(result["autoBlocked"], [])

    def test_w4_does_not_trust_identical_short_values(self):
        path = self.team()
        self.start()
        fields, body = read(path)
        (self.base / "config.toml").write_text('[check]\ncutover_date="2026-12-16"')
        for day, code in (("2026-12-15", 0), ("2026-12-16", 1)):
            for value in ("a"*7, "a"*64):
                save(path, dict(fields, status="closed", closed_at=day, review="pass",
                                reviewer="qa", commit=value, reviewed_sha=value), body)
                result = self.report(code, "--rules", "W4")
                self.assertTrue(result["workflow_alerts" if code else "hygiene_info"])

    def test_preview_of_two_parent_tree(self):
        self.team()
        self.open_run()
        self.init_repo()
        self.git("switch", "-qc", "source")
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.org")
        for name in ("source", "main"):
            if name == "main":
                self.git("switch", "-q", "main")
            (self.root / name).touch()
            self.git("add", name)
            self.git(*identity, "commit", "-qm", name)
        source = self.git("rev-parse", "source")
        base = self.git("rev-parse", "main")
        self.call(*self.approve, *self.models, "--commit", source)
        self.git(*identity, "merge", "--no-ff", "-qm", "combine", "source")
        args = ("task", "close", "42", "--dry-run", "--match-reviewed", "--json", "--notify-exempt", "internal work")
        before = self.snapshot()
        result = json.loads(self.call(*args))
        self.assertTrue(result["preflightOk"] and result["readOnly"])
        self.assertEqual(result["pending"], ["summary_evidence"])
        self.assertFalse(result["readyToClose"] or result["authorized"])
        evidence, = result["integration"]
        self.assertEqual(evidence["parents"], [base, source])
        self.assertEqual(evidence["reviewedSource"], source)
        self.assertEqual(evidence["mergeCommit"], self.git("rev-parse", "main"))
        self.assertEqual(evidence["mergeTree"], self.git("rev-parse", "main^{tree}"))
        self.assertNotEqual(evidence["mergeTree"], evidence["sourceTree"])
        self.assertEqual(self.snapshot(), before)

    def test_repository_receipts_and_legacy_reconciliation(self):
        self.team()
        self.start()
        self.call(*self.approve, *self.models)
        user_file().parent.mkdir(parents=True)
        user_file().write_text('[notify]\ndriver="command"')
        current, old = receipt_paths(self.base, "item42")
        alias = self.root.parent / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        self.assertEqual(receipt_paths(alias / ".charter", "item42")[0], current)
        other, _ = receipt_paths(self.root.parent / "other/.charter", "item42")
        self.assertNotEqual(current, other)
        other.parent.mkdir(parents=True)
        other.touch()
        with patch.object(command, "send", return_value="command:success42") as send:
            for data in (b"", b"command:previous42\n"):
                old.write_bytes(data)
                self.call(*self.closing, code=2)
                send.assert_not_called()
                self.assertEqual(old.read_bytes(), data)
                self.assertFalse(current.exists())
            old.unlink()
            self.call(*self.closing)
            send.assert_called_once()
        self.assertEqual(current.read_bytes(), b"command:success42\n")
        self.assertEqual(other.read_bytes(), b"")

    def test_board_is_stable_across_clients(self):
        self.team()
        self.open_run()
        board = self.base / "BOARD.md"
        inode = board.stat().st_ino
        self.call("next", "--board")
        self.assertEqual(inode, board.stat().st_ino)
        content = board.read_bytes().replace(b"by charter next --board", b"by client board").replace(b"\n", b"\r\n")
        board.write_bytes(content)
        self.report(0, "--rules", "R5", "--fix-safe")
        self.assertEqual(content, board.read_bytes())
        board.write_bytes(content.replace(b"item42", b"item43"))
        self.report(1, "--rules", "R5")
