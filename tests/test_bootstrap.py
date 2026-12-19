from agent_charter.adapters.notify import receipt_paths
import json
import os
import subprocess
import sys
from unittest.mock import patch

from _harness import LedgerTestCase
from agent_charter.store.config import load, user_file


class Bootstrap(LedgerTestCase):
    def test_zero_config_and_external(self):
        for system in ("linux", "darwin"):
            with patch.object(sys, "platform", system), patch.dict(os.environ, PATH=""):
                self.call("setup", "render", "--check")
                self.report()
                self.call("next")
                self.assertEqual(json.loads(self.call("check", "--watch", "--json", code=1))["reason"], "noop")
        self.assertFalse(user_file().exists())
        root = self.root.parent / "upstream"
        root.mkdir()
        subprocess.run(["git", "init", "-q", root], check=True)
        self.call("setup", "init", "--exclude", "--claude-md", root=root)
        self.assertTrue((root / ".charter/repo.toml").exists())
        self.assertEqual((root / "CLAUDE.md").read_bytes(), (root / "AGENTS.md").read_bytes())
        self.assertFalse(subprocess.check_output(["git", "-C", root, "status", "--porcelain"]))
        self.call("setup", "init", "--exclude", "--force", "--claude-md", root=root)
        self.assertEqual((root / ".git/info/exclude").read_text().count("/.charter/"), 1)

    def test_config_layers_and_hub(self):
        self.call("setup", "init", "--hub", "--force", "--link-user-config", "--coordinator", "lead")
        path = self.root / "charter.toml"
        (self.base / "config.toml").write_text("[check]\nmemory_max_entries=2\n")
        config, origin = load(self.root)
        self.assertEqual(config["coordinator"], "lead")
        self.assertEqual(config["check"]["memory_max_entries"], 30)
        self.assertEqual(origin["check.memory_max_entries"], str(path))
        before = path.read_bytes()
        self.call("setup", "init", "--hub", "--force")
        self.assertEqual(path.read_bytes(), before)
        path.write_text("include='charter.toml'")
        with self.assertRaises(ValueError):
            load(self.root)

    def test_install_local(self):
        self.call("setup", "install")
        self.call("setup", "install", "--check")
        home = self.root.parent
        for path in (".agents/skills", ".claude/skills", ".codex/skills", ".gemini/config/skills"):
            self.assertTrue((home / path / "agent-charter/SKILL.md").is_file())
        for path in (".claude/CLAUDE.md", ".codex/AGENTS.md", ".gemini/config/GEMINI.md"):
            self.assertTrue((home / path).is_symlink())
        self.call("setup", "doctor", "--json")
        self.assertTrue((home / ".local/bin/charter").is_file())

    def test_notification_preflight_and_retry(self):
        self.team()
        self.start()
        user_file().parent.mkdir(parents=True)
        user_file().write_text('[notify]\ndriver="command"')
        from agent_charter.adapters.notify import command

        with patch.object(command, "send", return_value="command:success42") as send:
            self.call(*self.closing, code=2)
            send.assert_not_called()
            self.call(*self.approve, *self.models)
            self.call(*self.closing, "--dry-run", code=1)
            send.assert_not_called()
            with patch("agent_charter.cli.write.journal", side_effect=OSError("failure")):
                self.call(*self.closing, code=2)
            marker = receipt_paths(self.base, "item42")[0]
            self.assertEqual(marker.read_text().strip(), "command:success42")
            self.call(*self.closing, code=2)
            self.call(*self.closing, "--notify-receipt", marker.read_text().strip())
            send.assert_called_once()

    def test_parent_commit(self):
        parent = self.root.parent / "parent"
        parent.mkdir()
        subprocess.run(["git", "init", "-q", parent], check=True)
        (self.base / "config.toml").write_text(f'parent_repo="{parent}"')
        self.team()
        self.start()
        subprocess.run(
            [
                "git",
                "-C",
                parent,
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.org",
                "commit",
                "--allow-empty",
                "-qm",
                "unclaimed",
            ],
            check=True,
        )
        self.assertIn("unclaimed", self.finish("--exempt", "read only", code=2))

    def test_reference_only_review(self):
        self.team()
        self.call("team", "set", "qa", "--role", "sentinel")
        self.init_repo()
        self.git("switch", "-qc", "docs")
        self.start()
        doc = self.root / "skill/agent-charter/references/policy.md"
        doc.parent.mkdir(parents=True)
        doc.write_text("# Policy")
        self.git("add", str(doc))
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "reference")
        self.call(
            *self.approve,
            *self.models,
            "--commit",
            self.git("rev-parse", "HEAD"),
            "--role-override-reason",
            "docs only",
        )

    def test_team_and_memory(self):
        self.call("team", "init")
        self.call("team", "add", "dev", "--role", "builder", "--name", "Development")
        folder = self.base / "bots/dev"
        self.assertTrue((folder / "SOUL.md").is_file())
        self.report()
        (self.base / "config.toml").write_text(
            '[check]\ndeprecated_memory_tokens=["obsolete"]\n[check.allowed_members]\nproject=["lead"]'
        )
        self.report(1, "--rules", "W5")
        (folder / "MEMORY.md").write_text("Do not use obsolete")
        self.report(0, "--rules", "W6")
        (folder / "MEMORY.md").write_text("Use obsolete")
        self.report(1, "--rules", "W6")
        (folder / "SOUL.md").write_text("model gpt-5")
        self.assertEqual(len(self.report(1, "--rules", "W6")["workflow_alerts"]), 2)
        self.call("team", "mark-former", "dev")
        self.report(0, "--rules", "W5")

    def test_guard_hooks(self):
        self.init_repo()
        self.git("config", "core.hooksPath", "custom")
        from agent_charter.store.git.install import install, hooks_dir

        self.assertEqual(install([self.root], hooks_dir()), 1)
        self.assertEqual(self.git("config", "core.hooksPath"), "custom")
        self.assertEqual(install([self.root], hooks_dir(), force=True), 0)
