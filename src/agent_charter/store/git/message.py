"""Validate a commit message against the index selected by Git."""

import os
from pathlib import Path
import re
import sys

from .install import run

SCISSORS = "# ------------------------ >8 ------------------------"
EXEMPT = ("Merge ", "Revert ", "fixup!", "squash!", "amend!")
PREFIX = re.compile(r"^[a-z][\w-]*(?:\([^()]*\))?!?:\s*", re.I)
PLACEHOLDERS = {
    "wip", "fix", "update", "test", "misc", "tmp", "temp", "changes", "change",
    "stuff", "draft", "save", "commit", "cleanup", "minor", "nit", "asdf", "todo",
    "work in progress", "small fix", "quick fix", "bug fix",
}


def message_lines(text):
    lines = []
    for line in text.splitlines():
        if line.rstrip() == SCISSORS:
            break
        if not line.startswith("#") and (lines or line.strip()):
            lines.append(line.strip())
    while lines and not lines[-1]:
        lines.pop()
    return lines


def substantial(numstat):
    # Without -z Git quotes tabs and newlines in filenames, including renames.
    files = lines = 0
    for row in numstat.split("\n"):
        if row:
            files += 1
            added, deleted, _ = row.split("\t", 2)
            lines += sum(int(n) for n in (added, deleted) if n != "-")
    return files >= 5 or lines >= 150


def reject(reason):
    print(f"FAIL commit-msg: {reason} Emergency override: ALLOW_COMMIT_MSG=1.", file=sys.stderr)
    return 1


def commit_msg(args):
    if os.getenv("ALLOW_COMMIT_MSG") == "1":
        return 0
    if len(args) != 1:
        return reject("Provide one commit message file.")
    try:
        lines = message_lines(Path(args[0]).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return reject("Cannot read commit message file.")
    if not lines:
        return reject("Empty message. Describe the change in the subject.")
    subject = lines[0]
    if subject.startswith(EXEMPT):
        return 0
    description = PREFIX.sub("", subject).strip()
    normalized = " ".join(description.lower().split())
    end = len(normalized)
    while end and not normalized[end - 1].isalnum():
        end -= 1
    normalized = normalized[:end]
    if not normalized or normalized in PLACEHOLDERS or len(description) < 10:
        return reject("Write a descriptive subject of at least 10 characters after any prefix.")
    if len(subject) > 120:
        return reject("Subject exceeds 120 characters. Move details into the body.")
    if len(subject) > 72:
        print("WARN commit-msg: Aim for a subject of 72 characters or fewer.", file=sys.stderr)
    if len(lines) < 3 or lines[1]:
        diff = run("git", "diff", "--cached", "--numstat", cwd=Path.cwd())
        if diff.returncode:
            return reject("Cannot inspect staged changes.")
        if substantial(diff.stdout):
            return reject("After the subject add a blank line and a brief body explaining why or key changes.")
    return 0
