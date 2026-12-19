"""The V1 wire status stays stable while approval is computed from evidence."""
from .types import State, Block, Task, ReviewVerdict

TRANSITIONS = {
    State.OPEN: {State.IN_REVIEW, State.BLOCKED},
    State.IN_REVIEW: {State.OPEN, State.APPROVED, State.BLOCKED},
    State.APPROVED: {State.OPEN, State.IN_REVIEW, State.MERGED, State.CLOSED, State.BLOCKED},
    State.MERGED: {State.CLOSED},
    State.BLOCKED: {State.OPEN, State.IN_REVIEW},
    State.CLOSED: set(),
}
V1 = {"active": State.OPEN, "in_review": State.IN_REVIEW, "blocked": State.BLOCKED, "closed": State.CLOSED}
REASONS = {"needs_you": Block.OWNER, "waiting": Block.EXTERNAL}


def transition(current: State, target: State, *, exempt=False) -> State:
    if current == State.CLOSED:
        raise ValueError("run already closed")
    if target == State.CLOSED and exempt:
        return target
    if current != target and target not in TRANSITIONS[current]:
        raise ValueError(f"invalid transition {current} -> {target}")
    return target


def task(fields, *, tree=None, merged=False) -> Task:
    state = V1.get(fields["status"])
    if state is None:
        raise ValueError("invalid status")
    author = fields.get("author") or fields["owner"]
    review = None
    reason = None
    if fields.get("review"):
        review = ReviewVerdict(fields["review"], fields.get("reviewer", ""),
                               fields.get("author_model", ""), fields.get("reviewer_model", ""),
                               fields.get("reviewed_sha", ""), fields.get("reviewed_tree_sha", ""),
                               fields.get("reviewed_author", author))
    if state == State.BLOCKED:
        reason = Block(fields.get("reason_kind", REASONS.get(fields.get("orca_status"), Block.MANUAL)))
    elif state != State.CLOSED and review and review.verdict == "pass":
        stale = review.author != author or (review.tree and tree is not None and review.tree != tree)
        state = State.OPEN if stale else State.APPROVED
        if merged:
            state = transition(state, State.MERGED)
    return Task(fields["id"], fields["title"], fields["owner"], author, state,
                fields.get("kind", ""), review, reason, fields.get("reason_detail", ""))


def move(fields, status, reason=Block.MANUAL, detail="", *, exempt=False, merged=False):
    target = V1[status]
    transition(task(fields, merged=merged).state, target, exempt=exempt)
    fields["status"] = status
    fields.pop("reason_kind", None)
    fields.pop("reason_detail", None)
    if target == State.BLOCKED:
        fields.update(reason_kind=reason.value, reason_detail=detail)


def remote(fields, status, state):
    move(fields, status, REASONS.get(state, Block.MANUAL), state)
    fields["orca_status"] = state


def approval_problem(fields, tree=None):
    if fields.get("review") != "pass":
        return "independent review required; use --exempt with a reason"
    if fields.get("status") == "blocked":
        return "unblock task before delivery"
    if fields.get("reviewed_author", fields.get("author") or fields.get("owner")) != (
            fields.get("author") or fields.get("owner")):
        return "reviewed author changed"
    if fields.get("reviewed_tree_sha") and tree is not None and fields["reviewed_tree_sha"] != tree:
        return "reviewed tree changed"
