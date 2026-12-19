import hashlib
import re
from .guards import MAIL, IP, SECRET, ASSIGNMENT, RULES, PRIVATE, TOKEN, PATTERNS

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


def leak_rules(line):
    for rule, pattern in PATTERNS.items():
        for match in pattern.finditer(line):
            if not re.search(r"EXAMPLE|REDACTED", match[0], re.I) and not line[match.end():].startswith(("***","<")):
                yield rule
