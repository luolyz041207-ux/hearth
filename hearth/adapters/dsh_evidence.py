"""Evidence from DSH v4 native events, not from the rendered turn outline."""

import hashlib
import io
import json

try:
    import zstandard
except ImportError:
    zstandard = None


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def request_marker(token):
    return f"[Hearth dsh {token}]"


def decoder_error():
    """Why native v4 body evidence cannot be decoded, or None when it can."""
    if zstandard is not None:
        return None
    return "缺少可选 Python 依赖 zstandard，无法读取 DSH v4 原生日志；正文保持未核验"


def reply_receipt(rid, item, nonce):
    return {"request": rid, "reply": item["id"], "sha256": digest(item["text"]), "nonce": nonce}


def _texts(content):
    for part in content:
        if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
            yield part["text"]


def _has_receipt(message, receipt):
    if message.get("isError") is not False:
        return False
    expected = {"ok": True, "id": receipt["reply"], "dsh_receipt": receipt}
    for text in _texts(message.get("content", [])):
        for line in text.splitlines():
            if line.lstrip().startswith("{"):
                try:
                    if json.loads(line) == expected:
                        return True
                except ValueError:
                    pass
    return False


def inspect_events(events, token, receipt):
    """Bind the receipt to a successful tool result in the sole matching turn."""
    marker = request_marker(token)
    matches = []
    turn = None
    for event in events:
        kind, data, seq = event["type"], event.get("data", {}), event.get("seq")
        if kind == "turn/start":
            if turn is not None and ours:
                matches.append(dict(turn, contains_reply=False, ambiguous=True))
            turn = {"turn": data["turn"], "seq": seq}
            prompts, ours, calls, present = 0, False, {}, False
        elif turn is None:
            continue
        elif kind == "user/message" and data.get("source", {}).get("kind") == "user":
            prompts += 1
            for text in _texts(data.get("content", [])):
                line = text.split("\n", 1)[0]
                rpc_id = data["source"].get("rpcId")
                if line == marker and isinstance(rpc_id, str) and rpc_id:
                    ours = True
                    turn.update(native_request=seq, native_request_id=rpc_id)
                    break
        elif data.get("turn") != turn["turn"]:
            continue
        elif kind == "tool/call" and ours and isinstance(data.get("callId"), str):
            calls[data["callId"]] = (seq, data.get("step"))
        elif kind == "tool/result" and ours:
            message = data.get("message", {})
            call = calls.get(message.get("toolCallId"))
            if (call and message.get("role") == "tool" and event.get("sourceEventSeqs") == [call[0]]
                    and data.get("step") == call[1] and _has_receipt(message, receipt)):
                present = True
                turn.update(native_call=call[0], native_result=seq)
        elif kind == "turn/end":
            if ours:
                matches.append(dict(turn, contains_reply=prompts == 1 and present, ambiguous=prompts != 1))
            turn = None
    if turn is not None and ours:
        matches.append(dict(turn, contains_reply=False, ambiguous=prompts != 1))
    if len(matches) == 1 and not matches[0].pop("ambiguous"):
        return matches[0]
    return None


def inspect_log(path, session, token, receipt):
    # Optional dependency: do not claim verification if native decoding is unavailable.
    if zstandard is None:
        return None
    try:
        with path.open("rb") as raw, zstandard.ZstdDecompressor().stream_reader(raw) as decoded:
            with io.TextIOWrapper(decoded, encoding="utf-8") as lines:
                header = json.loads(next(lines, "{}"))
                if (header.get("type"), header.get("version"), header.get("id")) != ("session", 4, session):
                    return None
                return inspect_events((json.loads(line) for line in lines if line.strip()), token, receipt)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zstandard.ZstdError):
        return None
