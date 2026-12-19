import os
import stat
from pathlib import Path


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
