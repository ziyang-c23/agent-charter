"""Route charter commands. Load the credential plane only for model commands."""
from agent_charter.foundation.paths import ledger
import fcntl
import json
import os
from pathlib import Path
from agent_charter.foundation.config import load
import sys
from datetime import datetime

from agent_charter.workflow.ledger import gates
from agent_charter.workflow.ledger import runs
from agent_charter.workflow.ledger.board import snapshot
from agent_charter.cli_inspect import discover, inspect_roots, search, single_root
from agent_charter.cli_parser import parser, EXIT_OK, EXIT_FAILED, EXIT_ERROR, EXIT_STALE, EXIT_ALREADY_EXISTS
from agent_charter.cli_render import print_report
from agent_charter.cli_write import write
from agent_charter.workflow.ledger.context import WorkspaceContext, shared_read
from agent_charter.workflow.ledger.store import item, valid_date, transaction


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
    # Model storage is local to the account, independent of the selected ledger.
    offset = 0
    model_roots = []
    while offset < len(args) and args[offset].partition("=")[0] in ("--root", "--date"):
        flag, equal, value = args[offset].partition("=")
        path = value if equal else None
        if path is None:
            offset += 1
            if offset == len(args):
                break
            path = args[offset]
        if flag == "--date":
            try:
                valid_date(path)
            except ValueError:
                break
        else:
            model_roots.append(path)
        offset += 1
    if args and args[0] in ("git","merge","merge-check"):
        from .workflow.git.cli import main as git_main
        return git_main(args[1:] if args[0]=="git" else ["merge-main" if args[0]=="merge" else args[0],*args[1:]])
    if offset < len(args) and args[offset] == "model":
        from agent_charter.ops.model.cli import main as model_main
        return model_main(args[offset+1:], standalone=argv is None, roots=model_roots)
    if "status" not in args:
        return dispatch(args)
    # argparse can echo user input, including invalid paths, before dispatch.
    import io
    from contextlib import redirect_stderr
    from agent_charter.foundation.redact import redact_text
    errors = io.StringIO()
    try:
        with redirect_stderr(errors):
            return dispatch(args)
    finally:
        sys.stderr.write(redact_text(errors.getvalue()))


def dispatch(argv):
    a, extra = parser().parse_known_args(argv)
    a.event_day = getattr(a, "date", None) if a.cmd in ("log", "handoff") else None
    if a.default_day and not hasattr(a, "date"):
        a.date = a.default_day
    if extra:
        if a.cmd != "log" or any(v.startswith("-") for v in extra):
            parser().error("unexpected arguments")
        a.words.extend(extra)
    try:
        roots = a.initial_roots + getattr(a, "group_roots", []) + getattr(a, "root", [])
        a.team=a.cmd=="team"
        if a.team:
            a.cmd="member"
            if a.action=="sync":
                a.action="sync-orca"
        if a.cmd in ("install","doctor","docs","watch","render"):
            from .cli_setup import utility
            return utility(a,roots)
        if a.cmd in ("priors","brief","next","close"):
            primary=single_root(roots[:1])
            config,_=load(primary)
            if a.cmd in ("priors","brief") and not a.scan_dir and len(roots)<=1 and config["repositories"]:
                roots=[primary,*[Path(p).expanduser() for p in config["repositories"]]]
        if a.cmd == "sync" and a.provider == "orca":
            a.ref = item(a.ref)[4:]
        if a.cmd == "next":
            from agent_charter.governance.guidance import recommend
            def fail_target(path, exc):
                raise ValueError(f"{path}: {exc}")
            source=None
            if config["runtime"]["provider"]=="orca":
                from .integrations import orca as source
            actions = recommend(list(discover(roots, a.scan_dir, fail_target)), a.item,source)
            if a.json:
                print(json.dumps(dict(actions=actions), ensure_ascii=False))
            elif not actions:
                print("No pending actions.")
            else:
                for step in actions:
                    print(f"[{step['tier']}] {step['command']}  ({step['reason']})")
            return EXIT_OK
        if a.cmd == "status":
            from agent_charter.ops.status.status import observe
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
            return inspect_roots(a, roots)
        if a.cmd in ("priors", "brief"):
            search(a, roots)
            return EXIT_OK
        base = ledger(single_root(roots))
        now = datetime.now()
        if a.cmd == "verify-merge":
            gates.verify_record(base,a.item,a.commit,a.subrepo)
            return EXIT_OK
        if a.cmd == "close" and a.dry_run:
            return preview_close(base, a)
        from .cli_inspect import local_list
        if local_list(a,base)==EXIT_OK:
            return EXIT_OK
        fd = os.open(base.parent, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if base.is_symlink() or any(p.is_symlink() for p in base.rglob("*")):
                raise ValueError("unexpected symlink in .charter/")
            if a.cmd=="close":
                from .integrations.notify import prepare
                prepare(base,a,config)
            with transaction(base):
                write(base, a, getattr(a, "date", now.date().isoformat()), now.strftime("%H:%M"))
        finally:
            os.close(fd)
        if a.cmd=="close" and getattr(a,"remote_done",False):
            from .integrations import orca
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
