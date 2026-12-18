"""Fail-closed public wire and local file guards."""
import re
import os
import stat
from pathlib import Path

# The output filter also masks truncated values, while R2 needs enough
# evidence to flag an entire ledger file.
BEARER = r"\bBearer\s+"
GOOGLE = r"(?:AIza|ya29[.-])"
MODEL_KEY = "sk-"
GITHUB = "gh[pousr]_"
AWS = "AKIA"
PRIVATE_BEGIN = r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
PRIVATE = re.compile(PRIVATE_BEGIN + r".*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
TOKEN = re.compile(r"(?i)(?:" + "|".join((BEARER, r"(?<![a-z])"+MODEL_KEY, GOOGLE, "ya29", "nap_", GITHUB, AWS))
                   + r")[\w.+/=-]+")

PATTERNS = {name: re.compile(pattern) for name, pattern in {
    "bearer": r"(?i)" + BEARER + r"[A-Za-z0-9_.+/=-]{12,}",
    "google": GOOGLE + r"[a-zA-Z0-9_.-]{12,}",
    "model-key": MODEL_KEY + r"[A-Za-z0-9_-]{20,}",
    "github": GITHUB + r"[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}",
    "gitlab": r"glpat-[A-Za-z0-9_-]{20,}",
    "aws": AWS + r"[0-9A-Z]{16}",
    "slack": r"xox[baprs]-[A-Za-z0-9-]{10,}",
    "private-key": PRIVATE_BEGIN,
    "credential": r"""(?i)(?:api[_-]?key|access[_-]?token|secret|password|bearer)\s*[:=]\s*['"]?[A-Za-z0-9_./+=-]{16,}""",
}.items()}

MAIL = re.compile(r"[\w.+%-]{1,128}@[\w.-]{1,255}\.[a-zA-Z]{2,}")
IP = re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)")
SECRET = re.compile(r"(?i)(?:pass(?:word|wd)|secret|api[_-]?key|access[_-]?token|authorization|"
                    r"credential|private[_-]?key|cookie|^token$|^key$)")
ASSIGNMENT = re.compile(r"""(?i)(?:cookie|password|secret|api[_-]?key|token|passwd|authorization)["']?\s*[:=]\s*"""
                        r"""(?:"[^"]*"|'[^']*'|[^\s,;]+)""")
RULES = tuple(PATTERNS.values())


def _private(info):
    return (stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_uid == os.getuid() and info.st_nlink == 1)


def check_0600_file(path):
    try:
        target = Path(path).absolute()
        return not any(parent.is_symlink() for parent in target.parents) and _private(target.lstat())
    except OSError:
        return False


def private_file(path):
    """Validate again on the descriptor before reading even one byte."""
    if not check_0600_file(path):
        raise PermissionError("requires an owner-only regular file (0600)")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not _private(os.fstat(fd)):
            raise PermissionError("file permissions changed")
        return os.fdopen(fd, encoding="utf8")
    except BaseException:
        os.close(fd)
        raise


def public_fields(fields):
    if any(SECRET.search(key) for key in fields):
        raise ValueError("unexpected private field")
    return fields


def validate_wire(wire):
    if any(pattern.search(wire) for pattern in (MAIL, TOKEN, PRIVATE, IP, ASSIGNMENT, *RULES)):
        raise ValueError("unexpected private data")
