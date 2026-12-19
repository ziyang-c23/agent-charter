from pathlib import Path
from .ledger import atomic_write


def create_file(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)


def backup(path):
    import shutil

    for i in range(1000):
        target = path.with_name(path.name + (".bak" if not i else f".bak.{i}"))
        if not target.exists() and not target.is_symlink():
            shutil.copy2(path, target, follow_symlinks=False)
            return
    raise ValueError("too many backups")


def replace(dst, src):
    if isinstance(src, Path) and not src.exists():
        raise ValueError(f"missing source {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink() or dst.exists():
        if not dst.is_symlink() and dst.is_dir():
            raise ValueError(f"preserving directory {dst}")
        backup(dst)
    if isinstance(src, bytes):
        atomic_write(dst, src)
        if src.startswith(b"#!"):
            dst.chmod(0o755)
    else:
        from uuid import uuid4

        tmp = dst.with_name("." + uuid4().hex)
        tmp.symlink_to(src)
        tmp.replace(dst)
