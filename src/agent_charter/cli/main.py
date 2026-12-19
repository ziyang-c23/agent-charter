"""Dispatch governance commands."""
from agent_charter.store.paths import ledger
import json
from pathlib import Path
from agent_charter.store.config import load
import sys
from datetime import datetime

from agent_charter.engine import gates
from agent_charter.engine import task as runs
from agent_charter.engine.board import snapshot
from agent_charter.cli.inspect import inspect_roots, search
from agent_charter.engine.router import discover, single_root
from agent_charter.cli.parser import parser, EXIT_OK, EXIT_FAILED, EXIT_ERROR, EXIT_STALE, EXIT_ALREADY_EXISTS
from agent_charter.cli.render import print_report
from agent_charter.cli.write import write
from agent_charter.engine.context import WorkspaceContext, shared_read
from agent_charter.store.ledger import item, exclusive, transaction


__all__ = ["main", "parser", "EXIT_OK", "EXIT_FAILED", "EXIT_ERROR", "EXIT_STALE", "EXIT_ALREADY_EXISTS"]


def preview_close(base, a):
    report = runs.preview_close(WorkspaceContext(base), a)
    if a.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print_report(report)
    return EXIT_FAILED if report["blocking"] else EXIT_OK


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if argv is None and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    # argparse can echo user input, including invalid paths, before dispatch.
    from contextlib import redirect_stderr
    from .render import SafeErrors
    errors = SafeErrors(sys.stderr)
    try:
        with redirect_stderr(errors):
            return dispatch(args, standalone=argv is None)
    finally:
        errors.flush()


def dispatch(argv, *, standalone=False):
    cli = parser()
    a, extra = cli.parse_known_args(argv)
    if a.domain == "git" and extra:
        cli.error("unexpected git arguments")
    if a.domain == "git" and a.command != "verify-merge":
        from .git import dispatch as git_dispatch
        return git_dispatch(a, cli)
    if a.domain == "git":
        a.cmd = a.command
    a.event_day = getattr(a, "date", None) if a.cmd in ("log", "handoff") else None
    if a.default_day and not hasattr(a, "date"):
        a.date = a.default_day
    if extra:
        cli.error("unexpected arguments")
    try:
        roots = a.initial_roots + getattr(a, "group_roots", []) + getattr(a, "schedule_roots", []) + getattr(a, "root", [])
        if a.cmd == "member" and a.action == "sync":
            a.action = "sync-orca"
        if a.cmd in ("show", "verify", "hygiene", "harvest"):
            from .inspect import evidence
            return evidence(a, roots)
        if a.cmd in ("install","doctor","docs","watch","render"):
            from agent_charter.cli.setup import utility
            return utility(a,roots)
        if a.cmd in ("priors","brief","next","close"):
            primary=single_root(roots[:1])
            config,_=load(primary)
            if a.cmd in ("priors","brief") and not a.scan_dir and len(roots)<=1 and config["repositories"]:
                roots=[roots[0] if roots else None,*[Path(p).expanduser() for p in config["repositories"]]]
        if a.cmd == "sync" and a.provider == "orca":
            a.ref = item(a.ref)[4:]
        if a.cmd == "next":
            from agent_charter.engine.audit.guidance import recommend
            def fail_target(path, exc):
                raise ValueError(f"{path}: {exc}")
            from agent_charter.adapters.protocols import Offline
            source=Offline()
            if config["runtime"]["provider"]=="orca":
                from agent_charter.adapters import orca as source
            actions = recommend(list(discover(roots, a.scan_dir, fail_target)), a.item,source)
            if a.json:
                print(json.dumps(dict(actions=actions), ensure_ascii=False))
            elif not actions:
                print("No pending actions.")
            else:
                for step in actions:
                    print(f"[{step['tier']}] {step['command']}  ({step['reason']})")
            return EXIT_OK
        if a.cmd == "export":
            from agent_charter.adapters.export import observe
            return observe(a, roots, discover)
        if a.cmd == "board" and a.scan_dir:
            if not a.json:
                raise ValueError("board --scan-dir requires --json")
            def fail(path, exc):
                raise ValueError(f"{path}: {exc}")
            repos = []
            for root in discover(roots, a.scan_dir, fail):
                if not (ledger(root)).is_dir():
                    raise ValueError(f"{root}: missing .charter/")
                with shared_read(root):
                    repos.append(snapshot(ledger(root)))
            print(json.dumps(dict(repositories=repos), ensure_ascii=False))
            return EXIT_OK
        if a.cmd in ("check", "stale"):
            def telemetry():
                from agent_charter.adapters import runtime
                return runtime
            return inspect_roots(a, roots, telemetry)
        if a.cmd in ("priors", "brief"):
            search(a, roots)
            return EXIT_OK
        base = ledger(single_root(roots))
        now = datetime.now()
        if a.cmd == "verify-merge":
            with shared_read(base.parent):
                gates.verify_record(base,a.item,a.commit,a.subrepo)
            return EXIT_OK
        if a.cmd == "close" and a.dry_run:
            with shared_read(base.parent):
                return preview_close(base, a)
        from agent_charter.cli.inspect import local_list
        if local_list(a,base)==EXIT_OK:
            return EXIT_OK
        with exclusive(base):
            if a.cmd=="close":
                from agent_charter.adapters.notify import prepare
                prepare(base,a,config)
            with transaction(base):
                write(base, a, getattr(a, "date", now.date().isoformat()), now.strftime("%H:%M"))
        if a.cmd=="close" and getattr(a,"remote_done",False):
            from agent_charter.adapters import orca
            orca.done(base.parent,a.item)
    except (ValueError,OSError,KeyError,TypeError,AttributeError) as exc:
        if a.cmd=="watch":
            print(json.dumps(dict(reason="error",error=str(exc))))
            return EXIT_OK
        if isinstance(exc, FileExistsError) and a.cmd != "stale":
            print("already exists:", exc, file=sys.stderr)
            return EXIT_ALREADY_EXISTS
        print(exc, file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
