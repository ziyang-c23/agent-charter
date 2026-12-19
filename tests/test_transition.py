from agent_charter.adapters.notify import receipt_paths
from _harness import LedgerTestCase
from agent_charter.store.ledger import read, save
from pathlib import Path


class Transition(LedgerTestCase):
    def test_overlay(self):
        (self.root / "charter.repo.toml").unlink()
        local = self.base / "repo.toml"
        local.write_text('[check]\nmemory_max_entries=1\n')
        target = self.root / "AGENTS.md"
        target.write_text("custom")
        self.call("setup", "render")
        self.call("setup", "render", "--check")
        self.report(0, "--rules", "W6")
        self.assertEqual(target.read_text(), "custom")
        local.write_text('purpose="test"\n[render]\nmanaged=true')
        self.report(1, "--rules", "W6")
        self.call("setup", "render")
        self.report(0, "--rules", "W6")

    def test_w4_boundary(self):
        path = self.team()
        self.start()
        fields, body = read(path)
        (self.base / "config.toml").write_text('[check]\ncutover_date="2026-03-02"')
        for day, status, code in (("2026-03-01", "closed", 0), ("2026-03-02", "closed", 1),
                                  ("2026-03-03", "closed", 1), ("", "closed", 1),
                                  ("2026-03-01", "active", 1)):
            fields.update(status=status, closed_at=day, review="pass", reviewed_sha="a"*40, commit="b"*40)
            save(path, fields, body)
            result = self.report(code, "--rules", "W4")
            self.assertTrue(result["workflow_alerts" if code else "hygiene_info"])

    def test_upstream_instructions(self):
        root = self.root.parent / "upstream"
        root.mkdir()
        import subprocess
        subprocess.run(["git", "init", "-q", root], check=True)
        target = root / "AGENTS.md"
        target.write_text("custom")
        subprocess.run(["git", "-C", root, "add", "AGENTS.md"], check=True)
        self.call("setup", "init", "--exclude", root=root)
        self.call("setup", "render", "--check", root=root)
        self.assertEqual(target.read_text(), "custom")

    def test_tracked_render(self):
        self.init_repo()
        path = self.root / "charter.repo.toml"
        path.write_text('purpose="shared"')
        (self.base / "repo.toml").write_text('[check]\nmemory_max_entries=1')
        from agent_charter.store.config import load
        self.assertEqual(load(self.root)[0]["check"]["memory_max_entries"], 1)
        self.report(1, "--rules", "W6")
        self.call("setup", "render")
        self.report(0, "--rules", "W6")
        self.assertIn("shared", (self.root / "AGENTS.md").read_text())

    def test_environment(self):
        from agent_charter.store.paths import setting
        from unittest.mock import patch
        with patch.dict("os.environ", CHARTER_AGY_CACHE="new"):
            self.assertEqual(setting("CHARTER_AGY_CACHE"), "new")


class CheckoutAndDelivery(LedgerTestCase):
    def test_retirement(self):
        path = self.team()
        self.start()
        policy = self.base / "config.toml"
        policy.write_text('[check]\ncutover_date="2026-03-02"\nretired_subrepos=["archived"]')
        pair = "archived=" + "a"*40
        self.call(*self.approve, *self.models, "--subrepo-commit", pair, code=2)
        self.call(*self.approve, *self.models)
        self.finish("--match-reviewed", code=2)
        fields, body = read(path)
        fields.update(status="closed", reviewed_subrepo_commits=pair, subrepo_commits=pair, closed_at="2026-03-01")
        save(path, fields, body)
        result = self.report(0, "--rules", "R6")
        self.assertEqual(result["checks"]["R6"]["status"], "WARN")
        self.assertTrue(result["ok"] and result["hygiene_info"])
        self.assertFalse(result["workflow_alerts"])
        from unittest.mock import patch
        live = self.root / "live"
        live.mkdir()
        with patch.object(self, "root", live):
            self.init_repo()
            self.git("checkout", "-qb", "pending")
            self.git("-c", "user.name=Test", "-c", "user.email=test@example.org",
                     "commit", "--allow-empty", "-qm", "pending")
            both = pair + ",live=" + self.git("rev-parse", "HEAD")
        for change in (dict(closed_at="2026-03-02"), dict(finished_at="2026-03-02T00:00"),
                       dict(finished_at="bad"), dict(artifact_sha256="a"*64), dict(reviewed_subrepo_commits=both),
                       dict(subrepo_commits=both, reviewed_subrepo_commits=both)):
            save(path, dict(fields, **change), body)
            result = self.report(1, "--rules", "R6")
            if "subrepo_commits" in change:
                self.assertTrue(result["warnings"])
        save(path, fields, body)
        repo = self.root / "archived"
        repo.mkdir()
        (repo / ".git").symlink_to("missing")
        self.report(1, "--rules", "R6")

    def test_invalid_retirement(self):
        from agent_charter.store.config import load
        for value in (["../foo"], ["a/b"], "repo", [1], {}):
            with self.assertRaisesRegex(ValueError, "invalid check.retired_subrepos"):
                load(self.root, {"check": {"retired_subrepos": value}})

    def test_checkout(self):
        from contextlib import chdir
        from agent_charter.cli import main
        (self.root / ".gitignore").write_text(".charter/\n")
        self.call("setup", "render")
        original = (self.root / "AGENTS.md").read_bytes()
        self.init_repo()
        child = self.root.parent / "feature"
        self.git("worktree", "add", "-q", "-b", "feature", str(child))
        (child / "charter.repo.toml").write_text('name="Feature"\npurpose="Example"')
        args = ("check", "--rules", "W6")
        with chdir(child):
            self.assertEqual(main(["setup", "render"]), 0)
            self.assertEqual((self.root / "AGENTS.md").read_bytes(), original)
            self.assertIn("Feature", (child / "AGENTS.md").read_text())
            self.assertEqual(main(list(args)), 0)
            self.call(*args, root=child)
            (child / "AGENTS.md").write_text("drift")
            self.assertEqual(main(list(args)), 1)
            self.call(*args, root=child, code=1)
            self.call(*args)

