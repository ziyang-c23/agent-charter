"""One set of review, delivery, notice and Git rules for commands and projections."""
import re
import time
from datetime import date, datetime
from pathlib import Path

from agent_charter.foundation._common import parse_timestamp
from agent_charter.workflow.ledger import rules
from agent_charter.workflow.ledger.members import declared, require
from agent_charter.workflow.ledger.rules import ENGINES, NOTIFY_GATE_SINCE, model_family
from agent_charter.workflow.ledger.store import git, section


WORKTREE_GRACE_SECONDS = 24 * 60 * 60


def resolve_commit(root, sha):
    if not rules.SHA.fullmatch(sha):
        raise ValueError("expected a commit SHA")
    result = git(root, "rev-parse", "--verify", sha + "^{commit}")
    resolved = result.stdout.strip()
    if result.returncode or not resolved.startswith(sha.lower()):
        raise ValueError(f"unknown commit: {sha}")
    return resolved


def matches_run(fields, path, branch):
    return fields.get("branch") == branch or re.search(
        r"(?<![a-z0-9])" + re.escape(fields["id"]) + r"(?![a-z0-9])", f"{path.name} {branch}", re.I)


def worktrees(ctx):
    if not ctx.git_worktrees:
        return "SKIP", []
    active = [f for f, _ in ctx.runs.values() if f["status"] in ("active", "in_review")]
    cutoff = time.time() - WORKTREE_GRACE_SECONDS
    findings = []
    for info in ctx.git_worktrees[1:]:
        path = Path(info["worktree"])
        branch = info.get("branch", "").removeprefix("refs/heads/")
        if "prunable" not in info:
            if any(matches_run(f, path, branch) for f in active):
                continue
            # Git creates this file when linking the checkout. Edits to source files do not refresh it.
            if (path / ".git").stat().st_mtime > cutoff:
                continue
            status = git(path, "status", "--porcelain")
            if status.returncode:
                raise ValueError(f"cannot check linked worktree: {path}")
            if status.stdout:
                continue
        findings.append(str(path))
    return "FAIL" if findings else "PASS", findings


def linked_worktrees(ctx, fields):
    for info in ctx.git_worktrees[1:]:
        path = Path(info["worktree"])
        if matches_run(fields, path, info.get("branch", "").removeprefix("refs/heads/")):
            yield f"linked worktree still present: {path}"


def eval_workspace_gate(ctx, records, *, preview=None, audit=False, retired_subrepos=(), cutover_date=""):
    if audit:
        return worktrees(ctx), workspace_integrity(ctx, records, preview, retired_subrepos, cutover_date)
    return workspace_integrity(ctx, records, preview, (), "")


def workspace_integrity(ctx, records, preview, retired_subrepos, cutover_date):
    records = list(records)
    closed = [f for f, _ in records if f["status"] == "closed" and ("commit" in f or "subrepo_commits" in f)]
    if not ctx.git_worktrees and not closed:
        return "SKIP", []
    primary = ctx.git_worktrees[0] if ctx.git_worktrees else {}
    errors = list(linked_worktrees(ctx, preview)) if preview else []
    if (any(f["status"] in rules.OPEN for f, _ in records)
            and primary.get("branch") in ("refs/heads/main", "refs/heads/master")):
        status = ctx.primary_status
        if status.returncode:
            errors.append("cannot check primary worktree")
        elif status.stdout:
            errors.append(f"tracked changes on main/master: {primary['worktree']}")
    commits = [f["commit"] for f in closed if "commit" in f]
    if commits and not ctx.git_worktrees:
        return "FAIL", ["cannot verify closed commits without a Git checkout"]
    verified = ctx.verify_commits_batch(commits)
    notes = []
    for fields in closed:
        try:
            for note in delivery_findings(ctx.base.parent, fields, verified, retired_subrepos, cutover_date):
                notes.append(f"{fields['id']}: {note}")
        except ValueError as exc:
            errors.append(f"{fields['id']}: {exc}")
    if notes:
        return ("FAIL", errors, notes) if errors else ("WARN", notes)
    return ("FAIL" if errors else "PASS"), errors


