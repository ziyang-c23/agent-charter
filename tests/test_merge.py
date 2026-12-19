from pathlib import Path
import io
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agent_charter.cli.git import main
from agent_charter.engine.merge import git as run_git


class MergeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home() / "tmp")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.host = self.base / "workspace"
        self.root = self.host / "tools/sdk"
        self.root.mkdir(parents=True)
        self.git("init", "-b", "main")
        self.git("config", "charter.worktreeRoot", str(self.base / "outside"))
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.org")
        self.git("commit", "--allow-empty", "-m", "initial commit")
        self.git("switch", "-c", "topic")
        self.git("commit", "--allow-empty", "-m", "reviewed change")
        self.sha = self.git("rev-parse", "HEAD")
        self.git("switch", "main")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def run_merge(self, *flags):
        with patch("pathlib.Path.cwd", return_value=self.root):
            return main(["merge", "--item", "42", "--branch", "topic", *flags])

    def test_auto_source_and_ledger_from_linked_tree(self):
        linked = self.base / "outside/other-name"
        self.git("worktree", "add", str(linked), "topic")
        (linked.parent / ".charter").mkdir()
        (self.host / ".charter").mkdir()
        args = ["merge", "--item", "item42", "--dry-run"]
        with patch("pathlib.Path.cwd", return_value=linked), patch("agent_charter.engine.merge.verify") as verify, \
                patch("agent_charter.engine.merge.check", return_value=0):
            self.assertEqual(main(args), 0)
            verify.assert_called_once_with(self.host, "item42", self.sha, "sdk")
            (self.root / ".charter").mkdir()
            (self.root / ".git/info/exclude").write_text(".charter/\n")
            self.assertEqual(main(args), 0)
            verify.assert_called_with(self.root, "item42", self.sha, None)

    def test_ledger_selection_fails_closed(self):
        with patch("agent_charter.engine.merge.verify") as verify, patch("agent_charter.engine.merge.check", return_value=0):
            def blocked():
                with patch("sys.stderr", new_callable=io.StringIO) as errors:
                    self.assertEqual(self.run_merge("--dry-run"), 1)
                self.assertIn("--charter-root", errors.getvalue())
                self.assertIn("--subrepo", errors.getvalue())
                verify.assert_not_called()

            blocked()
            (self.base / ".charter").mkdir()
            self.assertEqual(self.run_merge("--dry-run", "--subrepo", "sdk"), 0)
            verify.assert_called_once_with(self.base, "42", self.sha, "sdk")
            verify.reset_mock()
            (self.host / ".charter").symlink_to(self.base / ".charter")
            blocked()
            (self.host / ".charter").unlink()
            (self.host / ".charter").mkdir()
            blocked()
            explicit = ["--dry-run", "--charter-root", str(self.base)]
            self.assertEqual(self.run_merge(*explicit), 1)
            self.assertEqual(self.run_merge(*explicit, "--subrepo", "wrong"), 1)
            verify.assert_not_called()
            self.assertEqual(self.run_merge(*explicit, "--subrepo", "sdk"), 0)
            self.assertEqual(verify.call_args.args[0], self.base)

    def test_current_main_and_detached_require_explicit_branch(self):
        (self.host / ".charter").mkdir()
        detached = self.base / "detached"
        self.git("worktree", "add", "--detach", str(detached), "topic")
        with patch("agent_charter.engine.merge.verify") as verify, patch("agent_charter.engine.merge.check", return_value=0):
            for cwd in (self.root, detached):
                with patch("pathlib.Path.cwd", return_value=cwd):
                    args = ["merge", "--item", "42", "--dry-run"]
                    self.assertEqual(main(args), 1)
                    verify.assert_not_called()
                    self.assertEqual(main([*args, "--branch", "topic"]), 0)
                    self.assertEqual(verify.call_args.args[2], self.sha)
                    verify.reset_mock()

    def test_gate(self):
        (self.host / ".charter").mkdir()
        with patch("agent_charter.engine.merge.verify") as verify, patch("agent_charter.engine.merge.check", return_value=0) as check:
            original = self.git("rev-parse", "HEAD")
            self.assertEqual(self.run_merge("--dry-run"), 0)
            self.assertEqual(self.git("rev-parse", "HEAD"), original)
            verify.assert_called_once()
            verify.side_effect = ValueError("no review")
            self.assertNotEqual(self.run_merge(), 0)
            verify.side_effect = None
            check.return_value = 1
            self.assertNotEqual(self.run_merge(), 0)
            check.return_value = 0
            (self.root / "dirty").touch()
            self.assertNotEqual(self.run_merge(), 0)
            (self.root / "dirty").unlink()
            self.assertEqual(self.run_merge(), 0)
            self.assertEqual(self.git("rev-parse", "HEAD"), self.sha)
            self.git("commit", "--allow-empty", "-m", "unrelated change")
            self.assertNotEqual(self.run_merge(), 0)

    @unittest.skipUnless(os.getenv("CHARTER_BIN"), "set CHARTER_BIN to candidate charter for integration")
    def test_real_ledger(self):
        base = self.root / ".charter"
        (base / "runs").mkdir(parents=True)
        (self.root / ".git/info/exclude").write_text(".charter/\n")
        charter = os.environ["CHARTER_BIN"]
        for member in ("dev", "qa"):
            subprocess.run([charter, "team", "add", member, "--name", member, "--role", "test"],
                           cwd=self.root, check=True)
        path = base / "runs/2026-12-16-item42.md"
        record = dict(id="item42", owner="dev", author="dev", reviewer="qa", status="active",
                      review="pass", author_model="gpt-6.3-astra", reviewer_model="gemini-4-neon",
                      reviewed_sha=self.sha, created_at="2026-12-16", title="test")

        def write(**changes):
            fields = {**record, **changes}
            path.write_text("---\n" + "".join(f"{k}: {v}\n" for k, v in fields.items()) + "---\n")

        with patch("agent_charter.engine.merge.check", return_value=0):
            self.assertNotEqual(self.run_merge("--dry-run"), 0)
            for changes in (dict(review="reject"), dict(reviewer="dev"), dict(id="item99"),
                            dict(reviewer_model="gpt-5"), dict(author_model="codex-openai"),
                            dict(reviewed_sha=self.sha[:8]), dict(reviewed_sha="a"*40)):
                write(**changes)
                self.assertNotEqual(self.run_merge("--dry-run"), 0)
            write()
            self.assertEqual(self.run_merge("--dry-run"), 0)
            self.assertNotEqual(self.run_merge("--dry-run", "--subrepo", self.root.name), 0)
            import json
            write(reviewed_subrepo_commits=self.root.name + "=" + self.sha,
                  reviewed_subrepo_trees=json.dumps({self.root.name: self.git("rev-parse", self.sha+"^{tree}")}))
            self.assertNotEqual(self.run_merge("--dry-run", "--subrepo", self.root.name), 0)
            base.rename(self.host / ".charter")
            self.assertEqual(self.run_merge("--dry-run"), 0)
            self.assertEqual(self.run_merge("--dry-run", "--charter-root", str(self.host),
                                            "--subrepo", self.root.name), 0)

        self.git("commit", "--allow-empty", "-m", "advance trunk")
        self.assertEqual(self.run_merge("--verify-cmd", "git rev-parse --verify HEAD^2"), 0)
        self.assertEqual(self.git("rev-parse", "HEAD^2"), self.sha)
        message = self.git("log", "-1", "--format=%B")
        for trailer in ("Charter-Task: item42", "Charter-Reviewed-By: qa",
                        "Charter-Models: gpt-6.3-astra, gemini-4-neon"):
            self.assertIn(trailer, message)

    def diverge(self, conflict=False):
        (self.host / ".charter").mkdir()
        for branch, path in (("topic", "feature"), ("main", "feature" if conflict else "trunk")):
            self.git("switch", branch)
            (self.root / path).write_text(branch)
            self.git("add", path)
            self.git("commit", "-m", f"add file on {branch}")
        self.sha = self.git("rev-parse", "topic")
        self.git("config", "core.hooksPath", str(Path(__file__).resolve().parents[1] / "hooks"))
        self.git("config", "charter.worktreeRoot", str(self.base / "allowed"))
        return self.git("rev-parse", "main")

    @patch("agent_charter.engine.merge.verify")
    def test_divergent_candidate_and_preview(self, verify):
        base = self.diverge()
        refs = self.git("show-ref")
        trees = self.git("worktree", "list")
        with patch("pathlib.Path.cwd", return_value=self.root):
            self.assertEqual(main(["merge", "--check", "--branch", "topic"]), 0)
        verify.assert_not_called()
        self.assertEqual(self.run_merge("--dry-run", "--verify-cmd", "exit 3"), 0)
        self.assertEqual(self.git("show-ref"), refs)
        self.assertEqual(self.git("worktree", "list"), trees)
        self.assertFalse((self.root / ".git/charter-merge.lock").exists())
        cmd = 'test "$PWD" != "" && echo "$PWD" | grep -q "/allowed/.merge-candidates/" && test -f trunk && test -f feature && git rev-parse HEAD > "$HOME_RESULT"'
        result = self.base / "candidate"
        with patch.dict(os.environ, HOME_RESULT=str(result)):
            self.assertEqual(self.run_merge("--verify-cmd", cmd), 0)
        self.assertEqual(self.git("show", "-s", "--format=%P"), f"{base} {self.sha}")
        self.assertEqual(self.git("rev-parse", "main"), result.read_text().strip())
        self.assertEqual(self.git("worktree", "list", "--porcelain").count("worktree "), 1)
        self.assertTrue(verify.called)
        for call in verify.call_args_list:
            self.assertEqual(call.args, (self.host, "42", self.sha, "sdk"))
        self.assertEqual(self.run_merge(), 1)

    @patch("agent_charter.engine.merge.verify")
    def test_conflict_is_read_only(self, verify):
        self.diverge(conflict=True)
        refs = self.git("show-ref")
        trees = self.git("worktree", "list")
        with patch("pathlib.Path.cwd", return_value=self.root):
            self.assertEqual(main(["merge", "--check", "--branch", "topic"]), 1)
        self.assertEqual(self.run_merge(), 1)
        self.assertEqual(self.git("show-ref"), refs)
        self.assertEqual(self.git("worktree", "list"), trees)
        self.assertFalse(self.git("status", "--porcelain"))

    @patch("agent_charter.engine.merge.verify")
    def test_failed_checks_and_drift_leave_no_worktree(self, verify):
        base = self.diverge()
        trees = self.git("worktree", "list")
        for command in ("exit 4", "echo changed > feature", "git checkout --detach HEAD^",
                        "git branch -f topic HEAD^"):
            with self.subTest(command=command):
                self.assertEqual(self.run_merge("--verify-cmd", command), 1)
                self.assertEqual(self.git("rev-parse", "main"), base)
                self.assertEqual(self.git("worktree", "list"), trees)

    @patch("agent_charter.engine.merge.verify")
    def test_candidate_exception_cleanup_and_lock(self, verify):
        import fcntl
        base = self.diverge()
        lock = self.root / ".git/charter-merge.lock"
        linked = self.base / "allowed/sdk/topic"
        self.git("worktree", "add", str(linked), "topic")
        trees = self.git("worktree", "list")

        def interrupt(root, *args):
            if args[:2] == ("merge", "--no-ff"):
                with lock.open() as other, self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                raise KeyboardInterrupt
            return run_git(root, *args)

        with patch("agent_charter.store.git.merge.git", side_effect=interrupt), patch("pathlib.Path.cwd", return_value=linked):
            with self.assertRaises(KeyboardInterrupt):
                main(["merge", "--item", "42"])
        self.assertEqual(self.git("worktree", "list"), trees)
        self.assertEqual(self.git("rev-parse", "main"), base)
        with lock.open() as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    @patch("agent_charter.engine.merge.verify")
    def test_fast_forward_verifies_detached_source(self, verify):
        (self.host / ".charter").mkdir()
        base = self.git("rev-parse", "main")
        self.assertEqual(self.run_merge("--verify-cmd", "exit 1"), 1)
        self.assertEqual(self.git("rev-parse", "main"), base)
        cmd = f'test "$(git rev-parse HEAD)" = {self.sha} && ! git symbolic-ref -q HEAD'
        self.assertEqual(self.run_merge("--verify-cmd", cmd), 0)
        self.assertEqual(self.git("rev-parse", "main"), self.sha)

    @patch("agent_charter.engine.merge.verify")
    def test_rejected_hook_and_revoked_review(self, verify):
        base = self.diverge()
        hooks = self.base / "reject"
        hooks.mkdir()
        hook = hooks / "commit-msg"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.git("config", "core.hooksPath", str(hooks))
        trees = self.git("worktree", "list")
        self.assertEqual(self.run_merge(), 1)
        hook.unlink()
        verify.side_effect = [None, ValueError("review revoked")]
        self.assertEqual(self.run_merge(), 1)
        self.assertEqual(self.git("worktree", "list"), trees)
        self.assertEqual(self.git("rev-parse", "main"), base)

    @patch("agent_charter.engine.merge.verify")
    def test_concurrent_merges_recompute_main(self, verify):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        (self.host / ".charter").mkdir()
        self.git("switch", "-c", "other")
        self.git("commit", "--allow-empty", "-m", "another reviewed change")
        self.git("switch", "main")
        start = Barrier(2)

        def promote(branch):
            start.wait(timeout=10)
            return main(["merge", "--branch", branch, "--item", "42" if branch == "topic" else "43"])

        with patch("pathlib.Path.cwd", return_value=self.root), ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(promote, ("topic", "other"))), [0, 0])
        parents = self.git("show", "-s", "--format=%P", "main").split()
        self.assertCountEqual(parents, [self.sha, self.git("rev-parse", "other")])
