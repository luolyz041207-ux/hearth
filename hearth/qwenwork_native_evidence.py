"""Match a QwenWork desktop turn to the official client's own completion log.

Only main.log is read, never the app's credential files. A prompt report alone
is not enough: the matching native runtime and chat must later finish a turn.
"""

import json
import os
import sqlite3
from pathlib import Path

from .qwenwork_remote_protocol import SESSION


def _session_path(chat_id):
    path = f"/app/chat/{chat_id}"
    return path if SESSION.fullmatch(path) else None


def _recent_logs(root):
    logs = []
    for path in root.glob("20*/main.log"):
        try:
            logs.append((path.stat().st_mtime, path))
        except OSError:
            continue
    return [path for _, path in sorted(logs, key=lambda item: item[0])[-3:]]


def completed_by_marker(marker, log_root=None):
    """Locate a completed chat session using only a Hearth request marker."""
    if not marker or len(marker) > 100:
        return None
    root = Path(log_root or Path(os.environ.get("APPDATA", "")) / "QwenWorkCN" / "logs")
    logs = _recent_logs(root)
    reported_sessions = set()
    reported_turns = set()
    for path in logs:
        try:
            with path.open("rb") as source:
                source.seek(max(0, path.stat().st_size - 4_000_000))
                raw = source.read()
        except OSError:
            continue
        for line in raw.decode("utf-8", errors="replace").splitlines():
            if marker not in line:
                continue
            start = line.find("{")
            if start < 0:
                continue
            try:
                event = json.loads(line[start:])
            except ValueError:
                continue
            body = event.get("requestBody")
            if (isinstance(body, dict) and marker in str(body.get("prompt_preview") or "")
                    and body.get("status") == "completed"
                    and body.get("stop_reason") == "end_turn"):
                if isinstance(body.get("session_id"), str):
                    reported_sessions.add(body["session_id"])
                if isinstance(body.get("turn_id"), str) and len(body["turn_id"]) <= 80:
                    reported_turns.add(body["turn_id"])
    if not reported_sessions and not reported_turns:
        return None
    needles = reported_sessions | reported_turns
    candidates = set()
    for path in logs:
        try:
            with path.open("rb") as source:
                source.seek(max(0, path.stat().st_size - 4_000_000))
                raw = source.read()
        except OSError:
            continue
        for line in raw.decode("utf-8", errors="replace").splitlines():
            if not any(needle in line for needle in needles):
                continue
            start = line.find("{")
            if start < 0:
                continue
            try:
                event = json.loads(line[start:])
            except ValueError:
                continue
            chat = event.get("chatId")
            if (event.get("sessionId") in reported_sessions
                    and event.get("status") == "completed"
                    and isinstance(event.get("modelCallsSubmitted"), int)
                    and event["modelCallsSubmitted"] > 0):
                session_path = _session_path(chat)
                if session_path:
                    candidates.add(session_path)
            session_id = event.get("sessionId")
            if (event.get("turnId") in reported_turns
                    and event.get("stopReason") == "end_turn"):
                session_path = _session_path(session_id)
                if session_path:
                    candidates.add(session_path)
    for session_path in sorted(candidates):
        evidence = completed(session_path, marker, root)
        if evidence:
            return {"session_path": session_path, "native": evidence}
    return None


