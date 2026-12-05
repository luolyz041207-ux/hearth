"""QwenWork desktop worker driven by the official local control API.

Transport: POST http://127.0.0.1:<port>/v1/control with the bearer token from
%APPDATA%/QwenWorkCN/cli-control/ (endpoint.json + <instance_id>/token). The
endpoint and token are re-read for every command because a client restart
rotates them.

Readback: %APPDATA%/QwenWorkCN/data/agents.db, opened read-only. An assistant
row is finished when its metadata carries status == "completed" and a
finalTextId pointing at the text part that is the final answer. No webview,
no DOM, no cloud remote-control pairing: the wire never leaves this machine.

Frame contract with the room adapter is unchanged:
  prepared  {kind: "prepared", marker}  - markers minted, submit imminent
  ack       {kind: "ack", marker}       - task accepted by the desktop
  receipt   {kind: "receipt", ok, code, detail, reply, evidence}
"""

import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from hearth.qwenwork_remote_protocol import HOST, SESSION, new_markers, wrap_prompt

PROTOCOL = "hearth-qwenwork-v1"

# -- cross-room desktop serialization -----------------------------------------
# Two rooms (family + company) each run a copy of this worker, but there is only
# one QwenWork desktop on this machine. Interleaved submits corrupt each other's
# receipt verification: that race produced the desktop-task-timeout ping-pong and
# the permanent "unconfirmed delivery" deadlock. A named mutex serializes the
# whole submit->completion cycle across processes; the kernel releases it when a
# holder process dies, so there is no stale-lock failure mode.

if sys.platform == "win32":
    import ctypes

    def _open_mutex():
        try:
            return ctypes.windll.kernel32.CreateMutexW(None, False, "HearthQwenWorkDesktop")
        except Exception:
            return None

    def _wait_mutex(handle, timeout_ms):
        rc = ctypes.windll.kernel32.WaitForSingleObject(handle, timeout_ms)
        return rc in (0, 0x80)  # WAIT_OBJECT_0 or WAIT_ABANDONED (owner died: we win)

    def _release_mutex(handle):
        ctypes.windll.kernel32.ReleaseMutex(handle)
else:  # pragma: no cover - deployment is windows-only; degrade to no locking
    def _open_mutex():
        return None

    def _wait_mutex(handle, timeout_ms):
        return True

    def _release_mutex(handle):
        return None
INSTRUCTION_LEAD_START = "start the answer with token "
INSTRUCTION_LEAD_END = "finish it with token "
MARKER_RE = re.compile(r"HEARTH-REQUEST-[0-9a-f]{24}")

TASK_FAILURE_STATES = {"failed", "cancelled", "canceled", "error", "interrupted", "rejected"}
TASK_SUCCESS_STATES = {"completed", "succeeded", "success", "finished", "done"}


