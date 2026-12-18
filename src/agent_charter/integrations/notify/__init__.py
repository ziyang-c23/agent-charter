"""Serialize delivery with the ledger lock. An empty marker requires reconciliation."""

from copy import copy
from pathlib import Path
import subprocess

from agent_charter.workflow.ledger import runs, rules
from agent_charter.workflow.ledger.context import WorkspaceContext


def prepare(base, args, config):
    options = config["notify"]
    if args.notify == "none" and not args.notify_exempt:
        raise ValueError("--notify none requires --notify-exempt")
    if not args.notify_exempt and not args.notify_receipt and options["driver"] == "none":
        return
    preview = copy(args)
    preview.dry_run = True
    report = runs.preview_close(WorkspaceContext(base), preview)
    if config["runtime"]["provider"] == "orca" and (report["source"] or "").startswith("orca:"):
        if report["source"] != "orca:" + args.item[4:]:
            raise ValueError("item source mismatch")
        args.remote_done = True
    if args.notify_exempt or args.notify_receipt:
        return
    if not report["readyExceptNotify"] or not args.summary or not args.evidence:
        raise ValueError("notification preflight failed, inspect close --dry-run")
    from . import command, feishu, slack, webhook

    driver = dict(command=command, feishu=feishu, slack=slack, webhook=webhook)[options["driver"]]
    directory = Path.home() / ".local/state/agent-charter/close"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = directory / (args.item[4:] + ".receipt")
    if marker.is_symlink():
        raise ValueError("unsafe receipt path")
    if hasattr(driver, "preflight"):
        driver.preflight(options)
    try:
        marker.touch(mode=0o600, exist_ok=False)
    except FileExistsError as exc:
        raise ValueError(f"already attempted, reconcile {marker} and use --notify-receipt") from exc
    try:
        receipt = rules.validate_notify_receipt(driver.send(options, args.item, args.summary))
        marker.write_text(receipt + "\n")
        args.notify_receipt = receipt
    except (ValueError, TypeError, KeyError, AttributeError, OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"delivery unconfirmed, reconcile {marker}") from exc
