"""Per-command read views. Never reuse a context after a ledger mutation."""
from agent_charter.store.paths import ledger
from agent_charter.store.ledger import shared_read
import os
from functools import cached_property
from pathlib import Path

from agent_charter.engine.ledger_snapshot import LedgerSnapshot
from agent_charter.store import members
from agent_charter.core import rules
from agent_charter.store import schedules
from agent_charter.store import ledger as store


class WorkspaceContext:
    def __init__(self, base):
        self.base = base
        self._bytes = {}
        self._parsed = {}
        self._verified = {}
        self.audit_errors = None

    @classmethod
    def capture(cls, root, *, audit, roster_only=False):
        # Release the directory lock before any Git, Orca or endpoint calls.
        with shared_read(root):
            ctx = cls(ledger(root))
            if audit:
                ctx.audit_errors = {}
            _ = ctx.members
            if roster_only:
                return ctx
            _ = ctx.runs
            if audit:
                _ = ctx.schedules, ctx.decisions, ctx.journal_latest
                for path in ctx.md_files:
                    ctx.raw(path)
            return ctx

    def raw(self, path):
        if path not in self._bytes:
            if path.is_symlink() or any(p.is_symlink() for p in path.parents if p.is_relative_to(self.base)):
                raise ValueError("unexpected symlink in .charter/")
            self._bytes[path] = path.read_bytes()
        return self._bytes[path]

    def read(self, path):
        if path not in self._parsed:
            raw = store.parse(self.raw(path).decode().replace("\r\n", "\n"))
            try:
                self._parsed[path] = store.check(raw, path)
            except ValueError as exc:
                # Only the read-only auditor retains invalid rows to explain drift.
                if self.audit_errors is None:
                    raise
                self.audit_errors[path] = str(exc)
                self._parsed[path] = raw.fields, raw.body
        return self._parsed[path]

    @cached_property
    def md_files(self):
        def fail(error):
            raise error
        return sorted(Path(directory) / name
                      for directory, _, files in os.walk(self.base, onerror=fail)
                      for name in files if name.endswith(".md"))

    @cached_property
    def runs(self):
        return store.records(self.base, reader=self.read)

    @cached_property
    def decisions(self):
        return {p: self.read(p) for p in sorted((self.base / "decisions").glob("*.md"))}

    @cached_property
    def members(self):
        return members.registry(self.base, reader=self.raw)

    @cached_property
    def schedules(self):
        return schedules.snapshot(self.base, reader=self.raw)

    @cached_property
    def journal_latest(self):
        recent = {}
        for bot in sorted((self.base / "journal").glob("*")):
            paths = sorted(bot.glob("*.md"))
            if paths:
                path = paths[-1]
                _, body = self.read(path)
                entries = [line[2:] for line in body.splitlines() if line.startswith("- ")]
                recent[bot.name] = (path.stem, entries[-1] if entries else "")
        return recent

    @cached_property
    def board(self):
        return LedgerSnapshot(self)

    @cached_property
    def git_worktrees(self):
        try:
            listing = store.git(self.base.parent, "worktree", "list", "--porcelain")
        except FileNotFoundError:
            return []
        if listing.returncode:
            return []
        return [dict(line.partition(" ")[::2] for line in block.splitlines())
                for block in listing.stdout.strip().split("\n\n")]

    @cached_property
    def primary_status(self):
        return store.git(Path(self.git_worktrees[0]["worktree"]), "status", "--porcelain",
                         "-uno", "--", ".", ":(exclude).charter/")

    def verify_commits_batch(self, shas):
        shas = list(shas)
        pending = sorted({sha for sha in shas if rules.SHA.fullmatch(sha)} - self._verified.keys())
        if pending:
            result = store.git(self.base.parent, "cat-file", "--batch-check",
                               input="".join(sha + "^{commit}\n" for sha in pending))
            lines = result.stdout.splitlines()
            if result.returncode or len(lines) != len(pending):
                raise ValueError("cannot verify commits")
            for sha, line in zip(pending, lines):
                parts = line.split()
                self._verified[sha] = (len(parts) == 3 and parts[1] == "commit"
                                       and parts[0].startswith(sha.lower()))
        return {sha: self._verified.get(sha, False) for sha in shas}
