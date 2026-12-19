"""Correlate local Orca bots with their latest active or successful conversations."""
import hashlib
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from time import time

from agent_charter.store.redact import observed_path
from agent_charter.core.rules import model_family


READ_ERRORS = (OSError, ValueError, KeyError, TypeError, sqlite3.Error)


def database(path, *, archived=False):
    uri = observed_path(path).as_uri() + "?mode=ro"
    if archived and not Path(str(path) + "-wal").exists():
        # SQLite otherwise tries to create WAL sidecars on closed provider archives.
        uri += "&immutable=1"
    db = sqlite3.connect(uri, uri=True, timeout=1)
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    return closing(db)


def field(data, number):
    """Read a length-delimited protobuf field, skipping unrelated wire values."""
    pos = 0

    def varint():
        nonlocal pos
        value = 0
        for shift in range(0, 70, 7):
            byte = data[pos]
            pos += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError("invalid metadata integer")

    while pos < len(data):
        tag = varint()
        key, wire = divmod(tag, 8)
        if not key or (key == number and wire != 2):
            raise ValueError("invalid metadata tag")
        if wire == 0:
            varint()
        elif wire == 2:
            size = varint()
            if key == number:
                if pos + size > len(data):
                    raise ValueError("incomplete metadata")
                return data[pos:pos + size]
            pos += size
        elif wire in (1, 5):
            pos += 8 if wire == 1 else 4
        else:
            raise ValueError("invalid metadata wire type")
    return None


def generation_model(root, sid, native):
    """Resolve Orca's session-specific Antigravity archive and last generation model."""
    if not isinstance(native, str) or not re.fullmatch("[0-9a-f-]{36}", native):
        return ""
    folder = hashlib.sha256(sid.encode()).hexdigest()[:32]
    path = root / "agy-sessions" / folder / "conversations" / (native + ".db")
    try:
        with database(path, archived=True) as db:
            db.execute("BEGIN")
            if db.execute("SELECT DISTINCT cascade_id FROM trajectory_meta").fetchall() != [(native,)]:
                return ""
            # One pending request (field 3) may follow the latest response (field 1).
            for header, in db.execute("SELECT data FROM gen_metadata ORDER BY idx DESC LIMIT 2"):
                response = field(header, 1)
                if response is None and field(header, 3) is not None:
                    continue
                value = field(response or b"", 19)
                model = value.decode("ascii") if value else ""
                return model if model_family(model) else ""
    except (*READ_ERRORS, IndexError, AttributeError):
        return ""
    return ""


def candidates(root):
    with database(root / "orchestration.db") as db:
        conversations = {sid for sid, in db.execute("SELECT session_id FROM bot_conversation_acts_for")}
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        workers = {}
        if {"dispatch_contexts", "worker_dispatches"} <= tables:
            workers = dict(db.execute("""
                SELECT d.assignee_orca_session_id, d.creator_orca_session_id
                FROM dispatch_contexts d JOIN worker_dispatches w ON w.dispatch_id=d.id
                WHERE d.assignee_orca_session_id != d.creator_orca_session_id
            """))
    grouped = defaultdict(list)
    now = int(time() * 1000)
    with database(root / "agent-session-domain.db") as db:
        for row in db.execute("""
            SELECT record_json->>'$.location.workspaceId', session_id, record_json->>'$.provider',
                   record_json->>'$.lastTurn.at', record_json->>'$.options.model',
                   record_json->>'$.providerHandleChain[#-1].handle.agent',
                   record_json->>'$.providerHandleChain[#-1].handle.nativeId', record_json->>'$.lastTurn.state'
            FROM agent_session_records
            WHERE session_id=record_json->>'$.sessionId'
              AND record_json->>'$.location.executionHostId'='local'
              AND record_json->>'$.location.workspaceId' LIKE 'folder:%'
              AND (record_json->>'$.lastTurn.state'='open'
                   OR (record_json->>'$.lastTurn.state'='settled'
                       AND record_json->>'$.lastTurn.outcome'='success'))
        """):
            workspace, sid, _, at, *_ = row
            if sid in conversations and type(at) is int and 0 < at <= now:
                grouped[workspace].append(row)
    # A local worker may inherit its dispatcher's bot folder and finish later.
    # Exclude only confirmed child sessions with a parent in the same folder.
    for workspace, rows in grouped.items():
        sessions = {row[1] for row in rows}
        grouped[workspace] = [row for row in rows if workers.get(row[1]) not in sessions]
    return grouped


def _active_profile(root):
    index = root / "orca-profile-index.json"
    if not index.exists():
        return None
    profile = json.loads(observed_path(index).read_text())["activeProfileId"]
    if not isinstance(profile, str) or not re.fullmatch("[a-zA-Z0-9_-]+", profile):
        raise ValueError("invalid active profile")
    return profile


