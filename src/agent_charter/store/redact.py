from pathlib import Path
from .private import private_file, check_0600_file
from agent_charter.core.redact import redact_text, redact_obj, masked_account


def observed_path(path):
    """Reject private trees and links before opening a local telemetry source."""
    path = Path(path).absolute()
    if ("credentials" in (p.casefold() for p in path.parts) or path.name.casefold().endswith(".secret")
            or path.name.casefold() in ("billing-source.json", "services.json")
            or ".." in path.parts or any(p.is_symlink() for p in (*path.parents, path))
            or not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError("unsafe observation path")
    return path