def completed_in_db(session_path, marker, db_file=None):
    """Verify completion from the client's own agents.db (control-API turns).

    The control transport never logs the marker to main.log, but every desktop
    turn lands in agents.db. Required chain, all fail-closed:
      - a user row in this chat carries the exact request marker, and
      - a later assistant row has metadata status == "completed" with an
        explicit finalTextId, and
      - that final text part contains the marker pair for this round.
    """
    if not SESSION.fullmatch(session_path or "") or not marker or len(marker) > 100:
        return None
    chat_id = session_path.rsplit("/", 1)[-1]
    path = Path(db_file) if db_file else (
        Path(os.environ.get("APPDATA", "")) / "QwenWorkCN" / "data" / "agents.db")
    if not path.is_file():
        return None
    start_marker = marker.replace("REQUEST", "FINAL-START")
    end_marker = marker.replace("REQUEST", "FINAL-END")
    try:
        db = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
    except sqlite3.Error:
        return None
    try:
        rows = db.execute(
            "SELECT sequence, role, parts, metadata, searchable_text, message_id"
            " FROM messages WHERE chat_id = ? ORDER BY sequence DESC LIMIT 400",
            (chat_id,)).fetchall()
    except sqlite3.Error:
        db.close()
        return None
    finally:
        try:
            db.close()
        except sqlite3.Error:
            pass
    user_seq = None
    for row in rows:
        if row[1] == "user" and marker in (row[4] or ""):
            user_seq = row[0]
            break
    if user_seq is None:
        return None
    for row in rows:
        if row[1] != "assistant" or row[0] is None or row[0] <= user_seq:
            continue
        try:
            metadata = json.loads(row[3] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(metadata, dict):
            continue
        if metadata.get("status") != "completed" or not metadata.get("finalTextId"):
            continue
        try:
            parts = json.loads(row[2] or "[]")
        except (TypeError, ValueError):
            continue
        final_text = ""
        if isinstance(parts, list):
            for part in parts:
                if (isinstance(part, dict) and part.get("type") == "text"
                        and part.get("id") == metadata["finalTextId"]
                        and isinstance(part.get("text"), str)):
                    final_text = part["text"]
                    break
        if start_marker in final_text and end_marker in final_text:
            turn = metadata.get("requestSetId") or row[5]
            return {"native_completed": True, "native_model_calls": None,
                    "native_turn_id": str(turn)[:80] if isinstance(turn, str) else None,
                    "native_source": "agents-db"}
    return None


def completed(session_path, marker, log_root=None):
    if not SESSION.fullmatch(session_path or "") or not marker or len(marker) > 100:
        return None
    chat_id = session_path.rsplit("/", 1)[-1]
    root = Path(log_root or Path(os.environ.get("APPDATA", "")) / "QwenWorkCN" / "logs")
    logs = _recent_logs(root)
    reported_sessions = set()
    reported_turns = set()
    native_sessions = {}
    gateway_turns = set()
    for path in logs:
        try:
            with path.open("rb") as source:
                source.seek(max(0, path.stat().st_size - 4_000_000))
                raw = source.read()
        except OSError:
            continue
        for line in raw.decode("utf-8", errors="replace").splitlines():
            if marker not in line and chat_id not in line:
                continue
            start = line.find("{")
            if start < 0:
                continue
            try:
                event = json.loads(line[start:])
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            body = event.get("requestBody")
            if (isinstance(body, dict) and marker in str(body.get("prompt_preview") or "")
                    and body.get("status") == "completed" and body.get("stop_reason") == "end_turn"
                    and isinstance(body.get("session_id"), str)):
                session_id = body["session_id"]
                turn = body.get("turn_id")
                reported_sessions.add(session_id)
                if isinstance(turn, str) and len(turn) <= 80:
                    reported_turns.add(turn)
                    if turn in gateway_turns:
                        return {"native_completed": True, "native_model_calls": None,
                                "native_turn_id": turn}
                if session_id in native_sessions:
                    return {"native_completed": True,
                            "native_model_calls": native_sessions[session_id],
                            "native_turn_id": turn if isinstance(turn, str) and len(turn) <= 80 else None}
            turn = event.get("turnId")
            if (event.get("chatId") == chat_id and isinstance(event.get("sessionId"), str)
                    and event.get("status") == "completed"
                    and isinstance(event.get("modelCallsSubmitted"), int)
                    and event["modelCallsSubmitted"] > 0):
                session_id = event["sessionId"]
                native_sessions[session_id] = event["modelCallsSubmitted"]
                if session_id in reported_sessions:
                    return {"native_completed": True, "native_model_calls": event["modelCallsSubmitted"],
                            "native_turn_id": turn if isinstance(turn, str) and len(turn) <= 80 else None}
            if (event.get("sessionId") == chat_id and isinstance(turn, str) and len(turn) <= 80
                    and event.get("stopReason") == "end_turn"):
                gateway_turns.add(turn)
                if turn in reported_turns:
                    return {"native_completed": True, "native_model_calls": None,
                            "native_turn_id": turn}
    return completed_in_db(session_path, marker)
