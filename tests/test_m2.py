"""Offline command-to-ledger coverage for the consolidated command surface."""
import argparse
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from _harness import LedgerTestCase, read, save
from agent_charter.cli import parser



class Capabilities(LedgerTestCase):
    verify = ("task", "verify", "42", "--json")
    reject = ("task", "review", "42", "--by", "qa", "--verdict", "reject")
    policy = """[verify]
commands = ["printf first > $TMPDIR/marker", "cat $TMPDIR/marker"]
"""

    def project(self, config=None, kind="code"):
        self.path = self.team()
        (self.root / ".gitignore").write_text(".charter/\n.DS_Store\n")
        self.config = self.root / "charter.repo.toml"
        self.config.write_text(self.policy if config is None else config)
        self.sha = self.init_repo()
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.org")
        self.open_run("--kind", kind)
        self.git("switch", "-qc", "feature")

    def change(self, path="src/code.py", body="x = 1\n"):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
        self.git("add", path)
        self.git("commit", "-qm", "implement tracked feature")
        self.sha = self.git("rev-parse", "HEAD")
        return target

    def approve_commit(self, *extra, code=0):
        return self.call(*self.approve, *self.models, "--commit", self.sha, *extra, code=code)

    def show(self):
        return json.loads(self.call("task", "show", "42", "--json"))

    def merge(self, *flags, code=0):
        with patch("pathlib.Path.cwd", return_value=self.root):
            return self.call("git", "merge", "--branch", "feature", "--item", "42", *flags, code=code)

    def test_seven_domains_only(self):
        cli = parser()
        names = next(a.choices for a in cli._actions if isinstance(a, argparse._SubParsersAction))
        self.assertEqual(set(names), set("task next decide team check git setup".split()))
        self.assertIn("40 hex digits", self.call("task", "review", "--help"))
        self.call("git", "merge", "--item", "42", "--typo", code=2)
        for old in ("ops", "board", "start", "schedule", "review"):
            self.call(old, code=2)

    def test_next_uses_workspace_policy(self):
        self.team()
        (self.base / "config.toml").write_text('[check.allowed_members]\nproject=["qa"]\n')
        actions = json.loads(self.call("next", "--json"))["actions"]
        self.assertIn("audit_W5", [row["action"] for row in actions])

    def test_verified_merge_close_and_linked_checkout(self):
        self.project()
        self.change()
        self.approve_commit(code=2)
        self.git("switch", "-q", "main")
        linked = self.root.parent / "linked"
        self.git("worktree", "add", "-q", str(linked), "feature")
        receipt = json.loads(self.call(*self.verify, root=linked))
        self.assertEqual(receipt["commit_sha"], self.sha)
        self.assertEqual(receipt["tree_sha"], self.git("rev-parse", "feature^{tree}"))
        self.assertEqual(receipt["commands"][1]["output_sha256"], hashlib.sha256(b"first").hexdigest())
        self.assertEqual([r["exit_code"] for r in receipt["commands"]], [0, 0])
        self.assertIn(receipt["digest"], self.approve_commit())
        self.assertEqual(self.show()["diff_paths"], ["src/code.py"])
        self.git("worktree", "remove", str(linked))
        self.merge("--dry-run")
        self.merge()
        self.finish("--match-reviewed")

    def test_dirty_failed_or_moving_verification(self):
        for script in ("exit 8", "echo dirty > tracked", "git commit --allow-empty -qm moved"):
            if not hasattr(self, "config"):
                self.project()
            self.change(self.config.name, "verify = " + json.dumps([script]))
            before = self.snapshot()
            failed = json.loads(self.call(*self.verify, code=1))
            self.assertEqual(failed["commands"][0]["exit_code"], 8 if script.startswith("exit") else 0)
            self.assertEqual(self.snapshot(), before)
            self.git("restore", "tracked")
        self.config.write_text('verify=["touch bypass"]')
        self.call(*self.verify, code=1)
        self.assertFalse((self.root / "bypass").exists())
        self.git("add", self.config.name)
        self.call(*self.verify, code=1)
        self.git("restore", "--staged", self.config.name)
        self.git("restore", self.config.name)
        self.git("update-index", "--assume-unchanged", "tracked")
        (self.root / "tracked").write_text("concealed")
        self.assertIn("visible", self.call(*self.verify, code=1))
        self.git("update-index", "--no-assume-unchanged", "tracked")
        self.git("restore", "tracked")
        (self.root / "untracked").touch()
        self.call(*self.verify, code=1)

    def test_receipt_tampering_and_exemptions(self):
        self.project()
        self.change()
        receipt = json.loads(self.call(*self.verify))
        self.approve_commit()
        self.git("switch", "-q", "main")
        fields, body = read(self.path)
        key = "verify_receipt_" + receipt["receipt_id"]
        for change in ({key: json.dumps(dict(receipt, digest="a"*64))},
                       {key: json.dumps(dict(receipt, commands=[]))},
                       {"verify_exempt": "forged"}, {"reviewed_tree_sha": "a"*40}, {"reviewed_receipt_id": "bogus"}):
            save(self.path, dict(fields, **change), body)
            failure = self.merge("--dry-run", code=1)
            self.assertRegex(failure, "verification receipt|verification exemption|reviewed tree")
            if key in change:
                self.approve_commit(code=2)
        save(self.path, fields, body)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.merge()
        save(self.path, dict(fields, **{key: "{}"}), body)
        preview = json.loads(self.finish("--dry-run", "--json", "--match-reviewed", code=1))
        self.assertIn("verification", preview["blocking"])
        self.finish("--match-reviewed", code=2)
        self.finish("--match-reviewed", "--verify-exempt", " ", code=2)
        self.finish("--match-reviewed", "--verify-exempt", "approved recovery", code=2)
        self.assertNotIn("approved recovery", read(self.path).body)

    def test_receipt_cannot_cover_another_source_or_be_overwritten(self):
        self.project()
        first = json.loads(self.call(*self.verify))
        self.change()
        self.approve_commit(code=2)
        second = json.loads(self.call(*self.verify))
        self.assertNotEqual(first["receipt_id"], second["receipt_id"])
        self.assertEqual(self.show()["verify_receipt_" + first["receipt_id"]], first)
        self.approve_commit()
        self.git("switch", "-q", "main")
        fields, body = read(self.path)
        fields.pop("reviewed_receipt_id")
        save(self.path, fields, body)
        self.merge("--verify-exempt", "emergency recovery")
        self.assertIn("emergency recovery", read(self.path).body)

    def test_review_exception_and_legacy_task(self):
        self.project()
        self.change()
        self.approve_commit("--verify-exempt", " ", code=2)
        self.approve_commit("--verify-exempt", "offline exception")
        self.assertEqual(self.show()["verify_exempt"], "offline exception")
        self.open_run(ident="43")
        self.call("task", "review", "43", "--by", "qa", "--verdict", "pass", *self.models, "--commit", self.sha, code=2)

    def test_no_commands_or_noncode(self):
        self.project("", "code")
        self.call(*self.verify, code=1)
        self.approve_commit()
        self.change(self.config.name, self.policy)
        self.open_run("--kind", "doc", ident="43")
        self.call("task", "review", "43", "--by", "qa", "--verdict", "pass", *self.models, "--commit", self.sha, code=2)

    def test_findings_and_escalation(self):
        self.team()
        self.start()
        for flags in ([], ["--finding", "S3:file:suggestion:rename"], ["--finding", "S1: :defect:fix"],
                      ["--finding", "S2:x:invalid:fix"], ["--finding", "S2:x:boundary: "],
                      ["--finding", "S4:x:defect:repair"]):
            self.call(*self.reject, *flags, code=2)
        self.call(*self.reject, "--finding", "S2:src/file:4:boundary:use public entry")
        self.assertEqual(self.show()["findings"][0]["location"], "src/file:4")
        self.call("task", "handoff", "42", "--to", "qa")
        self.call(*self.reject, "--finding", "S1:file:suggestion:repair risk")
        self.assertEqual(self.show()["status"], "blocked")

    def test_followups_json(self):
        self.project("")
        path = self.root / "findings.json"
        finding = dict(severity="S3", location="src", kind="suggestion", remedy="clarify")
        for bad in (finding, [{}], [dict(finding, remedy=False)]):
            path.write_text(json.dumps(bad))
            self.approve_commit("--findings-file", str(path), code=2)
        path.write_text(json.dumps([finding]))
        self.approve_commit("--findings-file", str(path))
        self.assertEqual(self.show()["followups"], [finding])

    def test_capabilities_and_research(self):
        self.project('[roles.writer]\nmembers=["bot"]\nwritable_paths=["src/**"]\n'
                     '[roles.reviewer]\nmembers=["qa"]\nreview_only_paths=["src/*.py"]\n'
                     '[policy.kind.research]\nmin_model_families=3\n')
        self.change()
        self.approve_commit()
        self.change("src/private.txt")
        self.assertIn("review_only_paths", self.approve_commit(code=2))
        self.change("outside.txt")
        self.config.write_text('[roles.writer]\nmembers=["bot"]\nwritable_paths=["src/**"]\n')
        self.assertIn("writable_paths", self.approve_commit(code=2))
        self.config.write_text('[roles.reviewer]\nmembers=["qa"]\ncan_review_code=false\n')
        self.approve_commit(code=2)
        self.git("restore", self.config.name)
        self.open_run("--kind", "research", "--research-model", "gpt-5", ident="43")
        self.report(1, "--rules", "W2")

    def test_local_and_staged_invariants(self):
        self.project('''[invariants]
import_boundaries = [{paths=["src/core/**"], forbid=["core.ops"]}]
forbid_patterns = [{glob="src/**", pattern="retired_token"}]
check_doc_links = true
''')
        self.call("check", "--hygiene")
        target = self.change("src/core/inner/file.py", "def f():\n    from .. import ops\n# retired_token")
        doc = self.change("guide.md", "[help](missing.md)\n[section](#unknown)")
        errors = self.call("check", "--hygiene", "--json", code=1)
        for message in ("forbidden import", "forbidden pattern", "broken local link"):
            self.assertIn(message, errors)
        target.write_text("import sys")
        doc.write_text("# Working\n[section](#working)")
        self.call("check", "--hygiene")
        git = ("git", "check", "--repo", str(self.root), "--json")
        self.assertIn("forbidden import", self.call(*git, code=1))
        self.git("add", ".")
        self.call(*git)
        self.assertIn("broken local link", self.call(*git, "--range", "main..HEAD", code=1))
        self.config.write_text('[invariants]\nforbid_patterns=[{glob="*",pattern="["}]')
        self.call("check", "--hygiene", code=1)

    def test_trailers_harvest_and_prior_boost(self):
        self.project('[invariants]\nforbid_patterns=[{glob="src/**",pattern="legacy"}]')
        self.add("boss")
        self.decide("unrelated", title="Context context")
        self.decide("prior")
        self.call("decide", "add", "--slug", "paths", "--title", "Read me", "--why", "reason",
                  "--conclusion", "done", "--paths", "src/**")
        (self.root / "src").mkdir()
        (self.root / "src/mod.py").touch()
        self.git("add", "src")
        self.call("git", "commit", "--item", "42", "--decision", "prior", "-m", "Record module rationale")
        message = self.git("log", "-1", "--format=%B")
        self.assertIn("Charter-Task: item42", message)
        self.assertIn("Charter-Decision: prior", message)
        index = json.loads(self.call("decide", "harvest", "--json"))
        self.assertEqual(index["prior"][0]["commit"], self.git("rev-parse", "HEAD"))
        brief = json.loads(self.call("next", "--brief", "context", "--json"))
        self.assertEqual({r["slug"] for r in brief["priors"]["results"][:2]}, {"paths", "prior"})
        self.assertEqual(brief["invariants"][0]["value"], "legacy")
        self.assertEqual(json.loads(self.call("decide", "list", "--json"))["total_scanned"], 3)
        self.call("git", "commit", "--item", "42", "-m", "Bad\nCharter-Task: item5", code=1)

    def test_hygiene_scan_checks_discovered_repositories(self):
        self.project('[invariants]\nforbid_patterns=[{glob="src/**",pattern="retired_token"}]\n')
        other = self.root.parent / "clean"
        other.mkdir()
        self.call("setup", "init", root=other)
        flags = ("check", "--hygiene", "--scan-dir", str(other.parent), "--json")
        self.assertTrue(json.loads(self.call(*flags, root=other))["ok"])
        self.change("src/a.py", "# retired_token")
        report = json.loads(self.call(*flags, root=other, code=1))
        self.assertFalse(report["ok"])
        self.assertEqual(report["issues"], [f"{self.root}: src/a.py:1 forbidden pattern"])

    def test_review_branch_scope_and_recursive_globs(self):
        self.project('[roles.writer]\nmembers=["bot"]\nwritable_paths=["src/**"]\n'
                     '[roles.reader]\nmembers=["qa"]\nreview_only_paths=["src/**/*.py"]\n')
        self.change("src/a.py")
        feature = self.sha
        self.git("switch", "-q", "main")
        self.change("docs/notes.md", "# Main only")
        self.sha = feature
        self.approve_commit()
        self.assertEqual(self.show()["diff_paths"], ["src/a.py"])
        self.git("switch", "-q", "feature")
        self.change("src/lib/b.py")
        self.approve_commit()
        self.assertEqual(self.show()["diff_paths"], ["src/a.py", "src/lib/b.py"])

    def test_review_unrelated_history_fails_closed(self):
        self.project("")
        self.sha = self.git("commit-tree", "HEAD^{tree}", "-m", "unrelated history")
        before = self.snapshot()
        self.assertIn("review paths", self.approve_commit(code=2))
        self.sha = "f" * 40
        self.assertIn("review paths", self.approve_commit(code=2))
        self.assertEqual(before, self.snapshot())

    def test_reject_writer_boundary_with_and_without_source(self):
        self.project('[roles.writer]\nmembers=["bot"]\nwritable_paths=["src/**"]\n')
        self.change("outside.txt")
        self.assertIn("writable_paths", self.approve_commit(code=2))
        self.assertIn("require a reviewed commit", self.call(*self.approve, *self.models, code=2))
        for flags, paths in ((("--commit", self.sha), ["outside.txt"]), ((), [])):
            with self.subTest(flags=flags):
                self.call(*self.reject, "--finding", "S1:outside.txt:boundary:move to src/", *flags)
                row = self.show()
                self.assertEqual(row["review"], "reject")
                self.assertEqual(row["diff_paths"], paths)
                self.assertEqual(row["findings"][0]["remedy"], "move to src/")

    def test_rejection_still_requires_authorized_independent_reviewer(self):
        self.project('[roles.reader]\nmembers=["qa"]\nreview_only_paths=["docs/**"]\n')
        self.change("outside.txt")
        finding = ("--finding", "S1:outside.txt:boundary:move to src/")
        self.call(*self.reject, *finding, "--commit", self.sha, code=2)
        self.call(*self.reject, *finding, code=2)
        self.call(*self.reject, "--finding", "S1:docs/../outside.txt:boundary:move", code=2)
        self.assertIn("own run", self.call("task", "review", "42", "--by", "bot", "--verdict", "reject",
                                          *finding, code=2))
        self.config.write_text('[roles.reader]\nmembers=["qa"]\ncan_review_code=false\n')
        for flags in ((), ("--commit", self.sha)):
            self.call(*self.reject, *finding, *flags, code=2)
        self.assertNotIn("review", self.show())
        self.git("restore", self.config.name)
        self.call(*self.reject, "--finding", "S1:docs/guide.md:2:boundary:move section")
        self.assertEqual(self.show()["review"], "reject")

    def test_pass_rejects_any_blocker_without_writing(self):
        self.project("")
        self.change()
        path = self.root / "suggestions.json"
        path.write_text(json.dumps([dict(severity="S3", location="src", kind="suggestion", remedy="clarify")]))
        for severity, kind in (("S0", "suggestion"), ("S1", "suggestion"), ("S2", "defect"), ("S3", "boundary")):
            for extra in ((), ("--findings-file", str(path))):
                with self.subTest(severity=severity, kind=kind, extra=extra):
                    before = self.snapshot()
                    self.approve_commit("--finding", f"{severity}:src/a.py:{kind}:repair", *extra, code=2)
                    self.assertEqual(before, self.snapshot())
        self.approve_commit("--findings-file", str(path))
        self.assertEqual(len(self.show()["followups"]), 1)
        self.approve_commit()
        self.assertEqual(self.show()["review"], "pass")

    def test_merge_drift_does_not_record_exception(self):
        self.project("")
        self.change()
        self.approve_commit()
        self.git("switch", "-q", "main")
        base = self.git("rev-parse", "HEAD")
        for sequence in ([self.sha, base], [self.sha, self.sha, base]):
            with self.subTest(checks=len(sequence)), patch("agent_charter.engine.merge.source_head",
                                                          side_effect=sequence):
                before = self.path.read_bytes()
                self.assertIn("source or main moved", self.merge("--verify-exempt", "stale source", code=1))
                self.assertEqual(before, self.path.read_bytes())
                self.assertEqual(self.git("rev-parse", "main"), base)
