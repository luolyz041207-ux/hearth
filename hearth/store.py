"""消息存储：一个房间一个 jsonl 文件，只追加，不改写。"""

import json
import threading
from datetime import datetime


def now_ts():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


class Store:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.messages = []
        self.next_id = 1
        if path.exists():
            for raw in path.read_text(encoding="utf-8").splitlines():
                try:
                    item = json.loads(raw)
                except json.JSONDecodeError:
                    continue  # 半行或坏行：跳过，不让整份历史读不出来
                if isinstance(item, dict) and isinstance(item.get("id"), int):
                    self.messages.append(item)
                    self.next_id = max(self.next_id, item["id"] + 1)

    def append(self, item):
        with self.lock:
            item = {k: v for k, v in item.items() if v is not None}
            item["id"] = self.next_id
            item.setdefault("ts", now_ts())
            self.next_id += 1
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
            self.messages.append(item)
            return item

    def page(self, before_id, limit):
        with self.lock:
            older = [m for m in self.messages if m["id"] < before_id]
            return older[-limit:]

    def after(self, last_id):
        with self.lock:
            return [m for m in self.messages if m["id"] > last_id]

    def find(self, pred):
        with self.lock:
            return next((m for m in reversed(self.messages) if pred(m)), None)

    def recent(self, count, before_id=None):
        """最近的对话（只取 say），给成员当上下文。"""
        with self.lock:
            says = [m for m in self.messages if m.get("kind") == "say" and (before_id is None or m["id"] < before_id)]
            return says[-count:]
