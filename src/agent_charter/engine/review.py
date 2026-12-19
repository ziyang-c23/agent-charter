"""Structured review evidence and repository-scoped path capabilities."""
import json
import posixpath
import re

from agent_charter.core.policy import matching
from agent_charter.store.git import hygiene
from agent_charter.store.ledger import git
from . import gates


def findings(args):
    keys = ("severity", "location", "kind", "remedy")
    rows = json.loads(args.findings_file.read_text()) if args.findings_file else []
    if not isinstance(rows, list):
        raise ValueError("expected a JSON array of findings")
    for raw in args.finding:
        parts = re.fullmatch(r"(S[0-3]):(.+?):(defect|boundary|suggestion):(.+)", raw)
        if not parts:
            raise ValueError("expected severity:location:kind:remedy")
        rows.append(dict(zip(keys, parts.groups())))
    for row in rows:
        if (not isinstance(row, dict) or row.keys() != set(keys)
                or not all(isinstance(v, str) and v.strip() for v in row.values())
                or row["severity"] not in ("S0", "S1", "S2", "S3")
                or row["kind"] not in ("defect", "boundary", "suggestion")):
            raise ValueError("invalid review finding")
    blocking = any(r["kind"] in ("defect", "boundary") or r["severity"] in ("S0", "S1") for r in rows)
    if args.verdict == "pass" and blocking:
        raise ValueError("pass cannot include a blocking finding")
    if args.verdict == "reject" and not blocking:
        raise ValueError("reject requires a blocking finding with location and remedy")
    return rows


def coverage(root, members, fields, rows=()):
    readers = matching(members, fields["reviewer"])
    limits = [r.review_only_paths for r in readers if r.review_only_paths]
    approving = fields["review"] == "pass"
    if approving:
        writers = matching(members, fields["reviewed_author"])
        limits.extend(r.writable_paths for r in writers if r.writable_paths)

    def check_paths(changed):
        if limits and (not changed or any(not hygiene.matches(p, patterns)
                                          for p in changed for patterns in limits)):
            raise ValueError("diff outside review_only_paths or writable_paths")

    proof = gates.reviewed_fingerprints(fields)
    targets = dict(proof["subrepoCommits"])
    if proof["commit"]:
        targets[None] = proof["commit"]
    paths = []
    trees = {}
    if limits and not targets and gates.code_run(fields):
        if approving:
            raise ValueError("path restrictions require a reviewed commit")
        # A source-free rejection can only speak to the reviewer's own scope.
        check_paths([posixpath.normpath(re.sub(r"(:\d+){1,2}$", "", row["location"])) for row in rows])
    # Unscoped legacy records can include unavailable repositories or objects.
    allow_missing = not limits and fields.get("kind") != "code"
    for name, sha in targets.items():
        try:
            repo = gates.delivery_root(root, name) if name else root
        except gates.MissingSubrepo:
            if allow_missing:
                continue
            raise
        tree = gates.tree_at(repo, sha)
        if not tree:
            if allow_missing:
                continue
            raise ValueError("cannot determine review paths")
        diff = git(repo, "--no-replace-objects", "diff", "--no-renames", "--name-only", "-z",
                   "refs/heads/main..." + sha, "--")
        if diff.returncode:
            raise ValueError("cannot determine review paths from a common ancestor with main")
        changed = list(filter(None, diff.stdout.split("\0")))
        check_paths(changed)
        if name:
            trees[name] = tree
        paths.extend((name + "/" if name else "") + p for p in changed)
    fields["diff_paths"] = json.dumps(sorted(set(paths)))
    if trees:
        fields["reviewed_subrepo_trees"] = json.dumps(trees, sort_keys=True)
    else:
        fields.pop("reviewed_subrepo_trees", None)
