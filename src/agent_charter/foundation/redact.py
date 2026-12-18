"""Final output filter and fail-closed local file checks."""
import hashlib
import re
from pathlib import Path

from agent_charter.foundation.paths import PRIVATE_SOURCE
from agent_charter.foundation.contracts import (MAIL, IP, SECRET, ASSIGNMENT, RULES, PRIVATE, TOKEN,
                        private_file, check_0600_file)

def redact_text(text):
    text = PRIVATE.sub("[redacted]", text)
    text = re.sub(r"(?i)\b(?:set-)?cookie\s*[:=][^\r\n]*", "[redacted]", text)
    if "@" in text:
        text = MAIL.sub(lambda m: "***#" + hashlib.sha256(m[0].casefold().encode()).hexdigest()[:8], text)
    for rule in (IP, TOKEN, ASSIGNMENT, *RULES):
        text = rule.sub("[redacted]", text)
    return text


def redact_obj(value):
    if isinstance(value, dict):
        return {redact_text(str(k)): redact_obj(v) for k, v in value.items() if not SECRET.search(str(k))}
    if isinstance(value, (list, tuple)):
        return [redact_obj(v) for v in value]
    return redact_text(value) if isinstance(value, str) else value


def masked_account(value):
    match = MAIL.search(str(value))
    if not match:
        return None
    name, domain = match[0].split("@")
    return name[:2] + "***@" + domain.split(".")[0][:2] + "***." + domain.split(".")[-1]


def observed_path(path):
    """Reject private trees and links before opening a local telemetry source."""
    path = Path(path).absolute()
    if ("credentials" in (p.casefold() for p in path.parts) or path.name.casefold().endswith(".secret")
            or path.name.casefold() in (PRIVATE_SOURCE, "services.json")
            or ".." in path.parts or any(p.is_symlink() for p in (*path.parents, path))
            or not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError("unsafe observation path")
    return path
