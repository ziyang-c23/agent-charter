import io
import json
from contextlib import redirect_stdout
from unittest.mock import patch
from agent_charter.cli import main
from agent_charter.store.ledger import root_at, read, save

from _harness import LedgerTestCase


class TestDecisionsBrief(LedgerTestCase):
    def test_decision(self):
        args=("decide","add","--slug","review","--title","Review","--why","evidence","--conclusion","ship")
        self.call(*args)
        self.call(*args,code=3)
        self.report()

    def test_decide_legacy_byte_identical(self):
        expected = (b'---\nslug: rule\ntitle: "Review"\ndate: "2026-12-12"\nowner: boss\n'
                    b'immutable: true\n---\n\n## Conclusion\n\nship\n\n## Why\n\nevidence\n\n## Impact\n')
        self.assertEqual(self.decide("rule").read_bytes(), expected)
        self.assertEqual(self.decide("rule", "--lesson", "changed", code=3).read_bytes(), expected)

    def test_decide_structured_fields_and_r1(self):
        self.decide("old")
        path = self.decide("new", "--lesson", "check twice", "--tags", " Review,workflow ",
                           "--tags", "review,r9", "--supersedes", "old")
        fields, body = read(path)
        self.assertEqual(fields["tags"], "review,workflow,r9")
        self.assertEqual(fields["supersedes"], "old")
        self.assertTrue(body.endswith("## Lesson\n\ncheck twice\n"))
        checks = self.report()["checks"]
        for rule in ("R1", "R2", "R5"):
            self.assertEqual(checks[rule]["status"], "PASS")
        save(path, fields, body.replace("check twice", "   "))
        self.assertEqual(self.report(1)["checks"]["R1"]["status"], "FAIL")
        self.decide("bad", "--lesson", "  ", code=2)
        self.decide("bad", "--lesson", "text\n## Lesson\n  ", code=2)
        self.decide("bad", "--tags", "a.b", code=2)

    def test_decide_supersedes_validation(self):
        for target in ("self", "missing"):
            self.assertFalse(self.decide("self", "--supersedes", target, code=2).exists())
        old = self.decide("old")
        self.decide("middle", "--supersedes", "old")
        self.decide("new", "--supersedes", "middle")
        with patch("agent_charter.engine.decisions.save") as save_card:
            self.assertFalse(self.decide("old", "--supersedes", "new", day="2026-12-13", code=2).exists())
            save_card.assert_not_called()
        fields, body = read(old)
        for wrong in (dict(supersedes="new"), dict(supersedes="missing"), dict(supersedes="old"),
                      dict(tags="a,a"), dict(tags=""), dict(tags="UPPER"), dict(tags="a\nb")):
            save(old, dict(fields, **wrong), body)
            self.assertEqual(self.report(1)["checks"]["R1"]["status"], "FAIL")

    def test_decide_lesson_secret_leak_r2(self):
        lesson, tag = "sk-" + "a"*24, "ghp_" + "b"*24
        self.decide("risk", "--lesson", lesson, "--tags", tag)
        report = self.call("check", "--json", code=1)
        result = json.loads(report)["checks"]["R2"]
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual({line.split(":")[-1] for line in result["details"]}, {"model-key", "github"})
        for value in (lesson, tag):
            self.assertNotIn(value, report)
            self.assertNotIn(value, self.call("decide", "search", "--json"))

    def test_priors_bilingual_bm25_ranking(self):
        self.decide("branch", "--lesson", "隔离分支 复核")
        self.decide("models", title="gpt-6.3-astra R9")
        self.decide("other", "--impact", "复核 gpt")
        for query, first in (("隔离分支 复核", "branch"), ("gpt-6.3-astra R9", "models")):
            rows = self.priors(query)["results"]
            self.assertEqual(rows[0]["slug"], first)
            self.assertGreater(rows[0]["score"], rows[1]["score"])
            self.assertEqual(rows, self.priors(query + " " + query)["results"])
        self.assertEqual(self.priors("r9")["results"][0]["slug"], "models")
        self.assertEqual(self.priors("the and")["results"], [])
        self.assertEqual(set(rows[0]), {"score", "repo", "root", "slug", "date", "owner", "title",
                                      "tags", "lesson", "conclusion", "why", "impact", "supersedes",
                                      "superseded_by", "path"})

    def test_priors_zero_match_returns_empty(self):
        path = self.decide("foo")
        self.assertEqual(self.priors("unrelated")["results"], [])
        self.assertEqual(self.call("decide", "search", "unrelated"), "No matching decisions.\n")
        self.call("decide", "search", "--limit", "0", code=2)
        self.call("decide", "search", "--root", str(self.root / "absent"), code=2)
        path.write_text("broken")
        self.call("decide", "search", code=2)

    def test_priors_supersedes_filtering(self):
        self.decide("old")
        self.decide("new", "--supersedes", "old")
        report = self.priors()
        self.assertEqual((report["total_scanned"], report["superseded_filtered"]), (2, 1))
        self.assertEqual([r["slug"] for r in report["results"]], ["new"])
        rows = self.priors("--include-superseded")["results"]
        self.assertEqual({r["slug"]: r["superseded_by"] for r in rows}, {"old": ["new"], "new": []})
        self.assertIn("[superseded by new]", self.call("decide", "search", "--include-superseded"))

    def test_priors_tags_soft_and_strict(self):
        self.decide("alpha")
        self.decide("beta", "--tags", "review,workflow")
        self.decide("gamma", "--tags", "review")
        args = ("--tags", "Review,workflow", "--tags", "review")
        rows = self.priors(*args)["results"]
        self.assertEqual([(r["slug"], r["score"]) for r in rows], [("beta", 3), ("gamma", 1.5), ("alpha", 0)])
        self.assertEqual(self.priors("missing", *args, "--strict-tags")["results"], rows[:1])

    def test_priors_cross_repo_scan_dir_and_exclude(self):
        other = self.root / "other"
        other.mkdir()
        self.call("setup", "init", root=other)
        self.decide("old")
        self.decide("new", "--supersedes", "old")
        self.decide("old", root=other, day="2026-12-13")
        args = ("--root", str(other / ".."), "--scan-dir", str(self.root))
        report = self.priors(*args, "--limit", "1")
        self.assertEqual(report["roots"], [str(self.root), str(other)])
        self.assertEqual(report["total_scanned"], 3)
        self.assertEqual([r["slug"] for r in report["results"]], ["old"])
        filtered = self.priors(*args, "--exclude-repo", self.root.name)
        self.assertEqual([r["repo"] for r in filtered["results"]], ["other"])

    def test_priors_empty_query_recent_fallback(self):
        self.decide("alpha", day="2026-12-10")
        self.decide("beta", day="2026-12-11")
        self.decide("gamma", "--supersedes", "beta")
        self.assertEqual([r["slug"] for r in self.priors()["results"]], ["gamma", "alpha"])

    def test_brief_with_item_and_cross_repo_priors(self):
        path = self.team()
        self.open_run("--branch", "feat/test", "--lock", "git,docs", "--done-means", "分支隔离")
        fields, body = read(path)
        save(path, dict(fields, updated_at="2001-01-01T00:00:00+00:00"), body)
        self.open_run(ident="43")
        self.call("task", "handoff", "43", "--to", "qa", "--status", "blocked")
        other = self.root / "other"
        other.mkdir()
        self.call("setup", "init", root=other)
        self.decide("prior", title="隔离", root=other)
        args = ("next", "--brief", "--item", "42", "--scan-dir", str(self.root))
        result = json.loads(self.call(*args, "--json"))
        self.assertEqual(result["root"], str(self.root))
        self.assertEqual(result["item"]["done_means"], "分支隔离")
        self.assertEqual(result["priors"]["query"], "work 分支隔离")
        self.assertEqual(result["priors"]["results"][0]["repo"], "other")
        self.assertEqual(result["workspace"], dict(active_count=2, active_branches=["feat/test"],
                         active_locks=["docs", "git"], blocked=["item43"], stale=["item42"]))
        context = json.loads(self.call(*args, "extra", "--root", str(other), "--json"))
        self.assertEqual(context["priors"]["query"], "extra work 分支隔离")
        self.assertEqual(context["priors"]["roots"], [str(self.root), str(other)])
        with patch("agent_charter.engine.router.root_at", side_effect=lambda root: root_at(root or self.root)):
            stream = io.StringIO()
            with redirect_stdout(stream):
                self.assertEqual(main([*args, "--json"]), 0)
            self.assertEqual(json.loads(stream.getvalue()), result)
        output = self.call(*args, "extra")
        for heading in ("# Brief:", "## Item", "## Workspace State", "## Relevant Prior Decisions"):
            self.assertIn(heading, output)

    def test_brief_missing_item_and_readonly(self):
        self.start()
        self.decide("prior")
        (self.base / "BOARD.md").unlink()

        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                    for p in self.root.rglob("*")}

        before = snapshot()
        with patch("agent_charter.store.ledger.fcntl.flock") as lock:
            self.call("next", "--brief", "--item", "missing", code=2)
            self.call("next", "--brief", "--item", "42")
            self.call("next", "--brief", "--json")
            self.call("decide", "search", "--json")
            lock.assert_not_called()
        self.assertEqual(before, snapshot())