def _appdata():
    return Path(os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming"))


def control_dir(base=None):
    return (Path(base) if base else _appdata() / "QwenWorkCN") / "cli-control"


def agents_db_path(base=None):
    return (Path(base) if base else _appdata() / "QwenWorkCN") / "data" / "agents.db"


def read_endpoint(base=None):
    """Current control endpoint; the client rotates port/instance on restart."""
    root = control_dir(base)
    endpoint = json.loads((root / "endpoint.json").read_text(encoding="utf-8"))
    token = (root / str(endpoint["instance_id"]) / "token").read_text(encoding="utf-8").strip()
    if not token or len(token) > 200:
        raise ValueError("control token malformed")
    return int(endpoint["port"]), token


def control_call(method, params=None, timeout=20, base=None):
    """One control round trip.

    Returns (result, error). error is None on success, otherwise a dict with
    kind in transport/http/control plus a machine readable code.
    """
    try:
        port, token = read_endpoint(base)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return None, {"kind": "endpoint", "code": "endpoint-missing", "detail": str(exc)[:120]}
    body = {"schema_version": "qwenwork.desktop-request.v1", "method": method,
            "params": params or {}}
    request = urllib.request.Request(
        "http://127.0.0.1:%d/v1/control" % port,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + token,
                 "Host": "127.0.0.1:%d" % port,
                 "User-Agent": "hearth-qwenwork-transport/2"},
        method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8", errors="replace"))
        except (ValueError, OSError):
            payload = {}
        error = payload.get("error") or {}
        return None, {"kind": "http", "code": str(error.get("code") or "HTTP_%d" % exc.code),
                      "status": exc.code, "detail": str(error.get("message") or "")[:200]}
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return None, {"kind": "transport", "code": "transport-error", "detail": str(exc)[:200]}
    except (ValueError, UnicodeDecodeError) as exc:
        return None, {"kind": "transport", "code": "bad-response", "detail": str(exc)[:200]}
    if not isinstance(payload, dict):
        return None, {"kind": "transport", "code": "bad-response", "detail": "non-object payload"}
    if payload.get("ok") is not True:
        error = payload.get("error") or {}
        return None, {"kind": "control", "code": str(error.get("code") or "control-error"),
                      "detail": str(error.get("message") or "")[:200],
                      "retryable": bool(error.get("retryable"))}
    return payload.get("data"), None


def open_db(base=None):
    path = agents_db_path(base)
    if not path.is_file():
        return None
    try:
        db = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
    except sqlite3.Error:
        return None
    return db


def internal_chat_id(db, chat_id):
    """Newer desktop builds expose public chat UUIDs while messages keep internal ids."""
    try:
        row = db.execute("SELECT chat_id FROM session_public_ids WHERE public_id = ?", (chat_id,)).fetchone()
    except sqlite3.Error:
        row = None
    return row[0] if row and isinstance(row[0], str) else chat_id


def resolve_control_session(chat_id, base=None):
    """Map a web chat uuid to the desktop control session id via sub_chats."""
    db = open_db(base)
    if db is None:
        return None
    try:
        internal = internal_chat_id(db, chat_id)
        row = db.execute("SELECT id FROM sub_chats WHERE chat_id = ? ORDER BY updated_at DESC",
                         (internal,)).fetchone()
        return row[0] if row and isinstance(row[0], str) and len(row[0]) <= 80 else None
    except sqlite3.Error:
        return None
    finally:
        db.close()


def _text_parts(row_parts):
    try:
        parts = json.loads(row_parts)
    except (TypeError, ValueError):
        return []
    if not isinstance(parts, list):
        return []
    return [p for p in parts if isinstance(p, dict) and p.get("type") == "text"
            and isinstance(p.get("text"), str)]


def read_turn(db, chat_id, marker):
    chat_id = internal_chat_id(db, chat_id)
    """Locate the user turn carrying the marker and its finished assistant answer.

    Returns dict(assistant=row dict, final_text=str) or None. Fails closed: only
    a completed turn with an explicit final text part counts.
    """
    try:
        rows = db.execute(
            "SELECT id, message_id, sequence, role, parts, metadata, searchable_text"
            " FROM messages WHERE chat_id = ? ORDER BY sequence DESC LIMIT 400",
            (chat_id,)).fetchall()
    except sqlite3.Error:
        return None
    user_seq = None
    for row in rows:
        role = row[3]
        searchable = row[6] or ""
        if role == "user" and marker in searchable:
            user_seq = row[2]
            break
    if user_seq is None:
        return None
    for row in rows:
        if row[3] != "assistant" or row[2] is None or row[2] <= user_seq:
            continue
        try:
            metadata = json.loads(row[5] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(metadata, dict):
            continue
        if metadata.get("status") != "completed" or not metadata.get("finalTextId"):
            continue
        final_id = metadata["finalTextId"]
        texts = _text_parts(row[4])
        final = None
        for part in texts:
            if part.get("id") == final_id:
                final = part["text"]
                break
        if final is None and len(texts) == 1:
            final = texts[0]["text"]
        if not isinstance(final, str) or not final.strip():
            continue
        return {"sequence": row[2], "message_id": row[1], "final_text": final,
                "turn_id": metadata.get("requestSetId") or row[1],
                "task_status": metadata.get("taskStatus"),
                "result_subtype": metadata.get("resultSubtype")}
    return None


def failed_turn(db, chat_id, marker):
    """Locate a terminal assistant row after the marked user prompt.

    Some desktop failures (for example a quota rejection) are written to
    agents.db as a failed assistant turn while task.get keeps reporting a
    running state. Treat that database row as the native terminal result so the
    room can fail fast instead of spending the whole task budget in an
    "unconfirmed" wait.
    """
    chat_id = internal_chat_id(db, chat_id)
    try:
        rows = db.execute(
            "SELECT id, message_id, sequence, role, parts, metadata, searchable_text"
            " FROM messages WHERE chat_id = ? ORDER BY sequence DESC LIMIT 400",
            (chat_id,)).fetchall()
    except sqlite3.Error:
        return None
    user_seq = None
    for row in rows:
        if row[3] == "user" and marker in (row[6] or ""):
            user_seq = row[2]
            break
    if user_seq is None:
        return None
    for row in rows:
        if row[3] != "assistant" or row[2] is None or row[2] <= user_seq:
            continue
        try:
            metadata = json.loads(row[5] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(metadata, dict):
            continue
        status = str(metadata.get("status") or "").lower()
        task_status = str(metadata.get("taskStatus") or "").lower()
        result_subtype = str(metadata.get("resultSubtype") or "").lower()
        if not (status in TASK_FAILURE_STATES or task_status in TASK_FAILURE_STATES
                or result_subtype in TASK_FAILURE_STATES):
            continue
        return {"sequence": row[2], "message_id": row[1],
                "turn_id": metadata.get("requestSetId") or row[1],
                "status": status or None, "task_status": task_status or None,
                "result_subtype": result_subtype or None}
    return None


def cut_reply(body, markers):
    """Cut the final answer out of the assistant text by its markers.

    The source here is the assistant's own final text part (never the prompt),
    so instruction echoes can only appear if the model quotes them; those lines
    are skipped the same way the legacy transcript cutter did.
    """
    start_token = markers["start"]
    end_token = markers["end"]
    def occurrences(token, lead):
        hits = []
        at = body.find(token)
        while at >= 0:
            if lead not in body[max(0, at - 80):at]:
                hits.append(at)
            at = body.find(token, at + len(token))
        return hits

    starts = occurrences(start_token, INSTRUCTION_LEAD_START)
    if len(starts) != 1:
        # Zero markers means no final block; more than one means corruption.
        # Either way there is no unambiguous answer to trust.
        return None
    start = starts[0]
    ends = [at for at in occurrences(end_token, INSTRUCTION_LEAD_END)
            if at >= start + len(start_token)]
    if len(ends) != 1:
        return None
    end = ends[0]
    text = body[start + len(start_token):end]
    if "write only your actual answer" in text:
        return None
    # Drop lines that are nothing but a stray marker echo; keep real content.
    tokens = set(markers.values())
    kept = [line for line in text.splitlines() if line.strip() not in tokens]
    text = "\n".join(kept)
    # The request nonce is content-free: the model may cite it inside real
    # prose while auditing the delivery chain itself (round #5902 did exactly
    # that, and the strict residue check then rejected the finished answer for
    # 40s until the worker timed out). Strip the nonce, keep the prose. Only
    # surviving structural tokens mean corruption.
    text = text.replace(markers["request"], "")
    if markers["start"] in text or markers["end"] in text:
        return None
    return text.strip() or None


def verified_reply(db, chat_id, markers, session_path):
    """Full readback + verification chain. Returns (reply, evidence) or (None, None)."""
    turn = read_turn(db, chat_id, markers["request"])
    if not turn:
        return None, None
    reply = cut_reply(turn["final_text"], markers)
    if not reply or len(reply) > 8000:
        return None, None
    evidence = {"session_path": session_path, "request_marker": markers["request"],
                "final_block": True, "finished": True,
                "transport": "qwenwork-desktop-control",
                "turn_id": str(turn.get("turn_id") or "")[:80],
                "message_id": str(turn.get("message_id") or "")[:80]}
    return reply, evidence


class Worker:
    def __init__(self, input_stream, output_stream, base=None):
        self.input = input_stream
        self.output = output_stream
        self.base = base  # test hook: overrides the QwenWorkCN appdata root
        self._mutex = _open_mutex()

    def send(self, frame):
        frame = dict(frame, protocol=PROTOCOL)
        self.output.write(json.dumps(frame, ensure_ascii=True) + "\n")
        self.output.flush()

    def receipt(self, command, ok, code, detail, reply=None, evidence=None):
        frame = {"kind": "receipt", "id": command.get("id"), "ok": bool(ok),
                 "code": code, "detail": detail}
        if isinstance(reply, str):
            frame["reply"] = reply
        if evidence:
            frame["evidence"] = evidence
        self.send(frame)

    # -- session resolution ---------------------------------------------------

    def resolve(self, session_path):
        """chat uuid + control session id for a session path, or (None, None)."""
        if not SESSION.fullmatch(session_path or ""):
            return None, None
        chat_id = session_path.rsplit("/", 1)[-1]
        control_id = resolve_control_session(chat_id, self.base)
        return chat_id, control_id

    def check_marker_binding(self, chat_id, marker):
        """The stored last-request marker must exist in the chat history."""
        if not marker or not MARKER_RE.fullmatch(marker):
            return True
        db = open_db(self.base)
        if db is None:
            return False
        try:
            row = db.execute(
                "SELECT 1 FROM messages WHERE chat_id = ? AND role = 'user'"
                " AND searchable_text LIKE ? LIMIT 1",
                (chat_id, "%" + marker + "%")).fetchone()
            return row is not None
        except sqlite3.Error:
            return False
        finally:
            db.close()

    # -- commands ---------------------------------------------------------------

    def cmd_status(self, command):
        session_path = command.get("session_path") or ""
        chat_id, control_id = self.resolve(session_path)
        if not chat_id or not control_id:
            self.receipt(command, False, "no-engine", "session-not-in-task-list")
            return
        result, error = control_call("desktop.status", timeout=10, base=self.base)
        if error:
            code = error.get("code") or "control-unreachable"
            detail = "control-auth-failed" if "AUTH" in code.upper() else "control-api-unreachable"
            self.receipt(command, False, "no-engine", detail)
            return
        found, error = control_call("session.get", {"session_id": control_id},
                                    timeout=10, base=self.base)
        if error:
            detail = ("session-not-in-task-list" if "NOT_FOUND" in str(error.get("code") or "")
                      else "control-api-unreachable")
            self.receipt(command, False, "no-engine", detail)
            return
        if not command.get("allow_rebind"):
            marker = command.get("last_request_marker") or ""
            if MARKER_RE.fullmatch(marker) and not self.check_marker_binding(chat_id, marker):
                self.receipt(command, False, "no-engine", "last-request-not-in-session")
                return
        self.receipt(command, True, "ready", "desktop control api ready",
                     evidence={"session_path": session_path})

    def cmd_deliver(self, command):
        session_path = command.get("session_path") or ""
        prompt = command.get("prompt") or ""
        chat_id, control_id = self.resolve(session_path)
        if not chat_id or not control_id or not prompt.strip():
            self.receipt(command, False, "no-engine", "session-not-in-task-list")
            return
        # Serialize against the other room's worker: hold the desktop mutex for the
        # whole submit->completion cycle. The wait cap matches the worst-case task
        # budget; on timeout the round is a clean deterministic rejection (same
        # semantics as desktop-busy) so the room may retry instead of corrupting.
        if self._mutex and not _wait_mutex(self._mutex, 660000):
            self.receipt(command, False, "no-engine", "desktop-queue-timeout")
            return
        try:
            self._deliver_locked(command, chat_id, control_id, session_path, prompt)
        finally:
            if self._mutex:
                _release_mutex(self._mutex)

    def _deliver_locked(self, command, chat_id, control_id, session_path, prompt):
        markers = new_markers()
        # The marker frame goes out before the submit: a crash mid-transport must
        # never look like "nothing was sent".
        self.send({"kind": "prepared", "id": command.get("id"), "marker": markers["request"]})
        task, error = self.submit(control_id, wrap_prompt(prompt, markers))
        if error:
            self.fail_submit(command, error, session_path, markers)
            return
        task_id = str((task or {}).get("task_id") or (task or {}).get("id") or "")[:80]
        self.send({"kind": "ack", "id": command.get("id"), "marker": markers["request"]})
        self.await_completion(command, chat_id, session_path, markers, task_id)

    def submit(self, control_id, prompt):
        """task.submit with one idempotent retry on transport-level failure.

        The request id makes the retry safe: the desktop deduplicates identical
        request id + payload pairs instead of running the prompt twice.
        """
        request_id = str(uuid.uuid4())
        params = {"session_id": control_id, "prompt": prompt, "request_id": request_id}
        data, error = control_call("task.submit", params, timeout=20, base=self.base)
        if error and error.get("kind") == "transport":
            data, error = control_call("task.submit", params, timeout=20, base=self.base)
        if error:
            return None, error
        task = (data or {}).get("task") if isinstance(data, dict) else None
        return task or data or {}, None

    def fail_submit(self, command, error, session_path, markers):
        code = str(error.get("code") or "")
        if error.get("kind") == "transport":
            # The submit may or may not have arrived: this round is unconfirmed and
            # the read-only recovery path owns it from here.
            self.receipt(command, False, "delivery-unconfirmed",
                         "control-submit-" + (error.get("code") or "transport-error"),
                         evidence={"session_path": session_path,
                                   "request_marker": markers["request"]})
            return
        if "BUSY" in code.upper():
            # Deterministic rejection before anything ran: safe to retry later.
            self.receipt(command, False, "no-engine", "desktop-busy")
            return
        self.receipt(command, False, "no-engine",
                     ("control-submit-" + code.lower())[:60] or "control-submit-failed")

    def await_completion(self, command, chat_id, session_path, markers, task_id):
        try:
            budget = max(5, min(600, int(command.get("timeout_sec") or 180)))
        except (TypeError, ValueError):
            budget = 180
        deadline = time.monotonic() + budget
        failure = None
        while time.monotonic() < deadline:
            native_failure = None
            db = open_db(self.base)
            if db is not None:
                try:
                    reply, evidence = verified_reply(db, chat_id, markers, session_path)
                    if not reply:
                        native_failure = failed_turn(db, chat_id, markers["request"])
                finally:
                    db.close()
                if reply:
                    evidence = dict(evidence, task_id=task_id)
                    self.receipt(command, True, "replied", "桌面任务完成，正文已从本地库核验",
                                 reply=reply, evidence=evidence)
                    return
                if native_failure:
                    failure = native_failure
                    break
            if task_id:
                data, error = control_call("task.get", {"task_id": task_id}, timeout=10,
                                           base=self.base)
                if not error:
                    task = (data or {}).get("task") if isinstance(data, dict) else None
                    state = str((task or data or {}).get("state") or "").lower()
                    if state in TASK_FAILURE_STATES:
                        failure = {"state": state}
                        break
            time.sleep(1.5)
        if failure:
            state = failure.get("status") or failure.get("task_status") or failure.get("state")
            subtype = failure.get("result_subtype")
            evidence = {"session_path": session_path,
                        "request_marker": markers["request"],
                        "native_failed": True,
                        "native_source": "agents-db" if failure.get("sequence") else "task.get",
                        "native_status": state,
                        "native_result_subtype": subtype,
                        "native_turn_id": str(failure.get("turn_id") or "")[:80] or None,
                        "message_id": str(failure.get("message_id") or "")[:80] or None}
            detail = "原会话任务已终止：" + str(state or "failed")
            if subtype and subtype != state:
                detail += "（" + str(subtype) + "）"
            self.receipt(command, False, "native-error", detail,
                         evidence={key: value for key, value in evidence.items()
                                   if value is not None})
            return
        self.receipt(command, False, "delivery-unconfirmed",
                     "desktop-task-timeout",
                     evidence={"session_path": session_path,
                               "request_marker": markers["request"]})

    def cmd_recover(self, command):
        session_path = command.get("session_path") or ""
        marker = command.get("request_marker") or ""
        chat_id, control_id = self.resolve(session_path)
        if not chat_id or not MARKER_RE.fullmatch(marker):
            self.receipt(command, False, "delivery-unconfirmed", "原会话或标记无效")
            return
        db = open_db(self.base)
        if db is None:
            self.receipt(command, False, "delivery-unconfirmed", "桌面本地库不可读")
            return
        try:
            reply, evidence = verified_reply(db, chat_id,
                                             {"request": marker,
                                              "start": marker.replace("REQUEST", "FINAL-START"),
                                              "end": marker.replace("REQUEST", "FINAL-END")},
                                             session_path)
        finally:
            db.close()
        if not reply:
            self.receipt(command, False, "delivery-unconfirmed", "原任务最终正文未在桌面库出现")
            return
        self.receipt(command, True, "replied", "原任务正文已从桌面本地库核验",
                     reply=reply, evidence=evidence)

    def cmd_inspect(self, command):
        result, error = control_call("desktop.status", timeout=10, base=self.base)
        state = {"host": HOST, "target": error is None,
                 "transport": "desktop-control"}
        if error:
            state["error"] = error.get("code")
        frame = {"kind": "receipt", "id": command.get("id"), "ok": error is None,
                 "code": "ready" if not error else "no-engine",
                 "detail": "control api ready" if not error else str(error.get("code"))[:60],
                 "state": state}
        self.send(frame)

    # -- main loop ----------------------------------------------------------------

    def run(self):
        for line in self.input:
            try:
                command = json.loads(line)
            except (TypeError, ValueError):
                continue
            if not isinstance(command, dict):
                continue
            action = command.get("action")
            try:
                if action == "stop":
                    return
                if action == "status":
                    self.cmd_status(command)
                elif action == "deliver":
                    self.cmd_deliver(command)
                elif action == "recover":
                    self.cmd_recover(command)
                elif action == "inspect":
                    self.cmd_inspect(command)
            except Exception as exc:  # never die silently with a command in flight
                try:
                    self.receipt(command, False, "delivery-unconfirmed",
                                 "worker-error-" + type(exc).__name__)
                except Exception:
                    return


def main():
    input_stream = sys.stdin or os.fdopen(0, "r", encoding="utf-8", closefd=False)
    if hasattr(input_stream, "reconfigure"):
        input_stream.reconfigure(encoding="utf-8")
    output_stream = sys.stdout or os.fdopen(1, "w", encoding="utf-8", closefd=False)
    if hasattr(output_stream, "reconfigure"):
        output_stream.reconfigure(encoding="utf-8")
    Worker(input_stream, output_stream).run()


if __name__ == "__main__":
    main()