def audit_family(fields, key):
    value = fields.get(key)
    # Historical declarations retain their original classification only for reporting.
    if fields.get("status") == "closed" and fields.get("closed_at", "") < NOTIFY_GATE_SINCE:
        token = (value or "").casefold().split("-")[0]
        for family, aliases in (("openai", ("codex", "openai", "o1", "o3", "o4")),
                                ("google", ("agy", "google", "antigravity", "gemini")),
                                ("anthropic", ("cc", "anthropic", "claude"))):
            if token in aliases:
                return family
    return model_family(value)


def roster_warnings(fields, members):
    inherited = fields.get("roster_models", "").split(",")
    for label, ident in (("author", rules.effective_author(fields)), ("reviewer", fields.get("reviewer"))):
        key = label + "_model"
        member = (members or {}).get(ident)
        if key in inherited or not member:
            continue
        family = audit_family(fields, key)
        expected = model_family(declared(members, ident))
        allowed = (expected,) if expected else ENGINES.get(member.engine.casefold())
        if family and allowed and family not in allowed:
            yield f"{fields['id']} {label} {ident} model family differs from MEMBERS.md"


def review_warnings(records, members):
    for fields, _ in records:
        exempt = fields.get("model_exempt")
        if fields.get("review") not in ("pass", "reject") or (isinstance(exempt, str) and exempt.strip()):
            continue
        ident = rules.effective_author(fields)
        if fields.get("reviewer") == ident:
            yield f"{fields['id']} self-review by {ident}"
        author = audit_family(fields, "author_model")
        reviewer = audit_family(fields, "reviewer_model")
        delivery = fields.get("commit") or fields.get("artifact_sha256") or fields.get("subrepo_commits")
        if delivery and not (author and reviewer):
            missing = [key for key, value in (("author_model", author), ("reviewer_model", reviewer)) if not value]
            yield f"{fields['id']} missing {', '.join(missing)}"
        yield from eval_review_gate(fields, members)["warnings"]
        if author and author == reviewer:
            yield f"{fields['id']} same model family for author and reviewer"


def review_exempt(fields, body):
    if fields.get("review") != "exempt":
        return False
    match = re.search(r"^- Exempt:[ \t]*(\S.*)$", section(body, "Result"), re.M)
    if not match:
        return False
    # Preserve the old nonempty-reason rule for historical Git-only closures.
    if "artifact_sha256" in fields or fields["closed_at"] >= NOTIFY_GATE_SINCE:
        try:
            rules.validate_review_exempt(match[1])
        except ValueError:
            return False
    return True


def recent_reviews(records):
    today = datetime.now().date()
    for fields, body in records:
        if fields["status"] != "closed" or not fields.keys() & {"commit", "artifact_sha256"}:
            continue
        closed = datetime.fromisoformat(fields["closed_at"]).date()
        if not 0 <= (today - closed).days <= 7:
            continue
        if review_exempt(fields, body):
            continue
        if "commit" in fields:
            problem = rules.review_problem(fields, fields["commit"], audit=True)
            if problem:
                yield f"{fields['id']}: {problem}"
        if "artifact_sha256" in fields:
            problem = rules.artifact_problem(fields, fields["artifact_sha256"])
            if problem:
                yield f"{fields['id']}: {problem}"


def check_notification_time(stamp):
    try:
        if not re.match(r"^\d{4}-\d\d-\d\d[Tt ]\d\d:\d\d", stamp):
            raise ValueError
        parsed = parse_timestamp(stamp)
        if parsed.tzinfo is None:
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError("invalid or missing notified_at") from None


