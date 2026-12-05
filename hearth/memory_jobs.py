"""Daily memory housekeeping: a digest of today's engineering rounds (no small talk)."""

import os
import time
from pathlib import Path


def digest(store, owner, day, out_dir):
    """Write data/digests/<day>.md from today's task-mode rounds and return its path."""
    messages = [m for m in store.after(0) if str(m.get("ts", "")).startswith(day)]
    starters = {m["id"] for m in messages if
                (m.get("from") == owner and m.get("kind") == "say" and m.get("mode") == "task")
                or m.get("kind") == "collection"}
    lines = [f"# {day} 家庭工程群 · 工程记录（房间自动整理，不含日常闲聊）", ""]
    for m in messages:
        if m["id"] in starters:
            who = owner if m.get("from") == owner else "群文件征集"
            lines += ["", f"## #{m['id']} {m['ts'][11:16]} {who}：{m.get('text', '')[:600]}"]
        elif m.get("reply_to") in starters:
            if m.get("kind") == "say":
                lines.append(f"- {m['from']}（#{m['id']}）：{m.get('text', '')[:1200]}")
            elif m.get("kind") == "file":
                lines.append(f"- {m['from']} 提交群文件《{(m.get('file') or {}).get('name', '')}》")
            elif m.get("state") in ("failed", "noreply", "unconfirmed"):
                lines.append(f"- [{m.get('seat')} {m.get('state')}] {m.get('text', '')[:300]}")
    if len(lines) <= 2:
        lines.append("今天没有任务模式的工程记录。")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{day}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def updated_today(path, day):
    """True when the file exists and was modified on <day> (local time)."""
    try:
        return time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(path))) == day
    except OSError:
        return False
