from pathlib import Path
import os, json, re, shutil, subprocess


def lark_bin():
    path = Path(os.getenv("CHARTER_LARK_CLI") or shutil.which("lark-cli") or "~/.local/bin/lark-cli").expanduser()
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("lark-cli unavailable")
    return str(path.absolute())


def preflight(options):
    lark_bin()
    recipient(options)


def invoke(command, *, expected=0, structured=False):
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"{command[0]} unavailable or timed out") from exc
    if proc.returncode != expected:
        raise ValueError(f"{command[0]} exited {proc.returncode}")
    if not structured:
        return {}
    data = json.loads(proc.stdout)
    if not isinstance(data, dict) or (data.get("ok") is False and expected == 0) or data.get("code", 0) != 0:
        raise ValueError(f"{command[0]} invalid response")
    return data


def recipient(options):
    try:
        auth = invoke([lark_bin(), "auth", "status", "--json"], structured=True)
    except ValueError:
        auth = {}
    user = auth.get("identities", {}).get("user", {})
    target = user.get("openId") or auth.get("open_id")
    config = Path(options.get("self_config", "~/.config/agent-charter/self.json")).expanduser()
    if config.exists() or config.is_symlink():
        if (
            config.is_symlink()
            or not config.is_file()
            or config.stat().st_uid != os.getuid()
            or config.stat().st_mode & 0o022
        ):
            raise ValueError("unsafe self configuration")
        local = json.loads(config.read_text())
        if (target and target != local.get("open_id")) or (
            auth.get("appId") and auth["appId"] != local.get("app_id")
        ):
            raise ValueError("conflicting Lark self identities")
        target = local.get("open_id")
    if not isinstance(target, str) or not re.fullmatch(r"ou_[0-9a-zA-Z]{32}", target):
        raise ValueError("cannot identify Lark self")
    return target


def send(config, item, summary):
    target = recipient(config)
    response = invoke(
        [
            lark_bin(),
            "im",
            "+messages-send",
            "--as",
            "bot",
            "--user-id",
            target,
            "--text",
            f"Item {item[4:]} · {summary}",
            "--idempotency-key",
            "orca-close-" + item[4:],
            "--json",
        ],
        structured=True,
    )
    receipt = (response.get("data") or {}).get("message_id") or response.get("message_id") or ""
    if not re.fullmatch(r"om_[a-zA-Z0-9]{16,}", receipt):
        raise ValueError("unconfirmed message")
    return "lark:" + receipt
