"""Common file guards and collection errors."""
from agent_charter.foundation.paths import setting
import sqlite3
import subprocess
from pathlib import Path
from agent_charter.foundation.redact import observed_path


MAX_BYTES = 2 ** 20
DAY = 86400


def location(variable, default):
    return Path(setting(variable) or default).expanduser()


class NotConfigured(Exception):
    """An optional source has neither an explicit path nor a default file."""


def optional_file(variable, default):
    path = location(variable, default)
    try:
        path.lstat()
    except FileNotFoundError:
        if setting(variable):
            raise
        raise NotConfigured from None
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected regular file")
    return observed_path(path)


def failure_kind(exc):
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return "timeout"
    if isinstance(exc, (ValueError, TypeError, KeyError, AttributeError, OverflowError, sqlite3.DatabaseError)):
        return "parse_error"
    return "read_error"
