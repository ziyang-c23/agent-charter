"""Shared run rules for manual writes, incremental imports and audits."""
import re
from datetime import datetime

from agent_charter.core.common import MODEL_FAMILIES, parse_timestamp
from .policy import concrete, require
from .redact import leak_rules

SHA = re.compile(r"[a-fA-F0-9]{4,64}")
FULL_SHA = re.compile(r"[a-fA-F0-9]{40}")
OPEN = ("active", "in_review", "blocked")
UNAPPROVED = ("pending", "reject")
REVIEWED = ("pass", "reject", "exempt")
STALE_MINUTES = 30
ENGINES = {"codex": ("openai",), "claude": ("anthropic",), "antigravity": ("google", "anthropic")}
NOTIFY_PLACEHOLDERS = frozenset("""
    todo tbd none null na n/a nil test testing dummy fake mock placeholder example sample
    pending skip skipped unknown later wip xxx xxxx xxxxx xxxxxx
""".split())


def model_family(value):
    name = value.strip().casefold() if isinstance(value, str) else ""
    for family, (pattern, _, _) in MODEL_FAMILIES.items():
        if pattern and re.fullmatch(r"(?:[\w.-]+/)?" + pattern + r"(?:[-.][a-z0-9]+)*", name):
            return family
    return ""


def subrepos(values):
    result = {}
    for pair in values:
        name, _, digest = pair.partition("=")
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name)
                or not (FULL_SHA.fullmatch(digest))
                or name in result):
            raise ValueError("expected unique --subrepo-commit NAME=FULL_SHA")
        result[name] = digest.lower()
    return ",".join(f"{key}={result[key]}" for key in sorted(result))


def fingerprint_drift(fields):
    """W4 checks the same canonical hashes accepted by the write gates."""
    if fields.get("review") != "pass":
        return False
    pairs = (("commit", "reviewed_sha"), ("artifact_sha256", "reviewed_artifact_sha256"),
             ("subrepo_commits", "reviewed_subrepo_commits"))
    try:
        for commit, artifact, repos in zip(*pairs):
            if commit in fields:
                full_sha(fields[commit])
            if artifact in fields:
                normalize_sha256(fields[artifact])
            if repos in fields:
                subrepos(fields[repos].split(","))
    except ValueError:
        return True
    if fields["status"] != "closed" and not any(k in fields for k, _ in pairs):
        return False
    return any(fields.get(a, "").lower() != fields.get(b, "").lower() for a, b in pairs)


def effective_author(fields):
    return fields.get("author") or fields["owner"]


def normalize_sha256(value):
    digest = re.sub(r"(?i)^sha256:", "", value.strip())
    if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise ValueError("expected --artifact-sha256 with 64 hex digits")
    return digest.lower()


def validate_notify_receipt(value):
    if not isinstance(value, str) or value.splitlines() != [value]:
        raise ValueError("expected a single-line --notify-receipt")
    receipt = value.strip()
    match = re.fullmatch(r"([a-z][a-z0-9_-]{1,23}):([^\s:][^\s]*)", receipt)
    if not match or len(match[2]) < 6 or any(leak_rules(receipt)):
        raise ValueError("invalid --notify-receipt, expected channel:receipt_id")
    raw_id = match[2].casefold()
    core = re.sub(r"^(?:om|msg|id|evt|ts)[_-]", "", raw_id)
    alnum = re.sub(r"[^a-z0-9]", "", core)
    tokens = {part for part in re.split(r"[-_./]", core) if part}
    if (raw_id in NOTIFY_PLACEHOLDERS or core in NOTIFY_PLACEHOLDERS
            or len(set(alnum)) <= 1 or tokens <= NOTIFY_PLACEHOLDERS):
        raise ValueError("placeholder --notify-receipt")
    return receipt


def _reason(value, flag):
    reason = " ".join(value.split()) if isinstance(value, str) else ""
    compact = reason.replace(" ", "")
    if (len(compact) < 4 or compact.casefold() in NOTIFY_PLACEHOLDERS
            or len(set(compact.casefold())) <= 1 or any(leak_rules(reason))):
        raise ValueError(f"expected a non-placeholder reason (at least four characters) for {flag}")
    return reason


def validate_notify_exempt(value):
    return _reason(value, "--notify-exempt")


def validate_review_exempt(value):
    return _reason(value, "--exempt")


def last_activity(fields, modified=None):
    for key in ("updated_at", "synced_at"):
        value = fields.get(key)
        if isinstance(value, str) and re.match(r"\d{4}-\d\d-\d\d[Tt ]\d\d", value):
            try:
                return parse_timestamp(value).astimezone()
            except (ValueError, OverflowError):
                continue
    if modified is not None:
        return datetime.fromtimestamp(modified).astimezone()
    return datetime.fromisoformat(fields.get("date") or fields["created_at"]).astimezone()


def assignee(fields):
    return fields.get("assignee") or fields["owner"]


def locks(values):
    tags = (tag.strip() for value in values for tag in value.split(","))
    return ",".join(dict.fromkeys(tag for tag in tags if tag))


