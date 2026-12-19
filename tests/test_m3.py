"""Offline migration and the host-facing read and verification contracts."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from _harness import LedgerTestCase, read, save
from agent_charter.adapters import orca, sync
from agent_charter.engine.audit.watch import watch
from agent_charter.store.config import load


class Kernel(LedgerTestCase):
    def test_subrepository_alone_and_tree_tamper(self):
        path = self.team()
        self.start()
        (self.root / "charter.repo.toml").write_text('[verify]\ncommands=["exit 1"]')
        sub = self.root / "tools" / "lib"
        sub.mkdir(parents=True)
        (sub / "charter.repo.toml").write_text('[verify]\ncommands=["true"]')
        with patch.object(self, "root", sub):
            sha = self.init_repo()
        args = (*self.approve, *self.models, "--subrepo-commit", "lib=" + sha)
        self.assertIn("task verify", self.call(*args, code=2))
        self.call("task", "verify", "42", "--checkout", str(sub))
        self.call(*args)
        fields, body = read(path)
        self.assertEqual(fields["verify_policy"], "required_if_configured")
        self.assertIn("reviewed_receipt_id", fields)
        self.call("git", "verify-merge", "42", "--subrepo", "lib", "--commit", sha)
        for why in ("todo", "approved recovery"):
            self.finish("--match-reviewed", "--verify-exempt", why, code=2)
        save(path, dict(fields, reviewed_subrepo_trees=json.dumps({"lib": "a"*40})), body)
        self.call("git", "verify-merge", "42", "--subrepo", "lib", "--commit", sha, code=2)
        self.finish("--match-reviewed", code=2)

    def test_no_subproject_policy_does_not_inherit_parent(self):
        self.team()
        self.start()
        (self.root / "charter.repo.toml").write_text('[verify]\ncommands=["exit 1"]')
        self.init_repo()
        sha = self.subproject("lib")
        self.call(*self.approve, *self.models, "--subrepo-commit", "lib=" + sha)

    def test_watch_uses_remote_and_preserves_review(self):
        path = self.team()
        self.start()
        fields, body = read(path)
        config = load(self.root)[0]
        cutoff = config["check"]["cutover_date"] = "2026-01-02"
        now = datetime.now().astimezone()
        fields.update(source="orca:42", updated_at=(now - timedelta(hours=1)).isoformat())
        event = dict(kind="status", at=int(now.timestamp()*1000), data={"from":"waiting", "to":"in_progress"})
        remote = dict(item=dict(number=42, status="in_progress"), events=[event])
        with patch.object(orca, "transitions", return_value=([], [])) as history, patch.object(orca, "lookup", return_value=remote):
            save(path, fields, body)
            self.assertEqual(watch([self.root], 30, config, sync)["reason"], "noop")
            history.assert_called_once_with(self.root, config["coordinator"], cutoff)
            remote["item"]["status"] = "done"
            for changes in (dict(status="in_review"), dict(status="blocked", review="reject", reviewer="qa")):
                save(path, dict(fields, **changes), body)
                before = path.read_bytes()
                self.assertEqual(watch([self.root], 30, config, sync)["stale"][0]["action"], "remote_closed_ledger_open")
                self.assertEqual(path.read_bytes(), before)
        self.assertEqual(orca.actor(dict(owner=dict(name="Dev"))), "dev")
        self.assertEqual(orca.actor(dict(actor=dict(kind="user"))), "user")

    def test_local_policy_and_profile_drift(self):
        (self.root / "charter.repo.toml").unlink()
        (self.base / "repo.toml").write_text('[invariants]\ncheck_doc_links=true')
        (self.root / "notes.md").write_text("[broken](missing.md)")
        self.init_repo()
        self.assertIn("missing.md", self.call("check", "--hygiene", code=1))
        from agent_charter.store.git import hygiene
        for ref in ("index", "HEAD"):
            self.assertIn("missing.md", " ".join(hygiene.issues(self.root, ref)))
        folder = self.base / "bots" / "dev"
        folder.mkdir(parents=True)
        (folder / "SOUL.md").write_text("`.charter/decisions/missing.md`")
        (folder / "MEMORY.md").write_text("L3/L4\ngemini-4-neon")
        findings = self.call("check", "--rules", "W6", code=1)
        for text in ("missing local reference", "deprecated memory", "hardcoded model"):
            self.assertIn(text, findings)

    def test_export_is_read_only(self):
        self.team()
        self.start()
        before = self.snapshot()
        data = json.loads(self.call("next", "--export", "--only", "ledger", "--no-orca", "--json"))
        self.assertEqual(data["schemaVersion"], "charter.export.v1")
        self.assertEqual(data["ledger"]["workspaces"][0]["active"][0]["id"], "item42")
        self.assertFalse({"quota","view","diagnostics"} & data.keys())
        self.assertEqual(before, self.snapshot())

    def test_notification_policy_is_inclusive_and_never_weakens_new_closes(self):
        path = self.team()
        self.start()
        config = self.base / "config.toml"
        config.write_text('[check]\nnotify_since="2026-12-13"')
        self.call(*self.closing, "--exempt", "internal only", code=2)
        self.finish("--exempt", "internal only")
        fields, body = read(path)
        fields.pop("notify_exempt")
        clean = body.split("- Notify-Exempt:")[0]
        fields["finished_at"] = "2026-12-12T23:59:59+08:00"
        save(path, fields, clean)
        self.report(0, "--rules", "R10")
        for changes, text in [
            ({"closed_at": "2026-12-13"}, clean),
            ({"finished_at": "2026-12-13T00:00:00+08:00"}, clean),
            ({"notified_at": fields["finished_at"]}, clean),
            ({"notify_receipt": "bad"}, clean),
            ({}, body),
        ]:
            save(path, {**fields, **changes}, text)
            self.report(1, "--rules", "R10")
        config.unlink()
        save(path, fields, clean)
        self.report(1, "--rules", "R10")

    def test_invalid_notification_dates(self):
        for value in ('""', '"2026-02-29"', '"20261213"', '"2026-12-13T00:00:00Z"', 'true', '42', '[]'):
            with self.subTest(value=value):
                (self.base / "config.toml").write_text("[check]\nnotify_since=" + value)
                with self.assertRaisesRegex(ValueError, "notify_since"):
                    load(self.root)

    def test_offline_upgrade(self):
        path = self.team()
        self.start()
        self.finish("--exempt", "internal only")
        fields, body = read(path)
        fields["finished_at"] = "2026-12-12T23:59:59+08:00"
        fields.pop("schema_version")
        fields.pop("notify_exempt")
        save(path, fields, body.split("- Notify-Exempt:")[0])
        before = path.read_bytes()
        original_body = read(path).body
        script = Path(__file__).resolve().parents[1]/"scripts/upgrade_ledger.py"
        def upgrade(*args):
            return json.loads(subprocess.check_output([sys.executable, script, self.root, *args]))
        failed = subprocess.run([sys.executable, script, self.root, "--apply"], capture_output=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(before, path.read_bytes())
        (self.base / "config.toml").write_text('[check]\nnotify_since="2026-12-13"')
        self.assertGreater(upgrade()["files"], 0)
        self.assertEqual(path.read_bytes(), before)
        upgrade("--apply")
        self.assertEqual(read(path).fields["schema_version"], "2")
        self.assertNotIn("notify_receipt", read(path).fields)
        self.assertNotIn("notify_exempt", read(path).fields)
        self.assertEqual(read(path).body, original_body)
        self.assertEqual(upgrade("--apply")["files"], 0)
        self.report(0, "--rules", "R1,R5,R10")

    def test_profile_tokens_only_exclude_resolved_spans(self):
        (self.base / "config.toml").write_text('[check]\ndeprecated_memory_tokens=["old-id"]')
        folder = self.base / "bots" / "bot"
        folder.mkdir(parents=True)
        soul = folder / "SOUL.md"
        (folder / "old-id.md").touch()
        (self.root.parent / "old-id.md").touch()
        for target in ("`./old-id.md`", "[role](./old-id.md)", "`~/old-id.md`"):
            soul.write_text(target)
            self.report(0, "--rules", "W6")
            soul.write_text("old-id " + target)
            self.assertIn("deprecated instruction token", self.call("check", "--rules", "W6", code=1))
        soul.write_text("[old-id](./old-id.md)")
        self.report(1, "--rules", "W6")
        soul.write_text("`./old-id.md` and `./broken-old-id.md`")
        text = self.call("check", "--rules", "W6", code=1)
        self.assertIn("missing local reference ./broken-old-id.md", text)
        self.assertIn("deprecated instruction token", text)
        soul.write_text("`./old-id.md`")
        (folder / "MEMORY.md").write_text("`./old-id.md`")
        self.assertIn("deprecated memory token", self.call("check", "--rules", "W6", code=1))

    def test_checkout_local_references_do_not_mask_other_links(self):
        (self.root / ".gitignore").write_text(".charter/\nhosts/local.md\n")
        (self.root / "hosts").mkdir()
        (self.root / "hosts/local.md").touch()
        from agent_charter.store import ledger, schedules
        header = [ledger.row(schedules.COLUMNS), ledger.row(["---"] * len(schedules.COLUMNS))]
        (self.base / "SCHEDULES.md").write_text("\n".join(header) + "\n")
        (self.root / "tracked.md").touch()
        (self.root / "charter.repo.toml").write_text(
            'notes="`hosts/local.md` `.charter/SCHEDULES.md` [tracked](tracked.md)"\n[render]\nmanaged=true')
        self.call("setup", "render")
        self.init_repo()
        child = self.root.parent / "feature"
        self.git("worktree", "add", "-q", "-b", "feature", str(child))
        self.call("check", "--rules", "W6", root=child)
        (child / "tracked.md").unlink()
        profile = self.base / "bots" / "bot"
        profile.mkdir(parents=True)
        (profile / "SOUL.md").write_text("`hosts/local.md`")
        errors = self.call("check", "--rules", "W6", root=child, code=1)
        self.assertIn("missing local reference tracked.md", errors)
        self.assertIn("SOUL.md:1 missing local reference hosts/local.md", errors)
        self.assertNotIn("missing local reference .charter/SCHEDULES.md", errors)

    def test_shared_bot_files_are_checked_once(self):
        peer = self.root.parent / "peer"
        peer.mkdir()
        self.call("setup", "init", root=peer)
        bots = self.root.parent / "shared-bots"
        bots.mkdir()
        (bots / "SOUL.md").write_text("`./missing.md`")
        (bots / "MEMORY.md").write_text("L3/L4")
        output = self.call("check", "--rules", "W6", "--scan-dir", str(peer.parent),
                           "--bots-dir", str(bots), "--json", code=1)
        data = json.loads(output)
        for name in ("SOUL.md", "MEMORY.md"):
            self.assertEqual(sum(name in e for r in data["repositories"] for e in r["errors"]), 1)

    def test_rollback_preserves_each_workspace(self):
        from agent_charter.store import ledger
        bases = [self.root.parent / name / ".charter" for name in ("first", "last")]
        for base in bases:
            base.parent.mkdir()
        with self.assertRaises(RuntimeError):
            with ledger.transaction(*bases):
                for base in bases:
                    ledger.write_text(base / "BOARD.md", "temporary")
                raise RuntimeError("rollback")
        for base in bases:
            self.assertTrue(base.parent.is_dir())
            self.assertFalse(base.exists())