def eval_notify_gate(fields, *, receipt=None, exempt=None, body=None):
    if body is None:
        return rules.notification(fields["id"], receipt, exempt)
    keys = fields.keys() & {"notify_receipt", "notify_exempt", "notified_at"}
    if fields["status"] in rules.OPEN:
        if keys:
            raise ValueError("notification fields on open run")
        return
    if not keys and fields.get("closed_at", "") < NOTIFY_GATE_SINCE:
        return
    if not keys & {"notify_receipt", "notify_exempt"}:
        raise ValueError("missing notify_receipt or notify_exempt")
    if any(not isinstance(fields[key], str) for key in keys):
        raise ValueError("invalid notification field type")
    rules.notification(fields["id"], fields.get("notify_receipt"), fields.get("notify_exempt"))
    if "notify_receipt" in keys:
        label = "Notify"
        check_notification_time(fields.get("notified_at", ""))
    else:
        label = "Notify-Exempt"
        if "notified_at" in keys:
            raise ValueError("unexpected notified_at with notify_exempt")
    if not re.search(r"^- " + label + r":[ \t]*\S", section(body, "Result"), re.M):
        raise ValueError(f"missing {label} in Result")


def notification_errors(records):
    for fields, body in records:
        try:
            eval_notify_gate(fields, body=body)
        except ValueError as exc:
            yield f"{fields['id']}: {exc}"


def reviewed_fingerprints(fields):
    pairs = fields.get("reviewed_subrepo_commits", "")
    return dict(commit=fields.get("reviewed_sha"),
                subrepoCommits={p.partition("=")[0]: p.partition("=")[2] for p in pairs.split(",") if p},
                artifactSha256=fields.get("reviewed_artifact_sha256"))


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


def require_merged(path, sha):
    if git(path, "--no-replace-objects", "merge-base", "--is-ancestor", sha, "refs/heads/main").returncode:
        raise ValueError(f"cannot confirm {sha} in {path.name} main")


def primary_checkout(path):
    if path.resolve() != path or (path / ".git").is_symlink() or not (path / ".git").is_dir():
        raise ValueError(f"expected primary checkout for {path.name}")


def historical_delivery(fields, cutoff):
    if (fields.get("status") != "closed" or not cutoff
            or fields.get("commit") != fields.get("reviewed_sha")
            or fields.get("artifact_sha256") != fields.get("reviewed_artifact_sha256")):
        return False
    try:
        boundary = date.fromisoformat(cutoff[:10])
        day = fields["closed_at"]
        return (date.fromisoformat(day).isoformat() == day and day < cutoff
                and datetime.fromisoformat(fields.get("finished_at", day)).date() < boundary)
    except (ValueError, TypeError, KeyError):
        return False


def delivery_findings(root, fields, verified, retired_subrepos, cutover_date):
    if "commit" in fields:
        sha = fields["commit"]
        if not verified[sha]:
            raise ValueError(f"unknown commit: {sha}")
        if fields.get("review") == "pass":
            # Legacy records can lack a matching fingerprint. R7 reports that metadata.
            reviewed = fields.get("reviewed_sha", "")
            if (fields.get("closed_at", "") >= NOTIFY_GATE_SINCE and rules.FULL_SHA.fullmatch(reviewed)
                    and reviewed.lower() != sha.lower()):
                raise ValueError("delivered commit differs from review")
            require_merged(root, sha)
    if "subrepo_commits" in fields:
        pairs = rules.subrepos(fields["subrepo_commits"].split(","))
        if pairs != fields.get("reviewed_subrepo_commits"):
            raise ValueError("subrepo delivery differs from review")
        for pair in pairs.split(","):
            name, sha = pair.split("=")
            try:
                repo = delivery_root(root, name)
            except MissingSubrepo:
                if not historical_delivery(fields, cutover_date) or name not in retired_subrepos:
                    raise
                yield "retired subrepo before cutover_date: " + name
                continue
            primary_checkout(repo)
            require_merged(repo, sha)


def verify_head(path, sha):
    primary_checkout(path)
    if not rules.FULL_SHA.fullmatch(sha):
        raise ValueError(f"expected full SHA for {path.name}")
    top = git(path, "rev-parse", "--show-toplevel")
    if top.returncode or top.stdout.rstrip("\n") != str(path):
        raise ValueError(f"wrong Git checkout for {path.name}")
    expected = resolve_commit(path, sha)
    head = git(path, "symbolic-ref", "-q", "HEAD")
    if head.returncode or head.stdout.strip() != "refs/heads/main":
        raise ValueError(f"check out main in {path.name}")
    require_merged(path, expected)
    status = git(path, "status", "--porcelain", "-uno", "--", ".", ":(exclude).charter/")
    if status.returncode or status.stdout:
        raise ValueError(f"cannot confirm clean tracked files in {path.name}")


