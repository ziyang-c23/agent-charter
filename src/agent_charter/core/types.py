"""Immutable domain values. V1 storage names are mapped at the ledger boundary."""
from dataclasses import dataclass
from enum import StrEnum
from typing import NamedTuple


class Member(NamedTuple):
    id: str
    name: str
    role: str
    engine: str = ""
    model: str = ""
    orca_bot: str = ""
    status: str = "active"
    profile: str = ""


@dataclass(frozen=True)
class Role:
    name: str
    can_review_code: bool
    review_only_paths: tuple[str, ...] = ()
    members: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    writable_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class Policy:
    roles: tuple[Role, ...]
    min_model_families: int = 3


class Roster(dict[str, Member]):
    def __init__(self, policy: Policy):
        super().__init__()
        self.policy = policy


class State(StrEnum):
    OPEN = "open"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    MERGED = "merged"
    BLOCKED = "blocked"
    CLOSED = "closed"


class Block(StrEnum):
    EXTERNAL = "external_wait"
    OWNER = "owner_decision"
    ESCALATED = "review_escalated"
    MANUAL = "manual"


@dataclass(frozen=True)
class CommandResult:
    command_sha256: str
    exit_code: int
    elapsed_ms: int
    output_sha256: str


@dataclass(frozen=True)
class VerifyReceipt:
    receipt_id: str
    commit_sha: str
    tree_sha: str
    commands: tuple[CommandResult, ...]
    verified_at: str
    digest: str


@dataclass(frozen=True)
class ReviewVerdict:
    verdict: str
    reviewer: str
    author_model: str
    reviewer_model: str
    source: str = ""
    tree: str = ""
    author: str = ""


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    owner: str
    author: str
    state: State
    kind: str = ""
    review: ReviewVerdict | None = None
    blocked: Block | None = None
    detail: str = ""


@dataclass(frozen=True)
class Finding:
    rule: str
    message: str
    historical: bool = False


@dataclass(frozen=True)
class Decision:
    slug: str
    title: str
    date: str
    owner: str
    conclusion: str
    why: str
    impact: str
    lesson: str = ""
    supersedes: str = ""
    tags: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
