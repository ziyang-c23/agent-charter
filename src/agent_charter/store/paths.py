"""Repository and resource paths."""
from pathlib import Path
import sys

def resource(name):
    source = Path(__file__).resolve().parents[3]
    if (source/"pyproject.toml").exists():
        return source/name
    return Path(sys.prefix)/"share/agent-charter"/name.replace("examples/","skill/agent-charter/templates/")


CONFIG = "~/.config/agent-charter/"


def config(name):
    return Path(CONFIG).expanduser() / name


def ledger(root):
    return root / ".charter"


def setting(variable):
    import os
    return os.getenv(variable)


def skill_resource(*parts):
    return resource("skill/agent-charter").joinpath(*parts)