def match_reviewed(root, fields, members, ident):
    require_l3(fields, members, ident)
    if ("model_exempt" in fields or not fields.get("title", "").strip()
            or (fields.get("source", "").startswith("orca:") and fields["source"] != "orca:" + ident[4:])):
        raise ValueError("invalid metadata for reviewed delivery")
    proof = reviewed_fingerprints(fields)
    if not any(proof.values()):
        raise ValueError("no reviewed fingerprints")
    if proof["commit"] is not None:
        verify_head(root, proof["commit"])
    for name, sha in proof["subrepoCommits"].items():
        verify_head(delivery_root(root, name), sha)
    return proof


def eval_fingerprint_gate(root, fields, *, commit=None, subrepo=None, subrepo_commits=(),
                          artifact_sha256=None, exempt=False, ctx=None, merge=False):
    if merge or subrepo is not None:
        if subrepo is None:
            matched = fields.get("reviewed_sha", "").lower() == commit
        else:
            matched = rules.subrepos([f"{subrepo}={commit}"]) in fields.get("reviewed_subrepo_commits", "").split(",")
        if not matched or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit):
            raise ValueError("source HEAD differs from review; request a new L3 review")
        return
    artifact, repos = artifact_sha256, subrepo_commits
    result = {}
    if root is not None and exempt and fields.get("review")=="pass" and (
            (commit and fields.get("reviewed_sha","").lower()!=commit.lower()) or
            (artifact and fields.get("reviewed_artifact_sha256","").lower()!=rules.normalize_sha256(artifact))):
        raise ValueError("exemption cannot replace reviewed fingerprints")
    if root is not None and (bool(commit)!=bool(fields.get("reviewed_sha")) or
            bool(artifact)!=bool(fields.get("reviewed_artifact_sha256"))) and not (exempt and fields.get("review") != "pass"):
        raise ValueError("fingerprint set differs from reviewed_sha or reviewed_artifact_sha256")
    deliveries = rules.subrepos(repos)
    if deliveries != fields.get("reviewed_subrepo_commits", ""):
        raise ValueError("--subrepo-commit set differs from review")
    if deliveries:
        if exempt or fields.get("model_exempt") or fields.get("review") != "pass":
            raise ValueError("subrepo delivery requires cross-family pass")
        result["subrepo_commits"] = deliveries
    if commit is not None:
        if len(commit.strip()) < 7:
            raise ValueError("expected a commit SHA of at least 7 hex digits")
        result["commit"] = resolve_commit(root, commit.strip())
        if not exempt:
            problem = rules.review_problem(fields, result["commit"])
            if problem:
                raise ValueError(problem)
            require_merged(root, result["commit"])
    if artifact is not None:
        result["artifact_sha256"] = rules.normalize_sha256(artifact)
        if not exempt:
            problem = rules.artifact_problem(fields, result["artifact_sha256"])
            if problem:
                raise ValueError(problem)
    return result


def eval_review_gate(fields, members, *, exempt=None, require_concrete_cross_family=True):
    """Keep the two blocking decisions separate for close's machine-readable report."""
    reason = independent = family = None
    try:
        if exempt is not None:
            reason = rules.validate_review_exempt(exempt)
        elif (fields.get("review") != "pass" or not fields.get("reviewer")
              or fields["reviewer"] == rules.effective_author(fields)):
            raise ValueError("independent review required; use --exempt with a reason")
    except ValueError as exc:
        independent = str(exc)
    if not reason:
        try:
            rules.cross_family(fields, require_concrete_cross_family)
        except ValueError as exc:
            family = str(exc)
    return dict(reason=reason, review=independent, cross_family=family,
                warnings=list(roster_warnings(fields, members)))


def require_l3(fields, members, item):
    if (fields.get("id") != item or fields.get("status") not in ("active", "in_review")
            or fields.get("model_exempt") or not members
            or any(not isinstance(v, str) for v in fields.values())):
        raise ValueError("expected an open run with independent L3 pass")
    require(members, fields["owner"])
    rules.validate(fields, members)
    review = eval_review_gate(fields, members)
    if review["review"] or review["cross_family"]:
        raise ValueError(review["review"] or review["cross_family"])


