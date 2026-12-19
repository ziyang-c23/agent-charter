"""Offline schema upgrade. Preview by default, no notifications or remote access."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_charter.core import rules
from agent_charter.engine import board, gates
from agent_charter.store import config, ledger, verification


def upgrade(root, path, notify_since):
    raw = ledger.parse(path.read_text())
    fields, body = raw.fields, raw.body
    version = fields.get("schema_version", "1")
    if version not in ("1", "2"):
        raise ValueError("unsupported schema version")
    if path.parent.name == "runs":
        gates.eval_notify_gate(fields, body=body, notify_since=notify_since)
    if version == "2":
        ledger.check(raw, path)
        return
    fields["schema_version"] = "2"
    if path.parent.name == "runs":
        for key in ("commit", "reviewed_sha"):
            value = fields.get(key)
            if value and re.fullmatch("[0-9a-fA-F]{7,39}", value):
                sha = verification.checked(root, "rev-parse", "--verify", value + "^{commit}")
                fields[key] = rules.full_sha(sha)
        if fields["status"] != "closed" and fields.get("reviewed_subrepo_commits"):
            trees = {}
            for name, sha in gates.reviewed_fingerprints(fields)["subrepoCommits"].items():
                rules.subrepos([name + "=" + sha])
                repo = gates.delivery_root(root, name)
                trees[name] = verification.checked(repo, "rev-parse", sha + "^{tree}")
            fields.setdefault("reviewed_subrepo_trees", json.dumps(trees, sort_keys=True))
            if json.loads(fields["reviewed_subrepo_trees"]) != trees:
                raise ValueError("subrepository tree drift")
    ledger.check(ledger.Unchecked(fields, body), path)
    return fields, body


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="+", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    plan, drift = {}, []
    with ExitStack() as stack:
        bases = sorted({root.resolve() / ".charter" for root in args.roots})
        for base in bases:
            if not (base / "runs").is_dir():
                raise ValueError(f"missing runs in {base}")
            stack.enter_context(ledger.exclusive(base))
            since = config.load(base.parent)[0]["check"].get("notify_since")
            for pattern in ("runs/*.md", "journal/*/*.md", "decisions/*.md"):
                for path in sorted(base.glob(pattern)):
                    try:
                        record = upgrade(base.parent, path, since)
                    except (ValueError, KeyError) as exc:
                        raise ValueError(f"resolve evidence before upgrade: {path}") from exc
                    if record:
                        plan[path] = record
                    if path.parent.name == "runs":
                        fields = record[0] if record else ledger.read(path).fields
                        if rules.fingerprint_drift(fields):
                            drift.append(str(path))
        if args.apply:
            with ledger.transaction(*bases):
                for path, (fields, body) in plan.items():
                    ledger.save(path, fields, body)
                for base in bases:
                    ledger.write_text(base / "BOARD.md", board.render(base))
    print(json.dumps(dict(applied=args.apply, files=len(plan), retained_fingerprint_drift=drift)))


if __name__ == "__main__":
    main()
