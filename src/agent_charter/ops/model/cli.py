"""Safe JSON CLI. Only stdin accepts secret values."""
import argparse
import json
import os
import re
import sys
from pathlib import Path

from . import batch, client, platform, services, vault


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kw):
        super().__init__(*args, allow_abbrev=False, **kw)

        self.intermix_ids = False
        self.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                          help="emit a machine-readable result")

    def parse_known_args(self, args=None, namespace=None):
        # Preserve JSON flags between target IDs. argparse handles intermixed
        # options on leaf commands only and calls parse_known_args internally.
        if not self.intermix_ids:
            return super().parse_known_args(args, namespace)
        self.intermix_ids = False
        try:
            return self.parse_known_intermixed_args(args, namespace)
        finally:
            self.intermix_ids = True

    def error(self, message):
        # argparse includes raw values in errors. Only echo parser-owned labels.
        names = [option for option in self._option_string_actions if option.startswith("--")]
        names.extend(a.dest for a in self._actions if not a.option_strings)
        labels = [name for name in names if re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", message)]
        problem = "Missing required arguments" if "are required" in message else "Invalid arguments"
        error = vault.Failure("invalid_arguments")
        error.detail = f"{problem} for {self.prog}: {', '.join(labels) or 'check --help'}"
        raise error


def positive(value):
    if int(value) <= 0:
        raise ValueError
    return int(value)


def split(value):
    return services.names(re.split("[,\\n]", value))


def parser():
    root = Parser(prog="charter model")
    groups = root.add_subparsers(dest="group_name", required=True)

    def group(name, description):
        command = groups.add_parser(name, help=description)
        return command.add_subparsers(dest="action", required=True)

    auth = group("auth", "Connect or disconnect a local platform account")
    auth.add_parser("status", help="Show local account connection")
    auth.add_parser("disconnect", help="Remove authorization and cached account data")
    connect = auth.add_parser("connect", help="Verify and store a management token from stdin")
    connect.add_argument("--token-stdin", action="store_true", required=True, help="read management token from stdin")
    connect.add_argument("--user-id", type=positive, help="positive account ID")
    account = group("platform", "Read billing and catalog data")
    account.add_parser("sync", help="Refresh the billing snapshot").add_argument(
        "--quiet", action="store_true",
        help="suppress successful text output")
    options = account.add_parser("catalog", help="Look up models, groups and rates")
    options.add_argument("--search", default="", help="filter results")
    options.add_argument("--group", help="platform group")
    options.add_argument("--service-id", help="local service identifier")
    key = group("key", "Manage platform keys")
    listing = key.add_parser("list", help="List platform keys and usage")
    listing.add_argument("--search", default="", help="filter results")
    listing.add_argument("--category", help="deprecated, ignored")
    listing.add_argument("--include-hidden", action="store_true", help="include locally hidden keys")
    for name in ("detail", "copy", "hide", "unhide", "enable", "disable"):
        key.add_parser(name, help={
            "detail": "Read key settings", "copy": "Copy a secret to the clipboard",
            "hide": "Hide a key locally", "unhide": "Show a hidden key",
            "enable": "Enable platform access", "disable": "Disable platform access",
        }[name]).add_argument("id", type=positive, help="target identifier")
    for name in ("create", "edit"):
        change = key.add_parser(name, help=name.capitalize() + " a platform key")
        if name == "edit":
            change.add_argument("id", type=positive, help="target identifier")
            change.add_argument("--revision", help="expected revision for conflict detection")
        change.add_argument("--name", required=name == "create", help="display name")
        change.add_argument("--group", required=name == "create", help="platform group")
        change.add_argument("--quota-usd", dest="quota", help="spending cap in USD")
        change.add_argument("--unlimited", action=argparse.BooleanOptionalAction, help="toggle unlimited quota")
        change.add_argument("--allow-ips", help="allowed client addresses")
        change.add_argument("--models", type=split, help="comma-separated model IDs")
        change.add_argument("--limits-enabled", action=argparse.BooleanOptionalAction,
            help="toggle model restrictions")
        change.add_argument("--expired-time", type=int, help="expiration in Unix seconds or -1")
    service = group("service", "Manage local model services")
    service.add_parser("list", help="List configured local services")
    service.add_parser("import", help="Import a service array from stdin").add_argument(
        "--stdin", required=True, action="store_true",
        help="read service array from stdin")
    save = service.add_parser("save", help="Save a service and optional key from stdin")
    save.add_argument("--id", help="update an existing service")
    save.add_argument("--name", required=True, help="display name")
    save.add_argument("--api", choices=client.APIS, required=True, help="service protocol")
    save.add_argument("--base-url", required=True, help="service endpoint without credentials")
    save.add_argument("--models", type=split, required=True, help="comma-separated model IDs")
    save.add_argument("--key-stdin", action="store_true", help="read service secret from stdin")
    for name in ("copy-key", "fetch-models"):
        description = "Copy a service secret to the clipboard" if name == "copy-key" else "Fetch remote model names"
        service.add_parser(name, help=description).add_argument("id", help="target identifier")
    audit = service.add_parser("audit", help="Probe model identity (may incur charges)")
    audit.add_argument("id", help="target identifier")
    audit.add_argument("--model", required=True, help="model to probe")
    for parent, kind in ((key, positive), (service, str)):
        delete = parent.add_parser("delete", help="Delete the selected entry after confirmation")
        delete.add_argument("id", type=kind, help="target identifier")
        delete.add_argument("--yes", action="store_true", required=True, help="confirm deletion")
        test = parent.add_parser("test", help="Probe selected entries (may incur charges)")
        test.intermix_ids = True
        test.add_argument("ids", nargs="*", type=kind, help="explicit probe targets")
        test.add_argument("--all", action="store_true", help="probe all eligible targets")
        if parent is service:
            test.add_argument("--model", help="model to probe")
    return root


def main(argv, *, standalone=False, roots=()):
    from agent_charter.ops.status import render
    machine = "--json" in argv
    try:
        if any(not path.strip() or path.startswith("-") for path in roots) or len({Path(p).resolve() for p in roots}) > 1:
            raise vault.Failure("invalid_arguments")
        a = parser().parse_args(argv)
        machine = getattr(a, "json", False)
        action = getattr(a, "action", None)
        if action == "test" and bool(a.ids) == a.all:
            raise vault.Failure("choose_one_target")
        stdin = ""
        if any(getattr(a, k, False) for k in ("stdin", "key_stdin", "token_stdin")):
            if sys.stdin.isatty():
                raise vault.Failure("pipe_required")
            stdin = sys.stdin.read()
            if not stdin.strip():
                raise vault.Failure("empty_input")
        probe = action in ("test", "audit", "fetch-models")
        readonly = action in ("status", "list", "catalog", "detail")
        if a.group_name == "key" and vault.cache("hidden.json").exists():
            readonly = False
        with batch.interruptible(probe):
            try:
                with vault.locked(shared=readonly):
                    handler = services if a.group_name == "service" else platform
                    data = dict(handler.run(a, stdin), ok=True)
            except vault.Failure as exc:
                if str(exc) != "cancelled" or not batch.CANCELLED.is_set():
                    raise
            if probe and batch.CANCELLED.is_set():
                print(json.dumps(dict(ok=False, error="cancelled", detail="Probe cancelled", partial=True)), flush=True)
                # Only the standalone CLI may abandon blocked HTTP threads. Files
                # have been replaced, the directory lock released and stdout flushed.
                if standalone:
                    os._exit(1)
                return 1
        if not getattr(a, "quiet", False) or machine:
            encoded = vault.encode(data)
            print(encoded if machine else render.model(a.group_name, action, json.loads(encoded)))
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, vault.Failure) else "operation_failed"
        if isinstance(exc, BlockingIOError):
            reason = "busy"
        elif isinstance(exc, PermissionError):
            reason = "unsafe_file_permissions"
        detail = getattr(exc, "detail", None) if isinstance(exc, vault.Failure) else None
        if not detail:
            detail = {"choose_one_target": "Select IDs or --all, exclusively",
                      "busy": "Another operation holds the model lock",
                      "pipe_required": "Pipe the secret through non-interactive stdin",
                      "empty_input": "Expected nonempty input on stdin"}.get(reason, reason.replace("_", " ").capitalize())
        print(json.dumps(dict(ok=False, error=reason, detail=detail)) if machine
              else render.paint(f"操作失败 · {reason} · {detail}", "bad"))
        return 2 if reason in ("invalid_arguments", "choose_one_target") else 1
    finally:
        vault.KNOWN.clear()