def verify_merge(fields, members, item, sha, subrepo):
    require_l3(fields, members, item)
    eval_fingerprint_gate(None, fields, commit=sha, subrepo=subrepo, merge=True)


def eval_readiness(fields, members, ctx=None):
    review = eval_review_gate(fields, members)
    warnings = review["warnings"]
    missing = []
    if fields["status"] not in rules.OPEN:
        missing.append("run_open")
    if review["review"]:
        missing.append("independent_review")
    if review["cross_family"] or fields.get("model_exempt"):
        missing.append("cross_family")
    try:
        require(members, fields["owner"])
        rules.validate(fields, members)
        if fields.keys() & {"notify_receipt", "notify_exempt", "notified_at"}:
            raise ValueError("notification fields on open run")
    except ValueError as exc:
        warnings.append(str(exc))
        missing.append("valid_run")
    sha = fields.get("reviewed_sha", "")
    repos = fields.get("reviewed_subrepo_commits")
    full = re.fullmatch(r"[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?", sha)
    if not (full or repos or fields.get("reviewed_artifact_sha256")) and missing:
        missing.append("reviewed_sha")
    if fields["status"] == "blocked":
        missing.append("unblocked")
    try:
        if "reviewed_sha" in fields and not re.fullmatch(r"[a-fA-F0-9]{7,64}", sha):
            raise ValueError("invalid reviewed_sha")
        eval_fingerprint_gate(None, fields, subrepo_commits=repos.split(",") if repos else (),
                              artifact_sha256=fields.get("reviewed_artifact_sha256"))
    except ValueError as exc:
        missing.append("fingerprint")
        warnings.append(str(exc))
    if sha and (not ctx or not ctx.git_worktrees or not ctx.verify_commits_batch([sha])[sha]):
        missing.append("known_commit")
    if ctx:
        _, details = eval_workspace_gate(ctx, [(fields, "")])
        if details:
            missing.append("primary_dirty")
            warnings.extend(details)
    merge = bool(not missing and members and (full or repos))
    if ctx:
        linked = list(linked_worktrees(ctx, fields))
        if linked:
            missing.append("linked_worktree")
            warnings.extend(linked)
    valid = not missing
    if fields["status"] == "blocked":
        stage = "blocked"
    elif fields.get("review") == "reject":
        stage = "rejected"
    elif valid:
        stage = "ready_to_close"
    elif merge:
        stage = "ready_to_merge"
    elif fields["status"] == "in_review" or fields.get("review"):
        stage = "awaiting_l3"
    else:
        stage = "active"
    return dict(stage=stage, readyToMerge=merge, readyToClose=valid and stage == "ready_to_close",
                missingGates=missing, warnings=warnings)

def verify_record(base, ident, sha, subrepo):
    from .store import find_run, read, valid_date
    from .members import registry
    path = find_run(base,ident)
    if any(p.is_symlink() for p in (base,path.parent,path,base/"MEMBERS.md")):
        raise ValueError("unexpected symlink in review ledger")
    fields,_ = read(path)
    if (path.stem!=valid_date(fields["created_at"])+"-"+ident or not fields.get("title","").strip()
            or fields.get("source","").startswith("orca:") and fields["source"]!="orca:"+ident[4:]):
        raise ValueError("run metadata differs from requested item")
    verify_merge(fields,registry(base),ident,sha,subrepo)

def code_run(fields):
    return any(fields.get(k) for k in ("commit", "reviewed_sha", "subrepo_commits", "reviewed_subrepo_commits")) or bool(
        re.search(r"代码|\bcode\b", fields["title"], re.I)
    )


SENTINEL_SHORT = "t" + "a"


def sentinel(members,ident):
    member=(members or {}).get(ident)
    return bool(re.search(rf"(?:^|-)(?:{SENTINEL_SHORT}|sentinel)$",ident,re.I) or
                member and re.search(f"sentinel|哨兵|301-{SENTINEL_SHORT}",member.role,re.I))

