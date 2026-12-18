"""Read layered TOML without executing repository configuration."""

import os
import re
import tomllib
from datetime import datetime
from pathlib import Path


def cutover(value):
    """A bare calendar day starts at local midnight."""
    if value == "":
        return None
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\d(?:T\d\d:\d\d:\d\d(?:Z|[+-]\d\d:[0-5]\d))?", value
    ):
        raise ValueError("expected check.cutover_date as YYYY-MM-DD or ISO seconds with offset")
    return datetime.fromisoformat(value).astimezone()


def user_file():
    return Path(os.getenv("CHARTER_CONFIG") or "~/.config/agent-charter/config.toml").expanduser()


def load(root, overrides=None):
    data = {}
    origins = {}

    def merge(dst, values, source, prefix=""):
        for key, value in values.items():
            name = prefix + key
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
        values = tomllib.loads(path.read_text())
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
            git={},
            runtime=dict(provider="none"),
            notify=dict(driver="none"),
            check=dict(retired_subrepos=[], cutover_date="", memory_max_entries=30, memory_max_bytes=10240, deprecated_memory_tokens=[]),
        ),
        "builtin",
    )
    for policy in (root / "charter.repo.toml", root / ".charter/repo.toml"):
        if policy.exists():
            if policy.is_symlink() or not policy.resolve().is_relative_to(root.resolve()):
                raise ValueError("unsafe repository configuration")
            checks = tomllib.loads(policy.read_text()).get("check", {})
            if "extra_probes" in checks:
                raise ValueError("configure probes in user config")
            merge(data, {"check": checks}, str(policy))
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
    return data, origins