def validate(fields, members, *, audit=False, check_members=True):
    status = fields["status"]
    if status not in (*OPEN, "closed"):
        raise ValueError("invalid status")
    for key in ("assignee", "author", "reviewer"):
        if key in fields and check_members:
            require(members or {}, fields[key])
    reviewer = fields.get("reviewer")
    review = fields.get("review")
    # Recorded self-reviews are advisory in R7. Reject new ones on write.
    if reviewer == effective_author(fields) and not (audit and review in REVIEWED):
        raise ValueError("author cannot review own run")
    if review is not None and review not in (*UNAPPROVED, "pass", "exempt"):
        raise ValueError("invalid review")
    if review in ("pass", "reject") and not reviewer:
        raise ValueError("missing reviewer")
    if review == "exempt" and status != "closed":
        raise ValueError("exemptions require closure")
    if status == "closed" and review in UNAPPROVED:
        raise ValueError("review required")
    if not re.fullmatch(r"[0-9]+", fields.get("reject_rounds", "0")):
        raise ValueError("invalid reject_rounds")
    if "branch" in fields and not re.fullmatch(r"\S+", fields["branch"]):
        raise ValueError("invalid branch")
    if "locks" in fields:
        value = fields["locks"]
        if not value or locks([value]) != value or len(value.splitlines()) != 1:
            raise ValueError("invalid locks")
    for key in ("subrepo_commits", "reviewed_subrepo_commits"):
        if key in fields and subrepos(fields[key].split(",")) != fields[key]:
            raise ValueError(f"invalid {key}")
    if status == "closed" and fields.get("subrepo_commits") != fields.get("reviewed_subrepo_commits"):
        raise ValueError("subrepo delivery differs from review")
    if status != "closed" and "subrepo_commits" in fields:
        raise ValueError("subrepo_commits requires closure")
    if "commit" in fields and (status != "closed" or not SHA.fullmatch(fields["commit"])):
        raise ValueError("invalid commit")
    if "artifact_sha256" in fields and status != "closed":
        raise ValueError("artifact_sha256 requires closure")
    for key in ("artifact_sha256", "reviewed_artifact_sha256"):
        if key in fields and not re.fullmatch(r"[0-9a-f]{64}", fields[key]):
            raise ValueError(f"invalid {key}")


def resources(fields):
    if fields["status"] == "closed":
        return
    if fields.get("branch"):
        yield "branch", fields["branch"]
    if fields.get("locks"):
        for tag in fields["locks"].split(","):
            yield "lock", tag


def conflicts(fields, claims):
    for kind, name in resources(fields):
        ident = claims.setdefault((kind, name), fields["id"])
        if ident != fields["id"]:
            yield f"{fields['id']} conflicts with {ident}: {kind} {name}"


def review_matches(reviewed, commit):
    if reviewed is not None and not isinstance(reviewed, str):
        raise ValueError("invalid reviewed_sha")
    if not reviewed or not reviewed.strip():
        return False
    return bool(FULL_SHA.fullmatch(reviewed) and reviewed.lower() == commit.lower())


def full_sha(value):
    if not isinstance(value, str) or not FULL_SHA.fullmatch(value):
        raise ValueError("expected full commit SHA (40 hex digits)")
    return value.lower()


def review_problem(fields, commit, *, audit=False):
    reviewed = fields.get("reviewed_sha")
    if not isinstance(commit, str) or not SHA.fullmatch(commit):
        return "invalid commit SHA"
    if reviewed is None or (isinstance(reviewed, str) and not reviewed.strip()):
        return f"missing reviewed_sha for --commit {commit}"
    if not isinstance(reviewed, str) or not SHA.fullmatch(reviewed.strip()):
        return "invalid reviewed_sha"
    if not review_matches(reviewed, commit):
        return f"reviewed_sha={reviewed} differs from --commit {commit}. Check git range-diff or request a new review."
    # The audit reports self-review separately, including runs without a commit.
    if (fields.get("review") != "pass" or not fields.get("reviewer")
            or (not audit and fields["reviewer"] == effective_author(fields))):
        return "no independent review with a pass verdict"


def artifact_problem(fields, digest):
    reviewed = fields.get("reviewed_artifact_sha256")
    if reviewed is not None and (not isinstance(reviewed, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", reviewed)):
        return "invalid reviewed_artifact_sha256"
    if not reviewed or reviewed.lower() != digest:
        return f"reviewed_artifact_sha256={reviewed} differs from --artifact-sha256 {digest}"
    if (fields.get("review") != "pass" or not fields.get("reviewer")
            or fields["reviewer"] == effective_author(fields)):
        return "no independent review with a pass verdict"


def notification(ident, receipt, exempt):
    if receipt is None and exempt is None:
        raise ValueError(
            "completion notification receipt required before closing.\n"
            "Send the completion notice first, then run:\n"
            f"  charter task close {ident} --notify-receipt 'lark:<message_id>' ...\n"
            "For internal subtasks or runs that need no external notice, pass:\n"
            f"  charter task close {ident} --notify-exempt '<reason>' ...")
    if receipt is not None and exempt is not None:
        raise ValueError("--notify-receipt and --notify-exempt are mutually exclusive")
    if receipt is not None:
        return dict(notify_receipt=validate_notify_receipt(receipt))
    return dict(notify_exempt=validate_notify_exempt(exempt))


def cross_family(fields, delivery):
    if isinstance(fields.get("model_exempt"), str) and fields["model_exempt"].strip():
        return
    author, reviewer = (model_family(concrete(fields.get(key, "").strip()))
                        for key in ("author_model", "reviewer_model"))
    if author and author == reviewer:
        raise ValueError(f"same model family ({author}) for author and reviewer; "
                         "obtain cross-family L3 review or record --model-exempt")
    if delivery and not (author and reviewer):
        raise ValueError("missing author_model/reviewer_model for cross-family check")
