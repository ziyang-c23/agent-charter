"""Shared primitives with no workspace or credential dependencies."""
import math
from urllib.parse import urlsplit

from .timestamps import parse_timestamp

# Strict review versions, broad probe signatures and provider labels.
MODEL_FAMILIES = {
    "openai": (r"(?:gpt-\d+(?:\.\d+)*|o[134]-[a-z0-9]+)", "gpt|^o[134]", "openai"),
    "google": (r"gemini-\d+(?:\.\d+)*", "gemini", "gemini"),
    "anthropic": (r"claude-(?:opus|sonnet|haiku)-\d+(?:\.\d+)*", "claude", "claude"),
    "qwen": (None, "qwen|qw3n", "qwen"), "deepseek": (None, "deepseek|dpsk", "deepseek"),
    "glm": (None, "glm", "glm"), "kimi": (None, "kimi", "kimi"),
}


def format_local_iso(value):
    return parse_timestamp(value).astimezone().isoformat(timespec="seconds")


def single_line(value):
    return " ".join((value or "").splitlines()).strip()


def finite_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def validate_http_url(base):
    url = urlsplit(base)
    if (url.scheme not in ("http", "https") or not url.hostname or not url.hostname.rstrip(".")
            or url.username is not None or url.password is not None or url.port == 0
            or url.query or url.fragment or "\\" in base or any(c.isspace() or ord(c) < 32 for c in base)):
        raise ValueError("invalid endpoint")
    return url

APIS = ("responses", "anthropic", "gemini", "chatCompletions")
