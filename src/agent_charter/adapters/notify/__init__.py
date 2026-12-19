"""Serialize delivery with the ledger lock. An empty marker requires reconciliation."""

from copy import copy
from pathlib import Path
import subprocess
from hashlib import sha256
from importlib import import_module
from ..protocols import Notifier
from agent_charter.store.ledger import atomic_write

from agent_charter.engine import task as runs
from agent_charter.core import rules
from agent_charter.engine.context import WorkspaceContext


def receipt_paths(base, item):
    directory = Path.home() / ".local/state/agent-charter/close"
    repository = sha256(bytes(base.parent.resolve())).hexdigest()
    filename = item[4:] + ".receipt"
    return directory / repository / filename, directory / filename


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
    driver: Notifier = import_module("." + options["driver"], __name__)
    marker, legacy = receipt_paths(base, args.item)
    if any(p.is_symlink() for p in (marker, marker.parent, legacy, legacy.parent)):
        raise ValueError("unsafe receipt path")
    if legacy.exists():
        raise ValueError(f"legacy attempt, reconcile {legacy} and use --notify-receipt")
    marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if hasattr(driver, "preflight"):
        driver.preflight(options)
    try:
        marker.touch(mode=0o600, exist_ok=False)
    except FileExistsError as exc:
        raise ValueError(f"already attempted, reconcile {marker} and use --notify-receipt") from exc
    try:
        receipt = rules.validate_notify_receipt(driver.send(options, args.item, args.summary))
        atomic_write(marker, (receipt + "\n").encode(), mode=0o600)
        args.notify_receipt = receipt
    except (ValueError, TypeError, KeyError, AttributeError, OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"delivery unconfirmed, reconcile {marker}") from exc
