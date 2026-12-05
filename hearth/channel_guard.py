"""Read-only binding watch for the five Hearth channels.

Never resends prompts or starts a second bridge when delivery is uncertain.
"""

import argparse
import json
import os
import re
import time
import urllib.request
from pathlib import Path

from .config import load


QWEN_PATH = re.compile(r"^/app/chat/[0-9a-f-]{36}$")


def _read(path):
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def inspect(config, presence=None):
    if presence is None:
        url = f"http://{config.host}:{config.port}/api/presence"
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=5) as response:
                presence = json.load(response).get("seats") or {}
        except (OSError, ValueError):
            presence = {}
    agents = config.data_dir / "agents"
    results = {}
    for member in config.members:
        folder = agents / member.name
        options = member.options
        kind = member.adapter
        if kind == "grok_cli":
            bound = bool(_read(folder / "session.txt"))
        elif kind == "workbuddy_native":
            bound = bool(options.get("session_id") or options.get("recovery_session_id"))
        elif kind == "dsh_bridge":
            bound = bool(options.get("session") and Path(options.get("bridge") or "").is_file())
        elif kind == "devin_acp":
            bound = bool(_read(folder / "session.txt"))
        elif kind == "qwenwork_webview":
            try:
                saved = json.loads(_read(folder / "qwenwork-session.json"))
                bound = bool(QWEN_PATH.fullmatch(saved.get("session_path") or ""))
            except (ValueError, TypeError):
                bound = False
        else:
            bound = False
        blocked = False
        if kind == "qwenwork_webview":
            for journal in folder.glob("qwenwork-turn-*.json"):
                try:
                    if json.loads(_read(journal)).get("state") == "unconfirmed":
                        blocked = True
                        break
                except (ValueError, TypeError):
                    blocked = True
                    break
        state = presence.get(member.name, {}).get("state") or "down"
        results[member.name] = {
            "adapter": kind, "bound": bound, "presence": state,
            "uncertain_delivery": blocked, "ready": bound and state == "ok" and not blocked,
        }
    return results


def main():
    parser = argparse.ArgumentParser(description="Read-only Hearth binding check; no model calls or resends")
    parser.add_argument("--config", default=os.environ.get("HEARTH_CONFIG"))
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    config = load(args.config)
    while True:
        print(json.dumps(inspect(config), ensure_ascii=False), flush=True)
        if not args.watch:
            return
        time.sleep(60)


if __name__ == "__main__":
    main()
