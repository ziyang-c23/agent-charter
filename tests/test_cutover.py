import json
import subprocess
from datetime import datetime, timedelta
from _harness import LedgerTestCase
from agent_charter.store.ledger import read, save


class WorkflowBoundary(LedgerTestCase):
    def setUp(self):
        super().setUp()
        self.path = self.team()
        self.start()
        self.fields, self.body = read(self.path)
        self.now = datetime.now()

    def log(self, *lines):
        body = self.body + "".join(f"\n- {self.now:%Y-%m-%d %H:%M} {line}" for line in lines)
        save(self.path, self.fields, body + "\n")

    def test_recovered_transition(self):
        for status in ("active", "closed"):
            self.fields.update(
                status=status,
                orca_status="done",
                source="orca:42",
                updated_at=self.now.astimezone().isoformat(),
            )
            self.log("[bot] Orca status: blocked (needs_you)", "[bot] Orca status: active (working)")
            self.assertFalse(self.report(0, "--rules", "W1")["hygiene_info"])
            watch = json.loads(self.call("check", "--watch", "--json", code=1))
            self.assertEqual(watch["reason"], "noop")
            self.assertFalse(watch["hygiene_info"])

    def test_cutover_is_strict_and_closed_only(self):
        self.fields.update(
            title="research code", kind="research", retested_by="qa", reviewed_sha="a"*40,
            status="closed",
            closed_at=str(self.now.date()),
            finished_at=self.now.isoformat(),
        )
        self.call("team", "set", "qa", "--role", "sentinel")
        self.log("[project-sentinel] retest PASS")
        for delta in (0, -1, 1):
            cutoff = self.now.date() + timedelta(days=delta)
            (self.base / "config.toml").write_text(f'[check]\ncutover_date="{cutoff}"')
            key = "hygiene_info" if delta > 0 else "workflow_alerts"
            self.assertEqual(len(self.report(int(delta <= 0), "--rules", "W2,W3")[key]), 2)
        self.fields.update(status="active")
        self.log("[project-sentinel] 审验代码通过")
        self.assertEqual(len(self.report(1, "--rules", "W2,W3")["errors"]), 2)
        (self.base / "config.toml").write_text('[check]\ncutover_date="invalid"')
        self.call("check", "--rules", "W3", code=2)

    def test_attribution(self):
        self.fields.update(title="code")
        self.log(
            "[bot] 修订政策，禁止 project-sentinel 常规复测，补回归测试",
            "[project-sentinel] 未复测，未重跑。纠偏规则：哨兵不得审验代码",
            "[project-sentinel] 沿用上轮复测，未重跑",
            "[bot] I reran tests. Do not ask sentinel to retest.",
            "[qa] 独立复测通过，project-sentinel 临时复测单已关闭",
            "[project-sentinel] 日志见 logs/retest-report.log",
            "[bot] 纠偏完成：已剔除 sentinel 常规代码复测，禁止重跑",
            "[bot] 已交 lead 与 project-sentinel 并行审验，待回报",
            "[project-sentinel] 不参与代码审验，不做常规复测",
            "[project-sentinel] 修订规则，禁止哨兵审验代码或重跑单测",
        )
        self.report(0, "--rules", "W3")
        self.log(
            "[project-sentinel] 独立复测通过，未签核",
            "[bot] project-sentinel 同 SHA 复测 PASS",
            "[project-sentinel] Review: pass",
            "[project-sentinel] reran tests",
            "[bot] 哨兵已重跑全套",
            "[project-sentinel] 未签字，但独立审验代码通过",
        )
        self.report(0, "--rules", "W3")

    def test_sentinel_review_on_code_without_sha(self):
        self.fields["kind"] = "code"
        self.log()
        self.call("team", "set", "qa", "--role", "sentinel")
        self.call(*self.approve, *self.models, code=2)


    def test_recovery_second_boundary(self):
        self.fields.update(orca_status="working")
        at = self.now.astimezone().replace(second=0, microsecond=0)
        self.log("[bot] Orca status: blocked (needs_you)")
        for delta in (-1, 0, 1):
            limit = (at + timedelta(seconds=delta)).isoformat()
            (self.base / "config.toml").write_text(f'[check]\ncutover_date="{limit}"')
            result = self.report(0, "--rules", "W1")
            self.assertFalse(result["workflow_alerts"])
        (self.base / "config.toml").write_text(f'[check]\ncutover_date="{at.date()}"')
        self.assertFalse(self.report(0, "--rules", "W1")["workflow_alerts"])
        for value in ("2026-01-01T01:00:00", "2026-01-01T01:00Z", "2026-02-30"):
            (self.base / "config.toml").write_text(f'[check]\ncutover_date="{value}"')
            self.call("check", "--rules", "W1", code=2)

    def test_unmanaged_instructions(self):
        peer = self.root.parent / "peer"
        peer.mkdir()
        (self.base / "config.toml").write_text(
            f'repositories=["{peer}"]\n[check]\ndeprecated_memory_tokens=["old/", "old log"]')
        target = peer / "AGENTS.md"
        target.write_text("`../project/AGENTS.md status --json`\n禁止 old log\nnever old/abc.md\n~~~\n../gone.md\n~~~\n"
                          "https://example.org/old/doc.md\n~/demo/<id>.md\n[ok](../project/AGENTS.md)")
        self.report(0, "--rules", "W6")
        target.write_text("old log\nold/\n[bad](../gone.md)\n`~/gone.md`\nagent-charter/references/checklist.md")
        self.assertEqual(len(self.report(1, "--rules", "W6")["errors"]), 5)