def references_only(root,args):
    if not (args.role_override_reason or "").strip():
        raise ValueError("sentinel cannot review code")
    rules.subrepos(args.subrepo_commit)
    targets=[(root,args.commit)] if args.commit else []
    for pair in args.subrepo_commit:
        name,sha=pair.split("=")
        targets.append((delivery_root(root,name),sha))
    for repo,sha in targets:
        if not rules.FULL_SHA.fullmatch(sha):
            raise ValueError("expected full SHA")
        base=git(repo,"merge-base","main",sha).stdout.strip()
        if not base or base==sha:
            raise ValueError("cannot prove references-only branch")
        result=git(repo,"--no-replace-objects","diff","--name-only","-z","--no-renames",base,sha,"--")
        paths=result.stdout.rstrip("\0").split("\0")
        if result.returncode or not all(p.startswith("skill/agent-charter/references/") and p.endswith(".md") for p in paths):
            raise ValueError("sentinel exception limited to reference documents")

def record_baseline(root,fields):
    from agent_charter.foundation.config import load
    parent=load(root)[0].get("parent_repo")
    for key,repo in (("initial_tip",root),("parent_tip",Path(parent).expanduser() if parent else None)):
        if repo and (repo/".git").exists():
            tip=git(repo,"rev-parse","--verify","HEAD")
            if not tip.returncode and rules.FULL_SHA.fullmatch(tip.stdout.strip()):
                fields[key]=tip.stdout.strip()

def reviewed_tips(root):
    """Only independent, concrete passes can cover commits in their own repository."""
    from agent_charter.foundation.paths import ledger
    from .context import WorkspaceContext

    ctx = WorkspaceContext(ledger(root))
    tips = {}
    for fields, _ in ctx.runs.values():
        if not ctx.members or fields.get("review") != "pass" or fields.get("model_exempt") or fields.get("roster_models"):
            continue
        try:
            require(ctx.members, fields["owner"])
            rules.validate(fields, ctx.members)
            rules.cross_family(fields, True)
        except ValueError:
            continue
        if sentinel(ctx.members, fields["reviewer"]) and not fields.get("role_override_reason"):
            continue
        proof = reviewed_fingerprints(fields)
        sha = proof["commit"] or fields.get("reviewed_commit", "")
        if rules.FULL_SHA.fullmatch(sha):
            tips.setdefault(None, set()).add(sha.lower())
        for name, sha in proof["subrepoCommits"].items():
            tips.setdefault(name, set()).add(sha)
    return tips


def unclaimed(root, fields):
    from agent_charter.foundation.config import load

    if root is None:
        return
    parent = load(root)[0].get("parent_repo")
    claims = reviewed_tips(root)
    since = datetime.fromisoformat(fields.get("started_at") or fields["created_at"]).astimezone()
    for repo in [root] + ([Path(parent).expanduser()] if parent else []):
        if repo == root and not (repo / ".git").exists():
            continue
        if not (repo / ".git").exists():
            raise ValueError("configured parent repository unavailable")
        tip = fields.get("initial_tip" if repo == root else "parent_tip", "")
        prior = ["^" + tip] if rules.FULL_SHA.fullmatch(tip) else []
        tips = claims.get(None if repo == root else repo.name)
        if tips:
            # Historical objects may have been pruned. Only subtract available commits.
            objects = git(repo, "--no-replace-objects", "cat-file", "--batch-check=%(objectname) %(objecttype)",
                          input="".join(sha + "\n" for sha in tips))
            if objects.returncode:
                raise ValueError(f"cannot verify reviewed commits in {repo}")
            prior.extend("^" + line.split()[0] for line in objects.stdout.splitlines() if line.endswith(" commit"))
        # Editor snapshots are not delivery branches. Commits also on a branch remain visible.
        history = git(repo, "--no-replace-objects", "rev-list", "--exclude=refs/orca/checkpoints/*", "--all", "--max-count=1",
                      f"--since=@{int(since.timestamp())}", *prior)
        if history.returncode or history.stdout:
            raise ValueError(f"unclaimed commits or unreadable history in {repo}")