class FeishuDelivery(LedgerTestCase):
    def setUp(self):
        super().setUp()
        import os, sys
        from unittest.mock import patch
        self.enterContext(patch.dict(os.environ, CHARTER_LARK_CLI=sys.executable))
        from agent_charter.store.config import user_file
        self.path = self.team()
        self.start()
        self.call(*self.approve, *self.models)
        user_file().parent.mkdir(parents=True)
        user_file().write_text('[notify]\ndriver="feishu"')
        self.marker = receipt_paths(self.base, "item42")[0]

    def test_binary(self):
        import os
        from unittest.mock import patch
        from agent_charter.adapters.notify import feishu
        local = Path.home() / ".local/bin/lark-cli"
        local.parent.mkdir(parents=True)
        local.touch(mode=0o700)
        with patch.dict(os.environ, PATH="", CHARTER_LARK_CLI=""):
            self.assertEqual(str(feishu.lark_bin()), str(local))
            os.environ["CHARTER_LARK_CLI"] = str(local.parent / "missing")
            with self.assertRaises(ValueError):
                feishu.preflight({})
        with patch.dict(os.environ, CHARTER_LARK_CLI=str(local.parent / "missing")):
            self.call(*self.closing, code=2)
        self.assertFalse(self.marker.exists())

    def test_delivery(self):
        from unittest.mock import patch
        from agent_charter.adapters.notify import feishu
        import json
        local = Path.home() / ".config/agent-charter/self.json"
        local.write_text(json.dumps({"open_id": "ou_" + "b"*32}))
        with patch.object(feishu, "invoke", return_value={"open_id": "ou_" + "a"*32}):
            self.call(*self.closing, code=2)
        self.assertFalse(self.marker.exists())
        with patch.object(feishu, "recipient", return_value="ou_" + "a"*32), \
                patch.object(feishu, "invoke", return_value={"data": {"message_id": self.receipt[5:]}}):
            self.call(*self.closing)
        self.assertEqual(self.marker.read_text().strip(), self.receipt)
        self.assertEqual(read(self.path)[0]["status"], "closed")

    def test_flat_receipt(self):
        from unittest.mock import patch
        from agent_charter.adapters.notify import feishu
        with patch.object(feishu, "recipient", return_value="ou_" + "a"*32), \
                patch.object(feishu, "invoke", return_value={"message_id": self.receipt[5:]}):
            self.assertEqual(feishu.send({}, "item42", "done"), self.receipt)

    def test_uncertain_delivery(self):
        from unittest.mock import patch
        from agent_charter.adapters.notify import feishu
        with patch.object(feishu, "recipient", return_value="ou_" + "a"*32), \
                patch.object(feishu, "send", side_effect=ValueError("timeout")) as send:
            self.call(*self.closing, code=2)
            self.assertEqual(self.marker.read_bytes(), b"")
            self.call(*self.closing, code=2)
            send.assert_called_once()