class CommitClaims(LedgerTestCase):
    def setUp(self):
        super().setUp()
        self.team()
        (self.root / ".gitignore").write_text("/.charter/\n")
        self.init_repo()
        self.start()
        self.open_run(ident="43")

    def commit(self):
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "commit",
            "--allow-empty",
            "-qm",
            "change",
        )
        return self.git("rev-parse", "HEAD")

    def test_checkpoints_do_not_claim_branch_commits(self):
        tip = self.commit()
        self.git("update-ref", "refs/orca/checkpoints/test", tip)
        self.assertIn("unclaimed", self.finish("--exempt", "internal", code=2))
        self.git("reset", "--soft", "HEAD~")
        self.finish("--exempt", "internal", "--dry-run")
        self.git("update-ref", "refs/heads/side", tip)
        self.assertIn("unclaimed", self.finish("--exempt", "internal", code=2))

    def test_open_and_closed_ancestor(self):
        self.commit()
        tip = self.commit()
        self.call("task", "review", "43", *self.approve[3:], *self.models, "--commit", tip)
        self.finish("--exempt", "no changes", "--dry-run")
        self.call("task", "close", "43", *self.closing[3:], "--notify-exempt", "internal", "--commit", tip)
        self.finish("--exempt", "no changes", "--dry-run")
        self.commit()
        self.assertIn("unclaimed", self.finish("--exempt", "no changes", code=2))

    def test_parent_claim_and_unrelated_branch(self):
        parent = self.root.parent / "parent"
        subprocess.run(["git", "init", "-q", "-b", "main", parent], check=True)
        (self.base / "config.toml").write_text(f'parent_repo="{parent}"')

        def git(*args):
            return subprocess.check_output(
                ["git", "-C", parent, "-c", "user.name=Test", "-c", "user.email=test@example.org", *args],
                text=True,
            ).strip()

        git("commit", "--allow-empty", "-qm", "first")
        git("commit", "--allow-empty", "-qm", "second")
        tip = git("rev-parse", "HEAD")
        self.call("task", "review", "43", *self.approve[3:], *self.models, "--commit", tip, code=2)
        self.assertIn("unclaimed", self.finish("--exempt", "no changes", code=2))
        self.call("task", "review", "43", *self.approve[3:], *self.models, "--subrepo-commit", "parent=" + tip)
        self.finish("--exempt", "no changes", "--dry-run")
        git("switch", "-qc", "side", "HEAD~")
        git("commit", "--allow-empty", "-qm", "outside")
        self.assertIn("unclaimed", self.finish("--exempt", "no changes", code=2))

    def test_unreadable_history(self):
        from unittest.mock import patch
        from agent_charter.engine import gates
        real = gates.git

        def fail_history(repo, *args, **kwargs):
            if "rev-list" in args:
                return subprocess.CompletedProcess(args, 128, "", "unreadable")
            return real(repo, *args, **kwargs)

        with patch.object(gates, "git", fail_history):
            self.assertIn("unreadable", self.finish("--exempt", "no changes", code=2))

    def test_wrong_repo_and_invalid_reviews(self):
        tip = self.commit()
        path = next((self.base / "runs").glob("*-item43.md"))
        fields, body = read(path)
        fields.update(review="pass", reviewer="qa", author_model="gpt-5", reviewer_model="gemini-4")
        for extra in (
            dict(reviewed_subrepo_commits="other=" + tip),
            dict(reviewed_sha=tip, review="reject"),
            dict(reviewed_sha=tip, reviewer_model="gpt-5"),
            dict(reviewed_sha=tip, model_exempt="legacy"),
            dict(reviewed_sha=tip, reviewer="bot"),
        ):
            save(path, fields | extra, body)
            self.assertIn("unclaimed", self.finish("--exempt", "no changes", code=2))
