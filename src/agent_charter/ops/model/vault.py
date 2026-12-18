"""Private files and process-local output boundary. Never interpolate secrets in errors."""
import fcntl
import hashlib
import json
import os
import stat
import subprocess
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from agent_charter.foundation.paths import CACHE, config, HISTORY, PRIVATE_SOURCE as SOURCE, SNAPSHOT, SYNC_FAILURE, CONNECTION
from agent_charter.foundation.redact import private_file, redact_obj

ACCOUNT = "865F76D2-C0ED-4F32-969E-478C140AB592"
KNOWN = set()


class Failure(Exception):
    """Only fixed, non-sensitive reason codes cross the CLI boundary."""


def cache(name):
    return Path(CACHE).expanduser() / name


def service_id(raw):
    ident = str(UUID(raw)).upper()
    if ident == ACCOUNT:
        raise Failure("reserved_id")
    return ident


def secret_path(ident):
    name = ACCOUNT if ident == ACCOUNT else service_id(ident)
    return config(Path("credentials") / (name + ".secret"))


def remove_secret(ident):
    replace(secret_path(ident), None)


def directory(path, create=False):
    home = Path.home()
    current = home
    if home.is_symlink():
        raise PermissionError
    for part in path.relative_to(home).parts:
        if part in (".", ".."):
            raise PermissionError
        current /= part
        if create:
            current.mkdir(mode=0o700, exist_ok=True)
        info = current.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise PermissionError
        if current.name == "credentials" and stat.S_IMODE(info.st_mode) != 0o700:
            raise PermissionError


@contextmanager
def locked(shared=False):
    """Keep source validation and cache reads in the same generation as credential selection."""
    folder = cache(".")
    if shared and not folder.exists():
        # A first read must not create the cache. Discard the result if a writer appeared.
        yield
        if folder.exists():
            raise BlockingIOError
        return
    directory(folder, not shared)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def read(path, default=None):
    try:
        directory(path.parent)
        path.lstat()
    except FileNotFoundError:
        return default
    with private_file(path) as stream:
        value = stream.read()
        return default if path.parent.name == "credentials" and value == "" else value


def replace(path, value):
    directory(path.parent, True)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    tmp = uuid4().hex
    try:
        old = read(path)
        if value is None:
            if old is not None:
                os.unlink(path.name, dir_fd=fd)
            return
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with os.fdopen(out, "w", encoding="utf8") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(value)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path.name, src_dir_fd=fd, dst_dir_fd=fd)
        except BaseException:
            os.unlink(tmp, dir_fd=fd)
            raise
    finally:
        os.close(fd)


def secret(value):
    if not isinstance(value, str) or not value.strip() or any(c.isspace() for c in value.strip()):
        raise Failure("invalid_secret")
    value = value.strip()
    KNOWN.add(value)
    return value


def key(ident):
    return secret(read(secret_path(service_id(ident))))


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def masked(value):
    return "••••" + (value[-4:] if len(value) > 4 else "")


def copy(value):
    subprocess.run(["/usr/bin/pbcopy"], input=value, text=True, check=True, timeout=5,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return dict(masked=masked(value))


def clean(value):
    if isinstance(value, str):
        for raw in sorted(KNOWN.copy(), key=len, reverse=True):
            if raw == value or len(raw) >= 5:
                value = value.replace(raw, "[redacted]")
    elif isinstance(value, dict):
        return {clean(str(k)): clean(v) for k, v in value.items()}
    elif isinstance(value, list):
        return [clean(v) for v in value]
    return value


def public(value):
    return redact_obj(clean(value))


def encode(value):
    return json.dumps(public(value), ensure_ascii=False, allow_nan=False)


def load(name, default=None):
    raw = read(cache(name))
    return default if raw is None else json.loads(raw)


def save(name, data):
    replace(cache(name), encode(data))


def billing_source(auth, coding_key=None):
    """Only the control plane sees this digest, never the observer or JSON responses."""
    if auth:
        if not auth.get("userID"):
            return None
        return fingerprint(f"account:{auth['userID']}:{auth['token']}")
    if coding_key:
        return fingerprint("coding:" + coding_key)
    return None


def connection(origin, state):
    # Public address and state only. No account identifier or billing fingerprint.
    if origin:
        save(CONNECTION, dict(origin=origin, state=state))
    else:
        replace(cache(CONNECTION), None)


CATALOG = "platform-catalog.json"


def clear_billing():
    for name in (CONNECTION, SNAPSHOT, CATALOG, HISTORY, SOURCE, SYNC_FAILURE):
        replace(cache(name), None)


def bound_to(source):
    try:
        return bool(source) and load(SOURCE) == source
    except json.JSONDecodeError:
        return False


def retain_billing(source):
    if not bound_to(source):
        clear_billing()
