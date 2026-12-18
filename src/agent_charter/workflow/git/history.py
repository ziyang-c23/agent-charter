"""Check tracked paths against the versioned ignore rules in each commit."""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def repository_env():
    local_vars = subprocess.check_output(
        ["git", "rev-parse", "--local-env-vars"], text=True
    ).splitlines()
    return {key: value for key, value in os.environ.items() if key not in local_vars}


def ignored_paths(commit, clean_env):
    tree = subprocess.check_output(["git", "ls-tree", "-rz", commit])
    paths = []
    home_tmp = Path.home() / "tmp"
    home_tmp.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="charter-history-", dir=home_tmp) as directory:
        subprocess.run(
            ["git", "init", "-q", "--template=", directory], env=clean_env, check=True
        )
        for entry in tree.split(b"\0"):
            if not entry:
                continue
            metadata, path = entry.split(b"\t", 1)
            mode, _, object_id = metadata.split()
            paths.append(path)
            if path.rsplit(b"/", 1)[-1] != b".gitignore" or mode not in (b"100644", b"100755"):
                continue
            target = Path(directory, os.fsdecode(path))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(subprocess.check_output(["git", "cat-file", "blob", object_id]))
        result = subprocess.run(
            [
                "git", "-C", directory, "-c", "core.excludesFile=" + os.devnull,
                "check-ignore", "--no-index", "--stdin", "-z",
            ],
            env=clean_env,
            input=b"".join(path + b"\0" for path in paths),
            stdout=subprocess.PIPE,
        )
        if result.returncode not in (0, 1):
            result.check_returncode()
        return result.stdout


def main(revisions):
    clean_env = repository_env()
    commits = subprocess.check_output(["git", "rev-list", revisions], text=True)
    for commit in commits.splitlines():
        matches = ignored_paths(commit, clean_env)
        if matches:
            print(f"The outgoing commit {commit} tracks paths ignored by its own rules.", file=sys.stderr)
            for path in matches.rstrip(b"\0").split(b"\0"):
                print(f"  {os.fsdecode(path)!r}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
