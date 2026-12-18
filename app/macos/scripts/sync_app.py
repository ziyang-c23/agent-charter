"""Transfer a signed Work Switch bundle over one noninteractive SSH session."""

import argparse
import ctypes
import hashlib
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

APP = "Work Switch.app"
BUNDLE_ID = "com.houston.workswitch.mac"
HEADER_SIZE = hashlib.sha256().digest_size * 2 + 1


class RollbackError(OSError):
    """Preserve the old bundle if the filesystem refuses the reverse swap."""


def check_identity(app):
    if app.is_symlink() or not app.is_dir():
        raise ValueError(f"Expected a real bundle at {app}")
    with (app / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    if (info.get("CFBundleIdentifier") != BUNDLE_ID or
            info.get("CFBundleExecutable") != "WorkSwitch" or
            not os.access(app / "Contents/MacOS/WorkSwitch", os.X_OK)):
        raise ValueError(f"Unexpected Work Switch bundle at {app}")


def verify(app):
    check_identity(app)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app],
                   check=True, stdout=sys.stderr)


def digest(stream):
    sha = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        sha.update(chunk)
    return sha.hexdigest().encode("ascii") + b"\n"


def package(source, archive):
    verify(source / APP)
    # Reserve a fixed header so the hash and archive travel in a single stream.
    with archive.open("w+b") as stream:
        stream.seek(HEADER_SIZE)
        subprocess.run(["tar", "-czf", "-", "-C", source, APP],
                       stdout=stream, check=True)
        stream.seek(HEADER_SIZE)
        header = digest(stream)
        stream.seek(0)
        stream.write(header)


def swap(staged, target, existing):
    # Darwin renamex_np swaps two directories in one operation. Never fall
    # back to copying or deleting the old bundle across file systems.
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename_swap, rename_excl = 2, 4
    if rename(os.fsencode(staged), os.fsencode(target), rename_swap if existing else rename_excl):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(target))


def install(archive, destination, relaunch):
    staged = archive.parent / APP
    target = destination / APP
    with archive.open("rb") as stream:
        expected = stream.read(HEADER_SIZE)
        if expected != digest(stream):
            raise ValueError("SHA-256 mismatch")
        stream.seek(HEADER_SIZE)
        subprocess.run(["tar", "-xzf", "-", "-C", archive.parent],
                       stdin=stream, check=True)
    verify(staged)
    if not destination.resolve().is_relative_to(Path.home()):
        raise ValueError("Choose a destination under HOME")
    destination.mkdir(parents=True, exist_ok=True)
    existing = os.path.lexists(target)
    if existing:
        check_identity(target)
    swap(staged, target, existing)
    try:
        verify(target)
    except BaseException:
        if existing:
            try:
                swap(staged, target, True)
            except OSError as error:
                raise RollbackError(f"Rollback failed. Previous bundle retained at {staged}") from error
        else:
            target.rename(staged)
        raise
    if relaunch:
        app = f'application id "{BUNDLE_ID}"'
        subprocess.run(["osascript", "-e", f"if {app} is running then tell {app} to quit",
                        "-e", f"repeat while {app} is running", "-e", "delay 0.2", "-e", "end repeat"],
                       check=True, timeout=20)
        subprocess.run(["open", target], check=True)


def sync(work, args):
    local, remote = args.source_dir, args.remote_dir
    archive = work / "bundle.tar.gz"
    # Only the initiating Mac needs a checkout. Quote every argument for the SSH shell.
    launcher = Path(__file__).resolve().parents[3] / "bin/charter-python"
    command = shlex.join(["/bin/sh", "-c", launcher.read_text(), "charter-python",
                          "-I", "-c", Path(__file__).read_text(),
                          "send" if args.pull else "receive", str(remote), str(int(args.relaunch))])
    ssh = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "--", args.target, command]
    if args.pull:
        with archive.open("wb") as stream:
            subprocess.run(ssh, stdin=subprocess.DEVNULL, stdout=stream, check=True)
        install(archive, local, args.relaunch)
    else:
        if args.build:
            local = work
            builder = os.environ.get("WORK_SWITCH_BUILD_SCRIPT", Path(__file__).with_name("build_app.sh"))
            subprocess.run(["bash", builder], check=True, env=dict(
                os.environ, WORK_SWITCH_INSTALL_APP=str(local / APP)))
        package(local, archive)
        with archive.open("rb") as stream:
            subprocess.run(ssh, stdin=stream, check=True)


def options():
    parser = argparse.ArgumentParser(prog="sync_app.sh", description=__doc__)
    parser.add_argument("--target", required=True, help="Trusted SSH alias")
    parser.add_argument("--source-dir", type=Path, default=Path.home() / "Applications", help="Local directory")
    parser.add_argument("--remote-dir", type=Path, default=Path.home() / "Applications", help="Remote directory")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--pull", action="store_true", help="Receive instead of pushing")
    mode.add_argument("--build", action="store_true", help="Push a fresh build from build_app.sh")
    parser.add_argument("--relaunch", action="store_true", help="Restart the verified destination app")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan without contacting SSH")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._@-]*", args.target):
        parser.error("Invalid SSH target")
    if not args.source_dir.is_absolute() or not args.remote_dir.is_absolute():
        parser.error("Use absolute directories")
    local, remote = args.source_dir / APP, f"{args.target}:{args.remote_dir / APP}"
    if args.pull:
        print(f"pull {remote} -> {local}")
    else:
        print(f"push {'fresh build' if args.build else local} -> {remote}")
    print("codesign -> tar -> SSH -> SHA-256 -> codesign -> atomic install -> codesign" +
          (" -> relaunch" if args.relaunch else ""), flush=True)
    return args


def main():
    # SSH runs this file as python -c, with the archive on stdin or stdout.
    args = options() if "__file__" in globals() else None
    if args and args.dry_run:
        return
    tmp = Path.home() / "tmp"
    tmp.mkdir(exist_ok=True)
    os.environ.update(TMPDIR=str(tmp), COPYFILE_DISABLE="1")
    work = Path(tempfile.mkdtemp(dir=tmp, prefix="work-sync-"))
    keep = False
    try:
        archive = work / "bundle.tar.gz"
        if args:
            sync(work, args)
        elif sys.argv[1] == "send":
            package(Path(sys.argv[2]), archive)
            with archive.open("rb") as stream:
                shutil.copyfileobj(stream, sys.stdout.buffer)
        else:
            with archive.open("wb") as stream:
                shutil.copyfileobj(sys.stdin.buffer, stream)
            install(archive, Path(sys.argv[2]), sys.argv[3] == "1")
    except RollbackError:
        keep = True
        raise
    finally:
        if not keep:
            shutil.rmtree(work)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"{exc.cmd[0]} failed with exit code {exc.returncode}")
    except (OSError, ValueError, plistlib.InvalidFileException, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
