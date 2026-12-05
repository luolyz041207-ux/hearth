"""Choose the existing room without creating a second writer."""

import json
import os
import urllib.request
from pathlib import Path


def canonical_path():
    configured = os.environ.get("HEARTH_CANONICAL_CONFIG")
    return Path(configured) if configured else Path("Z:/Hearth/config.json")


def canonical_config():
    path = canonical_path()
    if not path.is_file():
        return None
    try:
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))
        data = Path(cfg.get("data_dir") or "data")
        if not data.is_absolute():
            data = path.parent / data
        names = [m["name"] for m in cfg["members"]]
        if (not names or len(names) != len(set(names))
                or cfg.get("room", {}).get("id") != "family"
                or cfg.get("host") not in ("127.0.0.1", "localhost")
                or not (data / "family.jsonl").is_file()
                or not (data / "group-files" / "index.jsonl").is_file()
                or not (data / "agents").is_dir()):
            return None
        return path, cfg, data
    except (OSError, ValueError, KeyError, TypeError):
        return None


def backend_matches(config, data):
    """An occupied port is ours only if it serves the same roster and history."""
    port = int(config["port"])
    url = f"http://127.0.0.1:{port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with (data / "family.jsonl").open("rb") as fh:
            fh.seek(max(0, (data / "family.jsonl").stat().st_size - 65536))
            last = json.loads(fh.read().splitlines()[-1])
        with opener.open(url + "/api/room", timeout=3) as response:
            room = json.load(response)
        expected = [m["name"] for m in config["members"]]
        actual = [m["name"] for m in room.get("members", [])]
        if (room.get("room", {}).get("id") != config.get("room", {}).get("id")
                or room.get("owner") != config.get("owner")
                or len(actual) != len(expected) or set(actual) != set(expected)):
            return False
        with opener.open(url + f"/api/messages?after={last['id'] - 1}", timeout=3) as response:
            messages = json.load(response).get("messages", [])
        return any(m == last for m in messages)
    except (OSError, ValueError, KeyError, TypeError):
        return False
