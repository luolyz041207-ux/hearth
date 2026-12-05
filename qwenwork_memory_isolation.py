"""QwenWork 客户端级记忆隔离工具。

默认只做审计，不改动文件。真正隔离需要显式加 --apply；恢复用 --restore。
设计原则：不把家庭/公司记忆正文复制进报告或房间数据，只输出计数、哈希和文件路径。
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

SCOPE_WORDS = {
    "family": ("家庭", "家里", "家族", "family", "Hearth 家庭"),
    "company": ("公司", "企业", "company", "人事", "仓储", "报销"),
}
MANAGED_FILES = ("MEMORY.md", "USER.md", "AGENTS.md")
STATE_PREFIXES = (".index.sqlite", ".hash-state.json", ".memory_meta.json")

BOUNDARY_AGENTS = """# QwenWork 记忆边界

- 这里只保存跨场景都允许公开的最小偏好，不保存家庭或公司工程事实。
- 家庭工程事实只从家庭房间共享资料读取；公司工程事实只从公司房间共享资料读取。
- 不把任一房间、会话或账号记忆中的事实带入另一个房间。
- 不保存密码、令牌、Cookie、私钥、员工隐私或业务明细。
"""

BOUNDARY_MEMORY = """# MEMORY

本文件已被 qwenwork_memory_isolation.py 重置为最小边界记忆。

- 不保存家庭工程事实。
- 不保存公司工程事实。
- 跨房间事实必须以对应房间的共享资料为准。
"""

BOUNDARY_USER = """# USER

仅保留跨场景安全偏好：回答要直接、诚实，不确定就明说；不要访问或输出凭据。
"""


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def scope_counts(text):
    return {scope: sum(text.count(word) for word in words) for scope, words in SCOPE_WORDS.items()}


def audit(root):
    files = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = str(path.relative_to(root))
        try:
            text = path.read_text(encoding="utf-8", errors="replace") if path.stat().st_size <= 1024 * 1024 else ""
        except OSError:
            text = ""
        files.append({
            "path": rel,
            "bytes": path.stat().st_size,
            "sha256": sha256(path),
            "scope_hits": scope_counts(text),
        })
    return files


def qwenwork_running():
    if os.name != "nt":
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq QwenWorkCN.exe"], capture_output=True,
                             text=True, timeout=10).stdout
        return "QwenWorkCN.exe" in out
    except (OSError, subprocess.SubprocessError):
        return False


def copy_tree_files(source, target):
    count = 0
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(source)
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        count += 1
    return count


def memory_artifact(path):
    name = path.name.lower()
    return (name in {"memory.md", "user.md", "agents.md"}
            or name.startswith((".memory", ".user", ".seed-memory", ".seed-user",
                                ".index.sqlite", ".hash-state.json", ".memory_meta.json"))
            or name.endswith(".reflection-bak"))


def isolation_targets(root):
    for path in sorted(root.iterdir()):
        if path.is_file() and memory_artifact(path):
            yield path
    memory = root / "memory"
    if memory.exists():
        yield from (p for p in sorted(memory.rglob("*")) if p.is_file())


def apply_isolation(root, backup_root):
    if qwenwork_running():
        raise SystemExit("QwenWorkCN 正在运行。先完全退出千问办公客户端，再重新运行 --apply；脚本不会替你杀进程。")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = backup_root / f"pre-isolation-{stamp}"
    backup.mkdir(parents=True, exist_ok=False)
    copied = copy_tree_files(root, backup / "awareness-main")
    removed = []
    for path in isolation_targets(root):
        rel = str(path.relative_to(root))
        try:
            path.unlink()
            removed.append(rel)
        except FileNotFoundError:
            pass
    (root / "memory").mkdir(exist_ok=True)
    (root / "AGENTS.md").write_text(BOUNDARY_AGENTS, encoding="utf-8")
    (root / "MEMORY.md").write_text(BOUNDARY_MEMORY, encoding="utf-8")
    (root / "USER.md").write_text(BOUNDARY_USER, encoding="utf-8")
    report = {
        "ok": True,
        "mode": "apply",
        "backup": str(backup),
        "copied_files": copied,
        "removed_injected_files": removed,
        "note": "原文件已备份；索引/元状态已移除，客户端下次启动应重建。",
    }
    (backup / "isolation-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def restore(root, backup):
    source = backup / "awareness-main"
    if not source.is_dir():
        raise SystemExit(f"备份里没有 awareness-main：{backup}")
    if qwenwork_running():
        raise SystemExit("QwenWorkCN 正在运行。先完全退出客户端，再恢复。")
    for path in list(isolation_targets(root)):
        if not (source / path.relative_to(root)).exists():
            path.unlink(missing_ok=True)
    count = copy_tree_files(source, root)
    return {"ok": True, "mode": "restore", "restored_files": count, "from": str(backup)}


def main():
    parser = argparse.ArgumentParser(description="审计/隔离/恢复 QwenWork 客户端级记忆注入")
    parser.add_argument("--root", type=Path, default=Path.home() / ".qwenworkcn" / "awareness" / "main")
    parser.add_argument("--backup-root", type=Path, default=Path.home() / ".qwenworkcn" / "awareness" / "isolation-backups")
    parser.add_argument("--apply", action="store_true", help="备份后清空客户端级注入记忆，换成最小边界记忆")
    parser.add_argument("--restore", type=Path, help="从指定 pre-isolation 备份恢复")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    root = args.root
    if not root.is_dir():
        raise SystemExit(f"找不到 QwenWork awareness 目录：{root}")
    if args.restore:
        result = restore(root, args.restore)
    elif args.apply:
        result = apply_isolation(root, args.backup_root)
    else:
        files = audit(root)
        result = {
            "ok": True,
            "mode": "audit",
            "root": str(root),
            "files": len(files),
            "managed_files": [x for x in files if x["path"] in MANAGED_FILES],
            "memory_files": [x for x in files if x["path"].startswith("memory" + os.sep)],
            "state_files": [x for x in files if x["path"].startswith(STATE_PREFIXES)],
            "running": qwenwork_running(),
            "note": "这只是审计；加 --apply 才会备份并重置客户端级注入记忆。",
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
