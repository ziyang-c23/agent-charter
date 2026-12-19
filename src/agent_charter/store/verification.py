"""Execute trusted committed checks, retaining only command and output digests."""
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
from tempfile import TemporaryDirectory
import time
import tomllib
from uuid import uuid4

from agent_charter.core.rules import full_sha, subrepos, _reason
from agent_charter.core.types import VerifyReceipt, CommandResult
from .git.topology import git
from .private import private_file


def checked(root, *args):
    result = git(root, "--no-replace-objects", *args)
    if result.returncode:
        raise ValueError("cannot verify Git " + args[0])
    return result.stdout.strip()


def snapshot(root):
    if checked(root, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"):
        raise ValueError("verification requires a clean worktree and index")
    flags = checked(root, "ls-files", "-v", "-z")
    if any(entry and (entry[0].islower() or entry[0] == "S") for entry in flags.split("\0")):
        raise ValueError("verification requires all tracked files visible to Git")
    commit = full_sha(checked(root, "rev-parse", "--verify", "HEAD"))
    return commit, full_sha(checked(root, "rev-parse", commit + "^{tree}"))


def commands_at(root, sha):
    if not (root / ".git").exists():
        return []
    name = "charter.repo.toml"
    if sha == "HEAD" and not checked(root, "rev-list", "--all", "--max-count=1"):
        return []
    entry = checked(root, "ls-tree", sha, "--", name)
    if not entry:
        return []
    if not entry.startswith(("100644 blob ", "100755 blob ")):
        raise ValueError("expected regular committed repository configuration")
    data = tomllib.loads(checked(root, "show", sha + ":" + name))
    return commands(data)


def commands(data):
    values = data.get("verify", [])
    if isinstance(values, dict):
        values = values.get("commands")
    if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() and "\0" not in v for v in values):
        raise ValueError("expected verify.commands array of nonempty shell commands")
    return values


def signature(root, ident, row, *, create=False):
    # The authentication key never travels with the writable ledger.
    path = Path.home() / ".local/state/agent-charter/verification.key"
    if create and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        if any(p.is_symlink() for p in path.parents):
            raise ValueError("unsafe verification key location")
        try:
            with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "w") as key:
                key.write(secrets.token_hex(32))
        except FileExistsError:
            pass
    try:
        with private_file(path) as key:
            secret = bytes.fromhex(key.read())
    except OSError as exc:
        raise ValueError("verification key unavailable, rerun task verify") from exc
    if len(secret) != 32:
        raise ValueError("invalid verification key")
    payload = json.dumps([str(root.resolve()), ident, row], sort_keys=True).encode()
    return hmac.new(secret, payload, "sha256").hexdigest()


