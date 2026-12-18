"""Bundled catalog defaults and owner-only local overrides."""
import json
from importlib.resources import files

from agent_charter.foundation.paths import config
from . import vault

_RESOURCE = files(__name__.rpartition(".")[0]).joinpath("model-references.json")
_DEFAULTS = json.loads(_RESOURCE.read_text(encoding="utf8"))
REFERENCES = _DEFAULTS["references"]


def defaults():
    """Bundled data only, for reproducible offline previews."""
    return {**_DEFAULTS, "references": []}


def settings():
    """Legacy filters affect probes only, never catalog visibility."""
    raw = json.loads(vault.read(config("model-references.json"), "[]"))
    if isinstance(raw, list):
        raw = {"references": raw}
    if not isinstance(raw, dict) or raw.keys() - {"references", "focus", "china_names", "sota_names", "sota_limits"}:
        raise vault.Failure("invalid_references")
    for field in raw.keys() - {"references"}:
        values = raw[field]
        if not isinstance(values, list) or not all(isinstance(s, str) and s.strip() for s in values):
            raise vault.Failure("invalid_references")
    if not isinstance(raw.get("references", []), list):
        raise vault.Failure("invalid_references")
    return {**defaults(), **raw}


def references(options=None):
    """Merge validated local overrides by ID, preserving built-in order."""
    data = (options or settings())["references"]
    rows = {r["id"]: r for r in REFERENCES}
    for row in data:
        if (not isinstance(row, dict) or not row.get("id") or not set(row) <= set(REFERENCES[0])
                or not all(isinstance(value, str) for value in row.values())):
            raise vault.Failure("invalid_references")
        ident = row["id"]
        fallback = dict(date="", purpose="", official="", source="")
        rows[ident] = dict(rows.get(ident, fallback), **row)
    return rows.values()
