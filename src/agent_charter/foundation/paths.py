"""Disk contract shared by the model writer and read-only telemetry."""
from pathlib import Path
import sys

def resource(name):
    source = Path(__file__).resolve().parents[3]
    if (source/"pyproject.toml").exists():
        return source/name
    return Path(sys.prefix)/"share/agent-charter"/name.replace("examples/","skill/agent-charter/templates/")


SNAPSHOT = "platform-snapshot.json"
CONNECTION = "platform-connection.json"
SYNC_FAILURE = "platform-sync-failure.json"
SYNC_REASONS = {
    "timeout": "请求超时",
    "denied": "访问被拒，请检查管理权限和用户 ID",
    "identity": "平台或账户已变更，请重新连接",
    "usage": "平台未返回账户用量",
    "network": "网络连接失败",
    "permissions": "请检查本机文件权限",
    "invalid": "平台地址无效",
    "unknown": "请检查平台响应和本机配置",
}
HISTORY = "billing-history.jsonl"
PRIVATE_SOURCE = "billing-source.json"
SCHEMA = "charter-models.v1"
# Only writers that invalidate on identity changes may publish this numeric marker.
BILLING_VERSION = 1

CONFIG = "~/.config/agent-charter/"
CACHE = "~/.cache/agent-charter/models/"
AGY_CACHE = "~/.cache/agent-charter/quota/agy-usage.json"


def config(name):
    return Path(CONFIG).expanduser() / name


def ledger(root):
    return root / ".charter"


def setting(variable):
    import os
    return os.getenv(variable)