def local_open_items(bots):
    """Read open items for confirmed local bots from Orca's local SQLite stores.

    Returns {(bot_id, bot_name): [items...]} for matched local bots, or None to fall back to CLI.
    """
    override = os.getenv("ORCA_CLI_COMMAND")
    if override and override not in ("orca", "/Applications/Orca.app/Contents/Resources/bin/orca"):
        return None
    root = Path.home() / "Library/Application Support/Orca"
    items_db = root / "bot-items.sqlite"
    if not items_db.exists():
        return None
    try:
        profile = _active_profile(root)
        if not profile:
            return None
        with database(root / "profiles" / profile / "profile-state.db") as db:
            local = {
                ident: name
                for ident, name in db.execute("""
                    SELECT json_extract(b.value, '$.id'), json_extract(b.value, '$.name')
                    FROM profile_state_documents d, json_each(d.payload) b
                    WHERE d.domain='bots' AND json_extract(b.value, '$.hostId')='local'
                """)
                if isinstance(ident, str) and ident and isinstance(name, str) and name
            }
        matched = {}
        for entry in bots:
            if isinstance(entry, dict):
                ident, name = entry.get("id"), entry.get("name")
                if isinstance(ident, str) and ident in local and name == local[ident]:
                    matched[ident] = name
        if not matched:
            return {}
        if len(matched) > 500:
            return None
        ids = list(matched)
        placeholders = ",".join("?" * len(ids))
        with database(items_db) as db:
            rows = db.execute(f"""
                SELECT uid, number, owner_bot_id, title, description, done_means, status,
                       updated_at, created_at, last_activity_at, assignee_kind
                FROM items
                WHERE owner_bot_id IN ({placeholders})
                  AND status NOT IN ('done', 'canceled', 'cancelled')
                ORDER BY last_activity_at DESC, number DESC
            """, ids).fetchall()
            if len(rows) > 500:
                return None
            uids = [row[0] for row in rows]
            links_by_uid = defaultdict(list)
            dispatch_refs = set()
            if uids:
                lph = ",".join("?" * len(uids))
                for item_uid, kind, ref in db.execute(
                    f"SELECT item_uid, kind, ref FROM item_links WHERE item_uid IN ({lph}) ORDER BY added_event ASC",
                    uids,
                ):
                    links_by_uid[item_uid].append((kind, ref))
                    if kind == "dispatch" and isinstance(ref, str) and ref:
                        dispatch_refs.add(ref)
        titles = {}
        if dispatch_refs:
            if len(dispatch_refs) > 500:
                return None
            dph = ",".join("?" * len(dispatch_refs))
            with database(root / "orchestration.db") as odb:
                for did, title in odb.execute(f"""
                    SELECT dc.id, COALESCE(NULLIF(t.display_name, ''), t.task_title, '')
                    FROM dispatch_contexts dc
                    JOIN tasks t ON t.id = dc.task_id
                    WHERE dc.id IN ({dph})
                """, list(dispatch_refs)):
                    titles[did] = title
        by_bot = {(ident, name): [] for ident, name in matched.items()}
        for uid, number, owner_id, title, desc, done_means, status, updated_at, created_at, last_at, assignee_kind in rows:
            if (not isinstance(uid, str) or not uid or not isinstance(status, str)
                    or not re.fullmatch(r"[1-9][0-9]*", str(number))):
                raise ValueError("invalid Orca item row")
            bot_name = matched[owner_id]
            links = [
                (dict(kind=kind, ref=ref, title=titles.get(ref, "")) if kind == "dispatch" else dict(kind=kind, ref=ref))
                for kind, ref in links_by_uid.get(uid, ())
            ]
            assignee = (dict(kind="bot", botId=owner_id, name=bot_name)
                        if assignee_kind in (None, "bot") else dict(kind=assignee_kind))
            by_bot[(owner_id, bot_name)].append(dict(
                uid=uid, number=int(number), owner=dict(botId=owner_id, name=bot_name),
                assignee=assignee, botName=bot_name, title=title, description=desc,
                doneMeans=done_means, status="in_progress" if status == "working" else status,
                links=links, updatedAt=updated_at, createdAt=created_at, lastActivityAt=last_at,
            ))
        return by_bot
    except READ_ERRORS:
        return None


def latest_chats():
    root = Path.home() / "Library/Application Support/Orca"
    profile = _active_profile(root)
    if not profile:
        return {}
    with database(root / "profiles" / profile / "profile-state.db") as db:
        bots = db.execute("""
            SELECT json_extract(b.value, '$.id'), json_extract(b.value, '$.name'),
                   json_extract(b.value, '$.agent'), json_extract(b.value, '$.folderWorkspaceId')
            FROM profile_state_documents d, json_each(d.payload) b
            WHERE d.domain='bots' AND json_extract(b.value, '$.hostId')='local'
        """).fetchall()
    result = {}
    folders = Counter(row[3] for row in bots)
    grouped = candidates(root)
    for ident, name, agent, workspace in bots:
        if not all(isinstance(v, str) and v for v in (ident, name, agent, workspace)):
            continue
        if ident in result or folders[workspace] != 1:
            raise ValueError("ambiguous bot")
        rows = grouped.get("folder:" + workspace)
        if not rows:
            continue
        chat = turn_evidence(root, rows, agent)
        _, model, source, _, conflict, state = chat
        pending = not model or (agent == "antigravity" and source != "generation")
        if state == "open" and pending and not conflict:
            settled = [row for row in rows if row[-1] == "settled"]
            if settled:
                engine, previous, origin, at, mismatch, _ = turn_evidence(root, settled, agent)
                mismatch |= bool(previous and model and model != previous)
                chat = engine, previous, "settled_" + origin, at, mismatch, "settled"
        result[ident] = (name, *chat[:-1])
    return result


def turn_evidence(root, rows, agent):
    # Choose the turn before looking at the model. Never search backwards for a match.
    latest = max(row[3] for row in rows)
    selected = [row for row in rows if row[3] == latest]
    _, sid, provider, at, option, handle_agent, native, state = selected[0]
    conflict = len(selected) != 1 or agent != provider or handle_agent not in (None, provider)
    model = option if model_family(option) else ""
    source = "session_option"
    if not conflict and provider == "antigravity" and handle_agent == provider:
        generated = generation_model(root, sid, native)
        if generated:
            conflict = bool(model and generated != model)
            model, source = generated, "generation"
        elif not model:
            source = "generation_unavailable"
    return agent, model, source, at, conflict, state


def evidence(warnings):
    try:
        return latest_chats()
    except READ_ERRORS:
        warnings.append("Orca conversation metadata unavailable")
        return {}
