"""Capabilities are declared by the repository or trusted user configuration."""
from fnmatch import fnmatchcase
from .types import Policy, Role


def concrete(model):
    return model if model and model.casefold() not in ("default", "—") else ""


def require(members, ident):
    if members is not None and ident not in members:
        raise ValueError(f"unregistered member: {ident}")


def matching(members, ident: str) -> tuple[Role, ...]:
    member = (members or {}).get(ident)
    label = member.role.casefold() if member else ""
    policy = getattr(members, "policy", Policy((Role("sentinel", False),)))
    return tuple(role for role in policy.roles if (
        ident in role.members or label == role.name.casefold()
        or any(fnmatchcase(label, pattern.casefold()) for pattern in role.labels)
    ))


def restrictions(members, ident):
    return tuple(role for role in matching(members, ident) if not role.can_review_code)
