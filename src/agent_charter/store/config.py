"""Read layered TOML without executing repository configuration."""

import os
import re
import tomllib
from .paths import resource
from agent_charter.core.types import Policy, Role
from datetime import date, datetime
from pathlib import Path


DEFAULTS = tomllib.loads(resource("examples/defaults.toml").read_text())


def cutover(value):
    """A bare calendar day starts at local midnight."""
    if value == "":
        return None
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\d(?:T\d\d:\d\d:\d\d(?:Z|[+-]\d\d:[0-5]\d))?", value
    ):
        raise ValueError("expected check.cutover_date as YYYY-MM-DD or ISO seconds with offset")
    return datetime.fromisoformat(value).astimezone()


def parse_config(path):
    data = tomllib.loads(path.read_text())
    if type(data.get("schema_version", 1)) is not int or data.get("schema_version", 1) != 1:
        raise ValueError("unsupported configuration schema_version")
    for key in ("check", "notify", "runtime", "git", "roles", "policy"):
        if key in data and not isinstance(data[key], dict):
            raise ValueError(f"invalid {key} table")
    return data


def user_file():
    return Path(os.getenv("CHARTER_CONFIG") or "~/.config/agent-charter/config.toml").expanduser()


def load(root, overrides=None):
    data = {}
    origins = {}

    def merge(dst, values, source, prefix=""):
        for key, value in values.items():
            name = prefix + key
            if key in dst and isinstance(dst[key], dict) != isinstance(value, dict):
                raise ValueError("invalid " + name + " table")
            if name == "check.retired_subrepos" and isinstance(value, dict):
                raise ValueError("invalid check.retired_subrepos")
            if isinstance(value, dict):
                merge(dst.setdefault(key, {}), value, source, name + ".")
            else:
                dst[key] = value
                origins[name] = source

    def read(path, stack=(), trusted=False):
        path = path.resolve()
        if path in stack or len(stack) > 12:
            raise ValueError("recursive configuration include")
        values = parse_config(path)
        includes = values.pop("include", [])
        for name in [includes] if isinstance(includes, str) else includes:
            child = path.parent / Path(name).expanduser()
            if not trusted and not child.resolve().is_relative_to(root.resolve()):
                raise ValueError("repository include outside root")
            read(child, (*stack, path), trusted)
        if not trusted and (
            "notify" in values or "extra_probes" in values.get("check", {}) or "global_rules_extra" in values
        ):
            raise ValueError("configure notifications, probes and global rules in user config")
        merge(data, values, str(path))

    merge(
        data,
        dict(
            coordinator="coordinator",
            repositories=[],
            git={}, roles={}, policy={},
            runtime=dict(provider="none"),
            notify=dict(driver="none"),
            check=dict(retired_subrepos=[], cutover_date="", memory_max_entries=30, memory_max_bytes=10240, deprecated_memory_tokens=[]),
        ),
        "builtin",
    )
    merge(data, {"roles": DEFAULTS["roles"]}, "builtin")
    for policy in (root / "charter.repo.toml", root / ".charter/repo.toml"):
        if policy.exists():
            if policy.is_symlink() or not policy.resolve().is_relative_to(root.resolve()):
                raise ValueError("unsafe repository configuration")
            values = parse_config(policy)
            checks = values.get("check", {})
            if "extra_probes" in checks:
                raise ValueError("configure probes in user config")
            merge(data, {k: values[k] for k in ("check", "roles", "policy") if k in values}, str(policy))
    local = root / ".charter/config.toml"
    if local.exists():
        if not local.resolve().is_relative_to(root.resolve()):
            raise ValueError("unsafe repository configuration")
        read(local)
    user = user_file()
    if user.exists() or os.getenv("CHARTER_CONFIG"):
        read(user, trusted=True)
    merge(data, overrides or {}, "cli")
    if data["runtime"]["provider"] not in ("none", "orca") or data["notify"]["driver"] not in (
        "none",
        "command",
        "webhook",
        "slack",
        "feishu",
    ):
        raise ValueError("unsupported runtime or notifier")
    if not isinstance(data["repositories"], list) or not all(
        isinstance(p, str) for p in data["repositories"]
    ):
        raise ValueError("repositories must be an array of paths")
    retired = data["check"]["retired_subrepos"]
    if not isinstance(retired, list) or not all(
        isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) for name in retired
    ):
        raise ValueError("invalid check.retired_subrepos")
    cutover(data["check"]["cutover_date"])
    if "notify_since" in data["check"]:
        value = data["check"]["notify_since"]
        try:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("expected check.notify_since as YYYY-MM-DD") from None
    checked_policy(data)
    return data, origins


def checked_policy(data) -> Policy:
    roles = []
    for name, options in data["roles"].items():
        if not isinstance(options, dict):
            raise ValueError("expected role table")
        allowed = options.get("can_review_code", True)
        if type(allowed) is not bool:
            raise ValueError("expected boolean can_review_code")
        def strings(key):
            values = options.get(key, [])
            if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
                raise ValueError("expected role array " + key)
            return tuple(values)
        paths = tuple(p.replace("{package}", __package__.split(".")[0].replace("_", "-"))
                      for p in strings("review_only_paths"))
        roles.append(Role(name, allowed, paths, strings("members"), strings("labels"), strings("writable_paths")))
    kinds = data["policy"].get("kind", {})
    if not isinstance(kinds, dict) or not isinstance(kinds.get("research", {}), dict):
        raise ValueError("expected policy.kind.research table")
    minimum = kinds.get("research", {}).get("min_model_families", 3)
    if type(minimum) is not int or minimum < 1:
        raise ValueError("expected positive min_model_families")
    return Policy(tuple(roles), minimum)


def policy_at(root):
    return checked_policy(load(root)[0])


def config_path(root):
    local = root / ".charter/repo.toml"
    shared = root / "charter.repo.toml"
    return shared if shared.exists() or shared.is_symlink() or not local.exists() else local
