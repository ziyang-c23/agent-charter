"""Argument tree and stable process exit codes."""
import argparse
from pathlib import Path

from agent_charter import __version__
from agent_charter.core import rules
from agent_charter.store import schedules
from agent_charter.store.ledger import item, slug, valid_date


EXIT_OK = 0
EXIT_FAILED = 1
EXIT_ERROR = 2
EXIT_STALE = 3
EXIT_ALREADY_EXISTS = 3


def nonempty(value):
    if not value.strip():
        raise ValueError("empty value")
    return value


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise ValueError("negative limit")
    return number


class CharterParser(argparse.ArgumentParser):
    def parse_known_args(self, args=None, namespace=None):
        parsed, extra = super().parse_known_args(args, namespace)
        if getattr(parsed, "cmd", "") == "log" and extra and not any(t.startswith("-") for t in extra):
            parsed.words.extend(extra)
            extra = []
        return parsed, extra


def parser():
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("--version", action="version", version=__version__)
    p = CharterParser(prog="charter", parents=[common], epilog=(
        f"Exit codes: {EXIT_OK} success, {EXIT_FAILED} blocked or failed, "
        f"{EXIT_ERROR} arguments, parsing or ledger I/O, "
        f"{EXIT_STALE} stale matches with --fail-on-stale, {EXIT_ALREADY_EXISTS} resource already exists."))
    p.add_argument("--date", type=valid_date, dest="default_day", help="ledger date (YYYY-MM-DD)")
    common.add_argument("--date", type=valid_date, help="ledger date (YYYY-MM-DD)")
    p.add_argument("--root", action="append", type=nonempty, dest="initial_roots", metavar="DIR", default=[],
        help="workspace directory")
    common.add_argument("--root", action="append", type=nonempty, metavar="DIR", help="workspace directory")
    cmds = p.add_subparsers(dest="domain", required=True, parser_class=argparse.ArgumentParser)
    group = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    group.add_argument("--version", action="version", version=__version__)
    group.add_argument("--date", type=valid_date, help="ledger date (YYYY-MM-DD)")
    group.add_argument("--root", action="append", type=nonempty, dest="group_roots", metavar="DIR",
        help="workspace directory")

    from . import git
    domains = {}
    for name, desc in (("task", "Manage tasks and delivery evidence"),
                       ("decide", "Record and search immutable decisions"),
                       ("setup", "Initialize repositories and inspect policy")):
        node = cmds.add_parser(name, parents=[group], help=desc)
        domains[name] = node.add_subparsers(required=True, parser_class=argparse.ArgumentParser)
    git_commands = git.register(cmds.add_parser("git", help="Protect and integrate local changes"))
    def cmd(name, help):
        domain = ("setup" if name in ("init", "install", "doctor", "docs", "render")
                  else "decide" if name in ("decide", "priors", "harvest")
                  else "task")
        word = {"decide": "add", "priors": "search"}.get(name, name)
        parent = common
        if name == "schedule":
            parent = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
            parent.add_argument("--root", action="append", dest="schedule_roots", help="workspace directory")
            parent.add_argument("--date", type=valid_date, help="ledger date")
            parent.add_argument("--version", action="version", version=__version__)
        options = {"aliases": ["list"]} if name == "priors" else {}
        node = domains[domain].add_parser(word, parents=[parent], help=help, description=help, **options)
        node.set_defaults(cmd=name)
        return node

    init=cmd("init", "Create a ledger and its board")
    for flag in ("with-hooks","hub","link-user-config","claude-md","update-agents"):
        init.add_argument("--"+flag,action="store_true",help=flag.replace("-"," "))
    init.add_argument("--coordinator",type=slug,default="coordinator",help="hub coordinator id")
    ignores=init.add_mutually_exclusive_group()
    for flag in ("gitignore","exclude","track"):
        ignores.add_argument("--"+flag,action="store_true",help=flag.replace("-"," "))
    install=cmd("install","Install CLI, skill and global rules")
    for flag in ("no-global-rules","check"):
        install.add_argument("--"+flag,action="store_true",help=flag.replace("-"," "))
    install.add_argument("--targets",nargs="+",help="host list (agents, codex, claude, gemini)")
    cmd("doctor","Inspect installation and configuration").add_argument("--json",action="store_true",help="emit JSON")
    docs=cmd("docs","Read policy and reference material")
    docs.add_argument("action",choices=("show","rules","export"),help="documentation action")
    docs.add_argument("topic",nargs="?",default="SKILL",help="reference name")
    docs.add_argument("--json",action="store_true",help="emit JSON")
    render = cmd("render", "Render workspace instructions")
    render.add_argument("--scan-dir", type=Path, help="inspect repositories below a directory")
    render.add_argument("--check", action="store_true", help="compare without writing")
    render.add_argument("--claude-md", action="store_true", help="also generate CLAUDE.md")
    init.add_argument(
        "--force", action="store_true",
        help="refresh an existing board")
    start = cmd("start", "Open a manual task")
    start.add_argument("item", type=item, help="run ID, e.g. 42 or item42")
    start.add_argument("--owner", type=slug, required=True, help="responsible member")
    start.add_argument("--title", type=nonempty, required=True, help="task title")
    start.add_argument("--done-means", default="", help="acceptance criteria")
    pull = cmd("sync", "Import or refresh an Orca item")
    pull.add_argument("provider", help="item source (orca)")
    pull.add_argument("ref", help="Orca number, e.g. 42 or item42")
    pull.add_argument("--watchdog", metavar="UPDATED_AT", type=nonempty,
                      help="poll only the current state of an existing run and return JSON")
    pull.add_argument("--touch", action="store_true", help="refresh updated_at even without new events")
    pull.add_argument("--owner", type=slug, help="registered owner for a new run")
    pull.add_argument("--bot", type=slug, help="member credited for updates (default: owner)")
    for create in (start, pull):
        create.add_argument("--kind", choices=("code", "research", "doc", "ops"), help="task category")
        create.add_argument("--research-model", action="append", help="actual research model (repeatable)")
        create.add_argument("--branch", type=nonempty, help="reserve this branch")
        create.add_argument("--reviewer", type=slug, help="registered independent reviewer")
        create.add_argument("--require-review", action="store_true", help="start with review pending")
    handoff = cmd("handoff", "Transfer an open task to a member")
    handoff.add_argument("--to", type=slug, required=True, help="new assignee")
    handoff.add_argument("--status", choices=rules.OPEN, help="record this state")
    handoff.add_argument("--bot", type=slug, help="member credited with this action")
    handoff.add_argument("--take-owner", action="store_true", help="also transfer ownership")
    for command in (start, pull, handoff):
        command.add_argument("--lock", action="append", help="comma-separated exclusive tags (repeatable)")
    for name in ("show", "verify"):
        node = cmd(name, "Read task state" if name == "show" else "Run committed verification commands")
        node.add_argument("item", type=item, help="task ID")
        node.add_argument("--json", action="store_true", help="emit JSON")
    node.add_argument("--checkout", type=Path, help="independent repository checkout to verify")
    verify = git_commands.add_parser("verify-merge", parents=[common], help="Verify the exact reviewed commit before merging")
    verify.add_argument("item", type=item, help="run ID, e.g. 42 or item42")
    verify.add_argument("--commit", required=True, help="delivery commit SHA")
    verify.add_argument("--subrepo", help="independent repository name")
    review = cmd("review", "Record an independent review and fingerprints")
    review.add_argument("--role-override-reason",type=nonempty,help="justify references-only exception")
    review.add_argument("--finding", action="append", default=[], help="severity:location:kind:remedy")
    review.add_argument("--findings-file", type=Path, help="JSON array of findings")
    review.add_argument("--by", type=slug, required=True, help="member recording their own review")
    review.add_argument("--verdict", choices=("pass", "reject"), required=True, help="review decision")
    review.add_argument("--commit", type=nonempty, help="record the reviewed SHA (40 hex digits)")
    review.add_argument("--author-model", type=nonempty, metavar="MODEL", help="model used by the author")
    review.add_argument("--reviewer-model", type=nonempty, metavar="MODEL", help="model used by the reviewer")
    review.add_argument("--model-exempt", type=nonempty, metavar="REASON",
                        help="record a model exception (does not authorize self-review)")
    for command in (handoff, review):
        command.add_argument("item", type=item, help="run ID, e.g. 42 or item42")
        command.add_argument("--note", default="", help="context for the entry")
    log = cmd("log", "Append a journal or task entry")
    log.add_argument("words", nargs="+", help="optional item followed by a quoted message")
    log.add_argument("--item", type=item, help="attach the entry to this run")
    log.add_argument("--bot", type=slug, required=True, help="member credited with this action")
    decision = cmd("decide", "Record an immutable project decision")
    decision.add_argument("--paths", action="append", type=nonempty, help="related path glob (repeatable)")
    cmd("harvest", "Index decision trailers from Git").add_argument("--json", action="store_true", help="emit JSON")
    decision.add_argument("--slug", type=slug, required=True, help="unique decision identifier")
    for field in ("title", "conclusion", "why"):
        decision.add_argument("--"+field, type=nonempty, required=True, help="decision " + field)
    decision.add_argument("--impact", default="", help="affected work")
    decision.add_argument("--owner", type=slug, default="boss", help="responsible member")
    decision.add_argument("--lesson", type=nonempty, help="reusable lesson recorded after Impact")
    decision.add_argument("--supersedes", type=slug, help="replace an existing local decision by slug")
    priors = cmd("priors", "Search earlier decisions")
    brief = cmds.add_parser("next", parents=[common], help="Recommend actions or show workspace context")
    brief.set_defaults(cmd="next")
    views = brief.add_mutually_exclusive_group()
    for name in ("brief", "board", "stale", "export"):
        views.add_argument("--" + name, action="store_const", dest="cmd", const=name, help="show " + name)
    brief.add_argument("--no-orca", action="store_true", help="skip external discovery during export")
    brief.add_argument("--only", default="ledger,runtime", help="export ledger and/or runtime")
    brief.add_argument("--item", type=item, help="add the first workspace run title and Done Means to the query")
    brief.add_argument("--stale-minutes", type=nonnegative, default=rules.STALE_MINUTES,
        help="idle minutes for active runs (0 disables)")
    for command in (decision, priors, brief):
        command.add_argument("--tags", action="append", default=[], help="comma-separated tags (repeatable)")
    for command in (priors, brief):
        command.add_argument("query", nargs="?", default="", help="search decisions in English or Chinese")
        command.add_argument("--strict-tags", action="store_true", help="require all requested tags")
        command.add_argument("--exclude-repo", action="append", type=nonempty, default=[], metavar="NAME",
            help="exclude this directory name")
        command.add_argument("--include-superseded", action="store_true", help="also search replaced decisions")
        command.add_argument("--limit", type=nonnegative, default=5, help="positive result count (default 5)")
        command.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    close = cmd("close", "Preview or record delivery and notification")
    close.add_argument("item", type=item, help="run ID, e.g. 42 or item42")
    for field in ("summary","evidence"):
        close.add_argument("--"+field, help="required unless using --dry-run")
    for command in (start, pull, handoff, review, close):
        command.add_argument("--author", type=slug, help="registered author (defaults to owner)")
    for command in (review, close):
        command.add_argument("--verify-exempt", type=nonempty, help="record a verification exception")
        command.add_argument("--subrepo-commit", action="append", default=[], metavar="NAME=FULL_SHA",
            help="independent repository fingerprint (repeatable)")
        command.add_argument("--artifact-sha256", help="artifact digest (64 hex digits, optional sha256: prefix)")
    close.add_argument("--notify",choices=("auto","none"),default="auto",help="select delivery policy")
    close.add_argument("--notify-receipt", help="completion notice channel:receipt_id")
    close.add_argument("--notify-exempt", help="reason no external completion notice is needed")
    close.add_argument("--dry-run", action="store_true", help="read-only readiness check")
    close.add_argument("--match-reviewed", action="store_true",
                       help="bind all fingerprints from an independent L3 pass and verify current Git HEADs")
    close.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    close.add_argument("--bot", type=slug, help="member credited with this action")
    close.add_argument("--commit", type=nonempty, help="delivery commit SHA")
    close.add_argument("--exempt", help="reason for independent review exemption")
    member = cmds.add_parser("team",parents=[group],help="Manage the roster and role files")
    member.set_defaults(cmd="member")
    actions = member.add_subparsers(dest="action", required=True)
    actions.add_parser("init",parents=[common],help="Create a roster")
    actions.add_parser("mark-former",parents=[common],help="Preserve historical membership").add_argument("id",type=slug,help="member id")
    add = actions.add_parser("add", parents=[common], help="Register a member")
    edit = actions.add_parser("set", parents=[common], help="Update a member profile")
    for command in (add, edit):
        command.add_argument("id", type=slug, help="target identifier")
        for field in ("name", "role"):
            command.add_argument("--" + field, type=nonempty, required=command is add, help="member " + field)
        for field in ("engine", "model", "orca-bot", "profile"):
            command.add_argument("--" + field, help="member " + field)
    edit.add_argument("--status", choices=("active", "inactive","former"), help="record this state")
    actions.add_parser("list", parents=[common], help="Show members and activity").add_argument(
        "--json", action="store_true",
        help="emit machine-readable JSON")
    discover = actions.add_parser("sync-orca", aliases=["sync"],parents=[common], help="Compare or update the roster from Orca")
    for action in (add,edit,discover):
        action.add_argument("--runtime",choices=("none","orca"),help="optional bot runtime")
    discover.add_argument("--dry-run", action="store_true", help="preview roster changes")
    discover.add_argument("--add-missing", action="store_true", help="register unmatched bots")
    discover.add_argument("--json", action="store_true", help="emit JSON")
    discover.add_argument("--match-prefix", type=nonempty, help="restrict discovered names by prefix")
    actions.add_parser("retire", parents=[common], help="Mark a member inactive").add_argument(
        "id", type=slug,
        help="target identifier")
    schedule = cmd("schedule", "Manage recurring checks and results").add_subparsers(dest="action", required=True)
    add = schedule.add_parser("add", parents=[common], help="Register a periodic check")
    add.add_argument("id", type=slug, help="target identifier")
    add.add_argument("--owner", type=slug, required=True, help="responsible member")
    for field in ("every", "max-age"):
        add.add_argument("--" + field, required=True, metavar="DURATION", help="positive duration, e.g. 15m, 2h, 7d")
    add.add_argument("--check", help="script path relative to .charter/ or the repository")
    add.add_argument("--desc", default="", help="check description")
    schedule.add_parser("list", parents=[common], help="Read heartbeat health").add_argument(
        "--json", action="store_true",
        help="emit machine-readable JSON")
    for action in ("enable", "disable"):
        schedule.add_parser(action, parents=[common], help=action.capitalize() + " heartbeat monitoring").add_argument(
            "id", type=slug,
            help="target identifier")
    heartbeat = schedule.add_parser("heartbeat", parents=[common], help="Record a check result")
    heartbeat.add_argument("id", type=slug, help="target identifier")
    heartbeat.add_argument("--bot", type=slug, required=True, help="member credited with this action")
    heartbeat.add_argument("--status", choices=schedules.STATUSES, required=True, help="record this state")
    heartbeat.add_argument("--note", default="", help="context for the entry")
    stale = brief
    stale.add_argument("--include-auto-blocked", action="store_true",
                       help="also list watchdog-blocked runs separately, regardless of idle time")
    stale.add_argument("--minutes", type=nonnegative, default=rules.STALE_MINUTES,
        help="positive inactivity threshold in minutes")
    stale.add_argument("--fail-on-stale", action="store_true",
                       help=f"exit {EXIT_STALE} on matches, 0 if none, "
                            f"{EXIT_ERROR} on argument, runtime or ledger parsing errors")
    stale.add_argument("--include-blocked", action="store_true", help="include idle blocked runs in stale matches")
    check = cmds.add_parser("check", parents=[common], help="Audit ledger integrity and workload")
    check.set_defaults(cmd="check")
    modes = check.add_mutually_exclusive_group()
    for name in ("watch", "hygiene"):
        modes.add_argument("--" + name, action="store_const", dest="cmd", const=name, help="run " + name)
    check.add_argument("--minutes", type=nonnegative, default=None, help="watch inactivity threshold")
    check.add_argument("--rules", help="comma-separated audit rules R1 through R11 or W1 through W6")
    check.add_argument("--all-history", action="store_true", help="include legacy review warnings")
    for command in (discover, check):
        command.add_argument("--bots-dir", type=Path, metavar="DIR", help="local Orca bot metadata directory")
    check.add_argument("--stale-minutes", type=nonnegative, default=rules.STALE_MINUTES,
        help="idle minutes for active runs (0 disables)")
    check.add_argument("--wip-limit", type=nonnegative, default=3, help="maximum concurrent tasks per assignee")
    check.add_argument("--blocked-hours", "--stale-hours", dest="stale_hours", type=nonnegative,
                       default=24, help="mark blocked runs stale after this many hours (default 24)")
    check.add_argument("--fix-safe", action="store_true", help="refresh only a missing or stale R5 BOARD.md")
    check.add_argument("--all-bots", action="store_true",
                       help="reconcile open items across all bots (requires --orca-sync)")
    check.add_argument("--orca-sync", action="store_true", help="compare Orca items and roster")
    check.add_argument("--strict-orca", action="store_true", help="fail on incomplete Orca discovery")
    check.add_argument("--json", action="store_true", help="emit JSON")
    for command in (check, stale):
        command.add_argument("--with-runtime", action="store_true", help="add process and service observations")
    for command in (check, stale, priors):
        command.add_argument("--scan-dir", metavar="DIR", type=nonempty,
                             help="scan immediate children with .charter/; combine with repeated --root")
    return p
