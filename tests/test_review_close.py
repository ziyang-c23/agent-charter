import json
import fcntl
from datetime import datetime, timedelta
from unittest.mock import patch
from agent_charter.adapters import orca
from agent_charter.core import rules
from agent_charter.store.ledger import read, save, section

from _harness import LedgerTestCase


class TestReviewClose(LedgerTestCase):
    def test_review_models(self):
        path = self.team()
        self.open_run()
        review = ("task", "review", "42", "--by", "qa", "--verdict")
        models = ("--author-model", "gpt-5", "--reviewer-model", "o3-mini")
        for flag in ("--author-model", "--reviewer-model", "--model-exempt"):
            self.call(*review, "pass", flag, " ", code=2)
        self.call(*review, "pass", "--model-exempt", code=2)
        self.call(*review, "reject", "--finding", "S1:module:defect:fix error", *models, "--model-exempt", "limited access")
        fields, body = read(path)
        for key, value in (("author_model", "gpt-5"), ("reviewer_model", "o3-mini"),
                           ("model_exempt", "limited access")):
            self.assertEqual(fields[key], value)
            self.assertIn(f"{key}={value}", body)
        self.assertNotIn("same model", str(self.report(0, "--all-history")["warnings"]))
        self.call(*review, "pass", *models, code=2)
        self.call(*review, "pass", code=2)
        self.call(*review, "pass", *self.models)
        self.assertNotIn("model_exempt", read(path)[0])

    def test_missing_author_model(self):
        check = self.check_committed_models("--reviewer-model", "claude-opus-5-5")
        self.assertEqual(check["status"], "WARN")
        self.assertEqual(check["details"], ["item42 missing author_model"])

    def test_missing_reviewer_model(self):
        check = self.check_committed_models("--author-model", "gpt-5")
        self.assertEqual(check["status"], "WARN")
        self.assertEqual(check["details"], ["item42 missing reviewer_model"])

    def test_missing_both_models(self):
        check = self.check_committed_models()
        self.assertEqual(check["status"], "WARN")
        self.assertEqual(check["details"], ["item42 missing author_model, reviewer_model"])

    def test_committed_cross_family_review(self):
        check = self.check_committed_models("--author-model", "gpt-5", "--reviewer-model", "claude-opus-5-5", blocked=False)
        self.assertEqual(check["status"], "PASS")

    def test_committed_same_family_review(self):
        check = self.check_committed_models("--author-model", "gpt-5", "--reviewer-model", "o3-mini")
        self.assertEqual(check["status"], "WARN")
        self.assertEqual(check["details"], ["item42 same model family for author and reviewer"])

    def test_model_families(self):
        self.team()
        self.open_run()
        self.call(*self.approve, code=2)
        for author, reviewer in [("OpenAI/GPT-5", "o3-mini"), ("gemini-4", "gemini-4-neon"),
                                 ("claude-opus-5-5", "claude-sonnet-4"), ("unknown", "custom")]:
            self.call(*self.approve, "--author-model", author, "--reviewer-model", reviewer, code=2)

    def test_recorded_self_review(self):
        path = self.team()
        self.open_run()
        self.call("task", "review", "42", "--by", "bot", "--verdict", "pass", "--model-exempt", "reason", code=2)
        self.call("task", "review", "42", "--by", "qa", "--verdict", "pass", *self.models)
        path.write_text(path.read_text().replace("reviewer: qa", "reviewer: bot"))
        self.call("next", "--board")
        self.assertIn("self-review", str(self.report()["checks"]["R7"]["details"]))
        path.write_text(path.read_text().replace("review: pass", "review: pass\nmodel_exempt: allowed"))
        self.assertNotIn("self-review", str(self.report(0, "--all-history")["warnings"]))

    def test_model_exemption_keeps_sha_checks(self):
        path = self.team()
        self.open_run()
        sha = self.init_repo()
        today = str(datetime.now().date())
        self.call("task", "review", "42", "--by", "qa", "--verdict", "pass", "--commit", sha,
                  "--model-exempt", "limited access",code=2)
        self.call(*self.approve,*self.models,"--commit",sha)
        self.finish("--commit", sha, "--date", today)
        path.write_text(path.read_text().replace("reviewer: qa", "reviewer: bot"))
        self.call("next", "--board")
        self.assertIn("self-review",str(self.report(0, "--all-history")["warnings"]))
        path.write_text(path.read_text().replace("reviewed_sha:", "old_sha:"))
        self.assertIn("missing reviewed_sha", str(self.report(1, "--all-history")["warnings"]))

    def test_independent_review(self):
        path = self.team()
        for bot in ("bot", "unknown"):
            self.open_run("--reviewer", bot, code=2)
        self.open_run("--reviewer", "qa", "--require-review")
        self.finish(code=2)
        self.finish("--exempt", " ", code=2)
        for bot in ("bot", "unknown"):
            self.call("task", "review", "42", "--by", bot, "--verdict", "pass", code=2)
        self.call("task", "handoff", "42", "--to", "unknown", code=2)
        self.call("task", "handoff", "42", "--to", "qa", "--bot", "unknown", code=2)
        self.call("task", "handoff", "42", "--to", "qa", "--note", "please check")
        self.assertEqual(read(path)[0]["status"], "in_review")
        self.assertIn("please check", next((self.base/"journal"/"bot").glob("*.md")).read_text())
        self.call("task", "review", "42", "--by", "qa", "--verdict", "pass", *self.models)
        self.finish()
        self.assertEqual(read(path)[0]["review"], "pass")
        self.call("task", "handoff", "42", "--to", "qa", code=2)
        self.call("task", "review", "42", "--by", "qa", "--verdict", "reject", "--finding", "S1:module:defect:fix error", code=2)
        self.report()

    def test_rejection_and_exemption(self):
        path = self.team()
        self.open_run("--reviewer", "qa")
        for rounds, status in (("1", "active"), ("2", "blocked")):
            self.call("task", "handoff", "42", "--to", "qa")
            self.assertEqual(read(path)[0]["review"], "pending")
            self.call("task", "review", "42", "--by", "qa", "--verdict", "reject", "--finding", "S1:module:defect:fix error", "--note", "fix")
            fields, body = read(path)
            self.assertEqual((fields["reject_rounds"], fields["status"], fields["review"]), (rounds, status, "reject"))
            self.assertNotIn("assignee", fields)
            self.finish(code=2)
        for text in (body, (self.base/"BOARD.md").read_text(), next((self.base/"journal"/"qa").glob("*.md")).read_text()):
            self.assertIn("escalate", text)
        self.assertIn("blocked", str(self.report(0, "--all-history")["warnings"]))
        self.finish("--exempt", "approved exception")
        fields, body = read(path)
        self.assertEqual(fields["review"], "exempt")
        self.assertEqual(body.count("approved exception"), 2)
        self.report()

    def test_exclusive_resources(self):
        path = self.team()
        self.open_run("--branch", "feat/a", "--lock", "main, :8080,", "--lock", "main")
        self.assertEqual(read(path)[0]["locks"], "main,:8080")
        self.call("task", "handoff", "42", "--to", "qa", "--status", "blocked")
        for flag, resource in (("--branch", "feat/a"), ("--lock", ":8080")):
            error = self.open_run(flag, resource, ident="43", code=2)
            self.assertIn("item42", error)
            self.assertIn(resource, error)
        self.open_run(ident="43")
        self.call("task", "handoff", "43", "--to", "qa", "--lock", "free,main", code=2)
        other = path.with_name("2026-12-12-item43.md")
        other.write_text(other.read_text().replace("status: active", "status: active\nbranch: feat/a\nlocks: main"))
        details = str(self.report(1)["checks"]["R1"]["details"])
        for token in ("feat/a", "main", "item42", "item43"):
            self.assertIn(token, details)
        self.finish("--exempt", "read only")
        self.call("task", "handoff", "43", "--to", "qa", "--lock", "main", "--lock", ":8080")
        self.report()

    def test_collaboration_schema(self):
        path = self.team()
        self.start()
        original = path.read_text()
        for field in ("reviewer: bot", "reviewer: bad", "assignee: bad", "review: typo", "reject_rounds: -1",
                      "reject_rounds: 1.0", "locks: a,,b", "branch: bad branch", "commit: HEAD"):
            with self.subTest(field=field):
                path.write_text(original.replace("---\n", "---\n"+field+"\n", 1))
                self.assertEqual(self.report(1)["checks"]["R1"]["status"], "FAIL")

    def test_ignored_ledger(self):
        self.check_shared_ledger(False)

    def test_tracked_profiles_only(self):
        self.check_shared_ledger(True)

    def test_trunk_hygiene(self):
        self.init_repo()
        self.start()
        (self.root/"scratch").touch()
        self.git("add", ".charter")
        self.assertEqual(self.report()["checks"]["R6"]["status"], "PASS")
        (self.root/"tracked").write_text("dirty")
        self.assertEqual(self.report(1)["checks"]["R6"]["status"], "FAIL")
        self.git("add", "tracked")
        self.report(1)
        self.git("switch", "-qc", "feature")
        self.report()
        self.git("switch", "-qc", "master")
        self.report(1)
        self.finish("--exempt", "read only")
        self.report()

    def test_review_sha(self):
        path = self.team()
        self.start()
        sha = self.init_repo()
        args = ("task", "review", "42", "--by", "qa", "--verdict", "pass", "--commit")
        for bad in ("HEAD", "abcdef", "not-a-sha"):
            self.call(*args, bad, code=2)
        for bad in (sha[:7], sha[:39], sha + "a"*24):
            self.call(*args, bad, *self.models, code=2)
        self.call(*args, sha.upper(), *self.models)
        self.assertEqual(read(path)[0]["reviewed_sha"], sha)
        self.assertNotIn("WARN", self.finish("--commit", sha.upper()))
        self.assertEqual(read(path)[0]["commit"], sha)
        self.assertTrue(rules.review_matches(sha, sha.upper()))
        self.assertFalse(rules.review_matches(sha, sha[:7]))
        self.assertFalse(rules.review_matches(sha, sha[:6]))

    def test_review_sha_mismatch(self):
        path = self.team()
        self.start()
        sha = self.init_repo()
        other = ("b" if sha[0] == "a" else "a") + sha[1:]
        self.call("task", "review", "42", "--by", "qa", "--verdict", "pass", "--commit", other, *self.models, code=2)
        self.call(*self.approve, *self.models, "--commit", sha)
        fields, body = read(path)
        save(path, dict(fields, reviewed_sha=other), body)
        before = self.snapshot()
        strict = self.finish("--commit", sha, code=2)
        self.assertEqual(self.snapshot(), before)
        default = self.finish("--commit", sha, code=2)
        self.assertEqual(self.snapshot(), before)
        self.assertIn("ERROR", strict)
        for output in (strict, default):
            for part in ("reviewed_sha", other, "--commit", sha[:8], "git range-diff"):
                self.assertIn(part, output)
        rejected = self.finish("--commit", sha, "--exempt", "approved exception", code=2)
        self.assertIn("exemption cannot replace reviewed fingerprints", rejected)
        self.assertEqual(self.snapshot(), before)
        self.call(*self.approve, "--commit", sha, *self.models)
        self.finish("--commit", sha)
        self.assertEqual(read(path)[0]["commit"], sha)

    def test_code_review_required(self):
        path = self.team()
        self.start()
        sha = self.init_repo()
        self.assertIn("independent", self.finish("--commit", sha, code=2))
        self.finish("--commit", sha, "--exempt", " ", code=2)
        review = ("task", "review", "42", "--by", "qa", "--verdict")
        self.call(*review, "reject", "--finding", "S1:module:defect:fix error", "--commit", sha)
        self.finish("--commit", sha, code=2)
        self.call(*review, "pass", *self.models)
        self.assertNotIn("reviewed_sha", read(path)[0])
        self.assertIn("reviewed_sha", self.finish("--commit", sha, code=2))
        self.call(*review, "pass", "--commit", sha.upper(), "--author-model", "gpt-5", "--reviewer-model", "claude-opus-5-5")
        self.finish("--commit", sha[:6], code=2)
        self.finish("--commit", sha[:7], code=2)
        self.finish("--commit", sha)

    def test_recent_review_audit(self):
        path = self.team()
        self.start()
        sha = self.init_repo()
        today = datetime.now().date()
        self.finish("--commit", sha, "--exempt", "approved", "--date", str(today))
        self.assertFalse(self.report(0, "--all-history")["warnings"])
        original = path.read_text()
        path.write_text(original.replace("- Exempt: approved", "- Exempt: "))
        self.assertIn("missing reviewed_sha", str(self.report(0, "--all-history")["warnings"]))
        for days, reviewed, warning in [(0, "", "missing"), (6, "abcdef0123456789", "differs"),
                                         (8, "", None), (0, sha[:7].upper(), "differs")]:
            fields = ("review: pass\nreviewer: qa\nauthor_model: gpt-5\n"
                      "reviewer_model: claude-opus-5-5\nreviewed_sha: " + reviewed)
            path.write_text(original.replace("review: exempt", fields)
                            .replace(f'closed_at: "{today}"', f'closed_at: "{today - timedelta(days=days)}"'))
            self.call("next", "--board")
            mismatch = int(reviewed.lower() != sha)  # No cutover configured: W4 remains strict.
            warnings = self.report(mismatch, "--all-history")["warnings"]
            if warning:
                for part in ("item42", "reviewed_sha", warning):
                    self.assertIn(part, str(warnings))
                historical = False
                self.assertEqual("WARN" in self.call("check",code=mismatch), not historical)
            else:
                self.assertFalse(warnings)

    def test_real_commit(self):
        self.start()
        before = self.snapshot()
        self.finish("--commit", "deadbeef", code=2)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.report()["checks"]["R6"]["status"], "SKIP")
        sha = self.init_repo()
        for bad in ("f"*40, "HEAD", self.git("rev-parse", "HEAD^{tree}")):
            self.finish("--commit", bad, code=2)
            self.assertEqual(self.snapshot(), before)
        self.assertNotIn("WARN", self.finish("--commit", sha, "--exempt", "approved"))
        path = next((self.base/"runs").iterdir())
        fields, body = read(path)
        self.assertEqual(fields["commit"], sha)
        self.assertEqual(body.count(sha), 2)
        self.report()
        path.write_text(path.read_text().replace(sha, "f"*40))
        self.assertEqual(self.report(1)["checks"]["R6"]["status"], "FAIL")

    def test_combined_fingerprints(self):
        path = self.team()
        self.open_run()
        sha = self.init_repo()
        for bad in ("a"*63, "g"*64):
            self.call(*self.approve, "--artifact-sha256", bad, code=2)
            self.finish("--artifact-sha256", bad, "--exempt", "read only", code=2)
        self.call(*self.approve, "--artifact-sha256", self.digest, "--commit", sha, *self.models)
        self.call(*self.approve, *self.models)
        self.assertFalse({"reviewed_sha", "reviewed_artifact_sha256"} & read(path)[0].keys())
        self.call(*self.approve, *self.models, "--commit", sha, "--artifact-sha256", " SHA256:"+self.digest.upper()+" ")
        self.assertIn("differs", self.finish("--artifact-sha256", "b"*64, code=2))
        self.finish("--commit", sha, "--artifact-sha256", "sha256:"+self.digest, "--date", str(datetime.now().date()))
        fields, body = read(path)
        self.assertEqual(fields["reviewed_artifact_sha256"], self.digest)
        self.assertEqual(fields["artifact_sha256"], self.digest)
        self.assertIn("reviewed_artifact_sha256="+self.digest[:12], section(body, "Log"))
        for name in ("Result", "Log"):
            self.assertIn("sha256:"+self.digest, section(body, name))
        self.assertEqual(self.report()["checks"]["R7"]["status"], "PASS")
        fields["artifact_sha256"] = "b"*64
        del fields["author_model"]
        save(path, fields, body)
        warnings = str(self.report(1, "--all-history")["warnings"])
        self.assertIn("reviewed_artifact_sha256", warnings)
        self.assertIn("missing author_model", warnings)

    def test_artifact_model_gate(self):
        path = self.team()
        self.open_run()
        args = ("--artifact-sha256", self.digest)
        self.call(*self.approve, *args, "--author-model", "o1", code=2)
        self.assertIn("missing author_model/reviewer_model", self.finish(*args, code=2))
        self.call(*self.approve, *args, "--model-exempt", "external audit",code=2)
        self.call(*self.approve,*args,*self.models)
        self.finish(*args, "--date", str(datetime.now().date()))
        fields, body = read(path)
        fields["artifact_sha256"] = "f"*64
        save(path, fields, body)
        self.assertIn("differs", str(self.report(1, "--all-history")["warnings"]))

    def test_r1_author_and_digest(self):
        path = self.team()
        self.open_run()
        original, body = read(path)
        for key, value in (("author", "other"), ("artifact_sha256", self.digest),
                           ("reviewed_artifact_sha256", self.digest.upper())):
            save(path, {**original, key: value}, body)
            self.assertEqual(self.report(1)["checks"]["R1"]["status"], "FAIL")

    def test_notify_rollback(self):
        self.start()
        before = self.snapshot()
        args = (*self.closing, "--exempt", "只读审计无代码改动")
        self.assertIn("receipt required", self.call(*args, code=2))
        self.assertIn("mutually exclusive", self.call(*args, "--notify-receipt", self.receipt,
                                                       "--notify-exempt", "内部子单", code=2))
        secret = "xox" + "b-1234567890-abcdef"
        for value in ("", "om_12345678", "lark:123", "lark:todo", "lark:none", "lark:om_xxx", "lark:om_000000",
                      "lark:om_test_fake", "LARK:om_12345678", "lark:om_abc def", "slack:"+secret,
                      "lark:aaaaaa", "lark:om_pending", "lark:om_123456\n"):
            self.assertNotIn(secret, self.call(*args, "--notify-receipt", value, code=2))
        for reason in ("无", "ok", "todo", "xxxx", "免免免免", "a b c", secret):
            self.assertNotIn(secret, self.call(*args, "--notify-exempt", reason, code=2))
            self.assertNotIn(secret, self.finish("--exempt", reason, code=2))
        self.assertIn("independent", self.finish(code=2))
        self.assertEqual(before, self.snapshot())
        self.call(*args, "--notify-exempt", "内部子单，主单统一通知")
        fields, body = read(next((self.base/"runs").iterdir()))
        self.assertNotIn("notified_at", fields)
        self.assertNotIn("notify_receipt", fields)
        self.assertIn("- Notify-Exempt: 内部子单，主单统一通知", body)

    def test_receipt_records(self):
        self.start()
        self.call(*self.closing, "--exempt", "只读审计无代码改动", "--notify-receipt", self.receipt)
        fields, body = read(next((self.base/"runs").iterdir()))
        self.assertEqual(fields["notify_receipt"], self.receipt)
        self.assertIsNotNone(datetime.fromisoformat(fields["notified_at"]).tzinfo)
        self.assertIn(f"- Notify: {self.receipt} ({fields['notified_at']})", section(body, "Result"))
        for text in (section(body, "Log"), next((self.base/"journal").rglob("*.md")).read_text()):
            self.assertIn(" · Notify: "+self.receipt, text)
        self.assertEqual(self.report()["checks"]["R10"]["status"], "PASS")

    def test_preflight_read_only(self):
        self.team()
        self.open_run()
        before = self.snapshot()
        with patch("fcntl.flock") as lock:
            report = json.loads(self.call("task", "close", "42", "--dry-run", "--json", "--artifact-sha256", self.digest, code=1))
        self.assertEqual(lock.call_args.args[1], fcntl.LOCK_SH | fcntl.LOCK_NB)
        self.assertEqual(set(report), {"preflightOk", "readOnly", "authorized", "pending", "readyToClose", "integration", "ok", "source", "blocking", "warnings", "checks",
                                       "readyExceptNotify", "schemaVersion", "reviewedFingerprints"})
        self.assertFalse(report["ok"])
        self.assertEqual(set(report["blocking"]), {"review", "cross_family", "fingerprint", "notify"})
        self.assertEqual(report["checks"]["summary_evidence"]["status"], "PENDING")
        self.assertEqual(before, self.snapshot())
        self.call("task", "close", "42", "--dry-run", "--root", str(self.root/"missing"), code=2)
        self.call("task", "close", "404", "--dry-run", code=1)

    def test_preflight_advisories(self):
        self.init_repo()
        self.git("worktree", "add", "-q", "-b", "wip/item42-demo", str(self.root/"linked"))
        (self.root/"tracked").write_text("dirty")
        self.team()
        self.call("team", "set", "qa", "--model", "gpt-5")
        self.open_run()
        self.call(*self.approve, *self.models)
        args = ("task", "close", "42", "--notify-exempt", "内部子单")
        before = self.snapshot()
        data = json.loads(self.call(*args, "--dry-run", "--json"))
        self.assertTrue(data["ok"])
        self.assertEqual(data["checks"]["workspace_hygiene"]["status"], "WARN")
        for part in ("MEMBERS.md", "linked", "tracked changes"):
            self.assertIn(part, str(data["warnings"]))
        self.call(*args, "--dry-run", "--summary", " ", code=1)
        self.call(*args, code=2)
        self.assertEqual(before, self.snapshot())

    def test_cancel_sync_with_author(self):
        path = self.team()
        self.sync_item("--owner", "bot", "--author", "qa", "--reviewer", "bot", "--require-review")
        with patch.object(orca, "fetch") as fetch:
            self.call("task", "sync", "orca", "42", "--author", "qa", code=2)
            fetch.assert_not_called()
        before = self.snapshot()
        self.sync_item(status="canceled", cursor="e3")
        self.assertEqual(before, self.snapshot())
        fields, body = read(path)
        self.assertEqual(fields["author"], "qa")
        self.assertEqual(fields["status"], "blocked")
        self.assertNotIn("notify_exempt", fields)
        self.assertNotIn("- Exempt:", body)
        checks = self.report(0, "--rules", "R1,R7,R10")["checks"]
        self.assertEqual(checks["R7"]["status"], "WARN")
        self.assertIn("item42 blocked", str(checks["R7"]))
        for rule in ("R1", "R10"):
            self.assertEqual(checks[rule]["status"], "PASS")

    def test_open_reviews_preserve_all_terminal_updates(self):
        path = self.team()
        self.sync_item("--owner", "bot", "--reviewer", "qa", status="in_progress")

        def verify(status):
            fields = read(path)[0]
            self.assertEqual(fields["status"], status)
            before = self.snapshot()
            for state in ("done", "cancelled", "canceled"):
                remote = dict(number=42, status=state)
                with patch.object(orca, "lookup", return_value=dict(item=remote)), patch.object(
                        orca, "fetch", return_value=dict(remote_status=state, cursor="e3")):
                    for flags in ((), ("--touch",), ("--watchdog", fields["updated_at"])):
                        with self.subTest(status=status, remote=state, flags=flags):
                            result = json.loads(self.call("task", "sync", "orca", "42", *flags))
                            self.assertEqual(result, dict(action="remote_closed_ledger_open", item="item42",
                                root=str(self.root), status=status, remote_status=state))
                            self.assertEqual(before, self.snapshot())

        verify("active")
        self.sync_item(status="waiting", cursor="e3")
        verify("blocked")
        for _ in range(2):
            self.call("task", "handoff", "42", "--to", "qa")
            verify("in_review")
            self.call("task", "review", "42", "--by", "qa", "--verdict", "reject", "--finding", "S1:module:defect:fix error", "--note", "fix")
        verify("blocked")
        fields = read(path)[0]
        self.assertEqual((fields["review"], fields["reject_rounds"]), ("reject", "2"))

    def test_r10_history_and_tampering(self):
        self.start()
        path = next((self.base/"runs").iterdir())
        fields, body = read(path)
        save(path, dict(fields, notify_exempt="内部子单"), body)
        self.assertEqual(self.report(1)["checks"]["R10"]["status"], "FAIL")
        save(path, fields, body)
        self.call(*self.closing, "--exempt", "read only", "--notify-receipt", self.receipt, "--date", "2026-12-15")
        fields, body = read(path)
        stamp = fields.pop("notified_at")
        receipt = fields.pop("notify_receipt")
        save(path, fields, body)
        self.assertEqual(self.report(1)["checks"]["R10"]["status"], "FAIL")
        valid = dict(notify_receipt=receipt, notified_at=stamp)
        for changes, text in [
            (dict(closed_at="2026-12-16"), body), (dict(notified_at=stamp), body),
            (dict(valid, notify_receipt="lark:om_000000"), body), (dict(notify_receipt=receipt), body),
            (dict(valid, notified_at="2026-12-15T10:00:00"), body), (valid, body.replace("- Notify:", "- Other:")),
            (dict(valid, notify_exempt="内部子单"), body), (dict(notify_exempt="内部子单", notified_at=stamp), body),
            (dict(notify_exempt="内部子单"), body), (dict(notify_exempt="todo"), body.replace("- Notify:", "- Notify-Exempt:")),
        ]:
            save(path, {**fields, **changes}, text)
            self.assertEqual(self.report(1)["checks"]["R10"]["status"], "FAIL", changes)

    def test_late_author_does_not_reuse_owner_model(self):
        self.team()
        self.add("dev", "--model", "gemini-4-pro")
        self.call("team", "set", "bot", "--model", "gpt-5")
        self.call("team", "set", "qa", "--model", "gemini-4")
        self.open_run()
        self.call(*self.approve,*self.models)
        self.assertIn("independent", self.finish("--author", "dev", code=2))
        self.call("task", "handoff", "42", "--to", "dev", "--author", "dev")
        self.finish(code=2)

    def test_handoff_effective_author_model(self):
        self.add("dev", "--model", "gpt-5")
        self.add("lead", "--model", "gemini-4-pro")
        self.add("qa", "--model", "gemini-4")
        artifact = ("--artifact-sha256", "a" * 64)
        for ident, initial, flags, changed in (
            ("1", (), ("--author", "lead", "--take-owner"), True),
            ("2", (), ("--take-owner",), True),
            ("3", (), ("--author", "lead"), True),
            ("4", (), (), False),
            ("5", ("--author", "dev"), ("--take-owner",), False),
            ("6", (), ("--author", "dev", "--take-owner"), False),
        ):
            with self.subTest(initial=initial, flags=flags):
                self.call("team", "set", "dev", "--model", "gpt-5")
                self.call("task", "start", ident, "--title", "artifact", "--owner", "dev", *initial)
                self.call("task", "review", ident, "--by", "qa", "--verdict", "pass", *artifact, *self.models)
                # An unchanged author retains the model snapshot even after roster drift.
                self.call("team", "set", "dev", "--model", "gemini-new")
                self.call("task", "handoff", ident, "--to", "lead", *flags)
                fields, _ = read(self.base/"runs"/f"2026-12-12-item{ident}.md")
                self.assertEqual(fields["owner"], "lead" if "--take-owner" in flags else "dev")
                options = initial + flags
                expected = options[options.index("--author") + 1] if "--author" in options else None
                self.assertEqual(fields.get("author"), expected)
                close = ("task", "close", ident, *artifact, "--notify-exempt", "internal task")
                preview = json.loads(self.call(*close, "--dry-run", "--json", code=int(changed)))
                self.assertEqual(preview["blocking"], ["review","fingerprint"] if changed else [])
                self.assertEqual(fields["author_model"], "gpt-6.3-astra")
                result = self.call(*close, "--summary", "done", "--evidence", "tests", code=2 if changed else 0)
                if changed:
                    self.assertIn("independent", result)

    def test_handoff_to_undeclared_model(self):
        path = self.team()
        self.add("next", "--engine", "codex", "--model", "default")
        self.call("team", "set", "bot", "--model", "gpt-5")
        self.call("team", "set", "qa", "--model", "gemini-4-pro")
        self.open_run()
        artifact = ("--artifact-sha256", self.digest)
        self.call(*self.approve, *artifact,*self.models)
        self.call("task", "handoff", "42", "--to", "next", "--take-owner")
        fields, _ = read(path)
        self.assertNotIn("roster_models",fields)
        self.assertEqual(fields["review"],"pending")
        self.assertIn("independent",self.finish(*artifact,code=2))

    def test_handoff_preserves_explicit_model(self):
        path = self.team()
        self.add("next", "--model", "gemini-4-pro")
        self.open_run()
        self.call(*self.approve, *self.models)
        self.call("task", "handoff", "42", "--to", "next", "--take-owner")
        self.assertEqual(read(path)[0]["author_model"], "gpt-6.3-astra")

    def test_invalid_receipt_date_separator(self):
        self.start()
        self.call(*self.closing, "--exempt", "read only", "--notify-receipt", self.receipt)
        path = next((self.base/"runs").iterdir())
        fields, body = read(path)
        fields["notified_at"] = "2026-12-15X11:30:45+08:00"
        save(path, fields, body)
        self.assertEqual(self.report(1)["checks"]["R10"]["status"], "FAIL")

    def test_preflight_fingerprint_and_close_json(self):
        self.team()
        self.open_run()
        sha = self.init_repo()
        self.call(*self.approve, *self.models, "--commit", sha)
        args = ("--json", "--notify-receipt", self.receipt)
        check = ("task", "close", "42", "--dry-run", *args)
        for commit in ("deadbeef", sha[:6]):
            report = json.loads(self.call(*check, "--commit", commit, code=1))
            self.assertEqual(report["blocking"], ["fingerprint"])
        self.assertTrue(json.loads(self.call(*check, "--commit", sha))["ok"])
        self.assertTrue(json.loads(self.call(*self.closing, *args, "--commit", sha))["ok"])
        self.assertIn("run_open", json.loads(self.call(*check, code=1))["blocking"])

    def test_invalid_artifact_exemption(self):
        path = self.team()
        self.open_run()
        self.finish("--artifact-sha256", self.digest, "--date", str(datetime.now().date()),
                    "--exempt", "authorized exception")
        self.assertEqual(self.report()["checks"]["R7"]["status"], "PASS")
        path.write_text(path.read_text().replace("- Exempt: authorized exception", "- Exempt: todo"))
        self.assertIn("reviewed_artifact_sha256", str(self.report(0, "--all-history")["warnings"]))

    def test_cancellation_preserves_rejected_review(self):
        path = self.team()
        self.open_run("--reviewer", "qa")
        self.call("task", "review", "42", "--by", "qa", "--verdict", "reject", "--finding", "S1:module:defect:fix error",
                  "--author-model", "gpt-5", "--reviewer-model", "o3-mini")
        previous = self.report(0, "--rules", "R7")["checks"]["R7"]
        before = self.snapshot()
        with patch.object(orca, "fetch", return_value=dict(remote_status="cancelled")):
            result = json.loads(self.call("task", "sync", "orca", "42"))
        self.assertEqual(result, dict(action="remote_closed_ledger_open", remote_status="cancelled",
                                      status="active", item="item42", root=str(self.root)))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(read(path)[0]["review"], "reject")
        self.assertEqual(self.report(0, "--rules", "R7")["checks"]["R7"], previous)

    def test_receipt_exemption_after_cutoff(self):
        self.start()
        self.finish("--exempt", "只读审计", "--date", "2026-12-16")
        self.assertEqual(self.report()["checks"]["R10"]["status"], "PASS")
        path = next((self.base/"runs").iterdir())
        path.write_text(path.read_text().replace("- Notify-Exempt: internal task", "- Notify-Exempt:  "))
        self.assertEqual(self.report(1)["checks"]["R10"]["status"], "FAIL")

    def test_parallel_reviews_survive_later_merges(self):
        self.team()
        start = self.init_repo()
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.org")
        heads = {}
        for item in ("42", "43"):
            self.open_run(ident=item)
            self.git("switch", "-qc", "topic" + item, start)
            self.git("commit", "--allow-empty", "-qm", "change " + item)
            heads[item] = self.git("rev-parse", "HEAD")
            self.call("task", "review", item, "--by", "qa", "--verdict", "pass", *self.models,
                      "--commit", heads[item], "--note", "[advisory] add examples")
        self.git("switch", "-q", "main")
        self.finish("--match-reviewed", code=2)
        self.finish("--commit", heads["42"], code=2)
        self.git("merge", "--ff-only", heads["42"])
        self.git("merge", "--no-ff", "--no-edit", heads["43"])
        for item, sha in heads.items():
            self.call("git", "verify-merge", item, "--commit", sha)
            for other in (sha[:10], self.git("rev-parse", "main"), start):
                self.call("git", "verify-merge", item, "--commit", other, code=2)
            self.call("task", "close", item, "--match-reviewed", "--notify-exempt", "internal task",
                      "--summary", "done", "--evidence", "tests")
            self.call("git", "verify-merge", item, "--commit", sha, code=2)
        self.assertEqual(self.report()["checks"]["R6"]["status"], "PASS")
        self.git("switch", "-q", "topic42")
        self.git("branch", "-f", "main", heads["42"])
        self.assertIn("item43", str(self.report(1)["checks"]["R6"]["details"]))

    def test_verify_merge_requires_exact_independent_pass(self):
        path = self.team()
        self.open_run()
        sha = self.init_repo()
        self.call(*self.approve, *self.models, "--commit", sha)
        fields, body = read(path)
        for change in (dict(reviewed_sha=sha[:8]), dict(review="reject"), dict(reviewer="bot"),
                       dict(reviewer_model="gpt-5"), dict(status="blocked"), dict(model_exempt="legacy")):
            save(path, dict(fields, **change), body)
            self.call("git", "verify-merge", "42", "--commit", sha, code=2)