def run(root, checkout, ident, results, name=""):
    sha, tree = snapshot(checkout)
    scripts = commands_at(checkout, sha)
    if not scripts:
        raise ValueError("no committed verify commands")
    scratch = Path.home() / "tmp"
    scratch.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=scratch) as tmp:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(TMPDIR=tmp, TMP=tmp, TEMP=tmp, GIT_NO_REPLACE_OBJECTS="1")
        for command in scripts:
            start = time.monotonic_ns()
            digest = hashlib.sha256()
            with subprocess.Popen(command, cwd=checkout, shell=True, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
                for data in iter(lambda: proc.stdout.read(65536), b""):
                    digest.update(data)
                status = proc.wait()
            results.append(CommandResult(hashlib.sha256(command.encode()).hexdigest(), status,
                                         (time.monotonic_ns() - start) // 1_000_000, digest.hexdigest()))
            if status:
                raise ValueError(f"verification command {len(results)} failed")
            if snapshot(checkout) != (sha, tree):
                raise ValueError("HEAD changed during verification")
    row = dict(receipt_id=uuid4().hex, commit_sha=sha, tree_sha=tree, commands=tuple(results),
               verified_at=datetime.now(timezone.utc).isoformat())
    unsigned = dict(row, commands=[asdict(r) for r in results])
    return VerifyReceipt(**row, digest=signature(root, ident + "/" + name if name else ident, unsigned, create=True))


def exemption(root, fields, reason, *, record=False):
    reason = _reason(reason, "--verify-exempt")
    if fields.get("reviewed_receipt_id"):
        raise ValueError("cannot replace a reviewed verification receipt with an exemption")
    payload = ["exemption", fields.get("reviewed_sha"), fields.get("reviewed_subrepo_commits"), reason]
    digest = signature(root, fields["id"], payload, create=record)
    if record:
        fields.update(verify_exempt=reason, verify_exempt_digest=digest)
    elif not hmac.compare_digest(digest.encode(), fields.get("verify_exempt_digest", "").encode()):
        raise ValueError("invalid verification exemption")


class MissingSubrepo(ValueError):
    pass


def delivery_root(root, name):
    """Only accept a unique primary checkout at a known relative location."""
    candidates = {root / "tools" / name, root / name, root.parent / name}
    candidates.update(parent for parent in root.parents if parent.name == name)
    found = [path for path in candidates if path != root and
             ((path / ".git").exists() or (path / ".git").is_symlink())]
    if not found and root not in candidates:
        raise MissingSubrepo(f"missing or ambiguous subrepo: {name}")
    if len(found) != 1:
        raise ValueError(f"missing or ambiguous subrepo: {name}")
    return found[0]



def targets(root, fields):
    targets = {}
    if sha := fields.get("reviewed_sha"):
        targets[""] = root, full_sha(sha), fields.get("reviewed_tree_sha")
    pairs = fields.get("reviewed_subrepo_commits", "")
    trees = json.loads(fields.get("reviewed_subrepo_trees", "{}"))
    if not isinstance(trees, dict):
        raise ValueError("invalid reviewed subrepository trees")
    if pairs:
        for pair in subrepos(pairs.split(",")).split(","):
            name, sha = pair.split("=")
            repo = delivery_root(root, name)
            if repo.resolve() != repo or (repo / ".git").is_symlink() or not (repo / ".git").is_dir():
                raise ValueError("expected primary repository")
            if trees.get(name) != checked(repo, "rev-parse", sha + "^{tree}"):
                raise ValueError("reviewed subrepository tree changed")
            targets[name] = repo, sha, trees[name]
    if set(trees) != set(targets) - {""}:
        raise ValueError("unexpected subrepository trees")
    return targets


def validate(root, fields, *, review=False):
    sources = targets(root, fields)
    if fields.get("verify_exempt"):
        return exemption(root, fields, fields["verify_exempt"])
    if fields.get("verify_policy", "required_if_configured") != "required_if_configured":
        raise ValueError("invalid verification policy")
    required = {}
    for name, (repo, sha, tree) in sources.items():
        scripts = commands_at(repo, sha)
        if scripts:
            required[name] = repo, sha, tree, scripts
    bound = fields.get("reviewed_receipt_id")
    if not required and not bound:
        return
    if not required:
        raise ValueError("verification receipt has no configured target")
    if review:
        fields["verify_policy"] = "required_if_configured"
    if not review and (not bound or not fields.get("verify_policy")):
        raise ValueError("missing verification receipt or policy")
    ids = [] if review else bound.split(",")
    if not review and len(ids) != len(required):
        raise ValueError("verification target set differs")
    verified = []
    for index, (name, (repo, sha, tree, scripts)) in enumerate(required.items()):
        key = "verify_target_" + name if name else "verify_receipt_id"
        ident = fields.get(key) if review else ids[index]
        if not ident:
            raise ValueError("run task verify and review the verified commit, or supply --verify-exempt")
        record = validate_record(root, fields, repo, sha, tree, scripts, ident, name)
        verified.append(record)
    if review:
        fields["reviewed_receipt_id"] = ",".join(row["receipt_id"] for row in verified)
    return verified[0]


def validate_record(root, fields, repo, sha, tree, scripts, ident, name):
    record = json.loads(fields.get("verify_receipt_" + ident, "null"))
    if not isinstance(record, dict):
        raise ValueError("missing verification receipt")
    digest = record.pop("digest", "")
    if not hmac.compare_digest(signature(root, fields["id"] + "/" + name if name else fields["id"], record).encode(), str(digest).encode()):
        raise ValueError("invalid verification receipt digest")
    if (record["receipt_id"] != ident or record["commit_sha"] != sha
            or record["tree_sha"] != tree
            or record["tree_sha"] != checked(repo, "rev-parse", sha + "^{tree}")
            or any(r["exit_code"] for r in record["commands"])
            or [r["command_sha256"] for r in record["commands"]] !=
               [hashlib.sha256(s.encode()).hexdigest() for s in scripts]):
        raise ValueError("verification receipt differs from reviewed source")
    return dict(record, digest=digest)
