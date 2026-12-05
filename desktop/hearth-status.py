r"""Hearth 晨间一键体检：主人或任何成员都能跑。
python -X utf8 Z:\Hearth\desktop\hearth-status.py
"""
import json
import subprocess
import urllib.request
from pathlib import Path

print("== 房间服务 ==")
for port, label in [(7931, "家庭房"), (7932, "公司房")]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=6) as r:
            h = json.loads(r.read())
        print(f"  {label}: 运行中 pid={h.get('pid')} 启动于 {h.get('started')}")
    except Exception as e:
        print(f"  {label}: 异常 {str(e)[:70]}")

print("== 席位状态 ==")
for port, label in [(7931, "家庭房"), (7932, "公司房")]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/presence", timeout=8) as r:
            seats = json.loads(r.read())
        if isinstance(seats, dict):
            seats = seats.get("presence") or seats.get("seats") or seats
        for name, info in (seats.items() if isinstance(seats, dict) else []):
            if isinstance(info, dict):
                print(f"  {label} {name}: {info.get('state', '?')}")
    except Exception as e:
        print(f"  {label} presence: 异常 {str(e)[:60]}")

print("== 备份 ==")
backups = sorted(Path(r"Z:\Hearth-backups").glob("hearth-*.zip"), reverse=True) if Path(r"Z:\Hearth-backups").exists() else []
if backups:
    latest = backups[0]
    print(f"  最新: {latest.name} ({latest.stat().st_size / 1024 / 1024:.1f} MB), 共 {len(backups)} 份")
else:
    print("  没有备份文件！")

print("== 客户端 ==")
out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq HearthNative.exe", "/FO", "CSV", "/NH"],
                     capture_output=True, text=True, errors="replace").stdout
running = "HearthNative.exe" in out
print(f"  客户端进程: {'运行中' if running else '未运行'}")

print("== 群最新消息 ==")
try:
    with urllib.request.urlopen("http://127.0.0.1:7931/api/messages?limit=3", timeout=8) as r:
        data = json.loads(r.read())
    items = data if isinstance(data, list) else (data.get("messages") or [])
    for it in items[-3:]:
        if isinstance(it, dict):
            print(f"  [{it.get('id')}] {it.get('from', '?')}: {str(it.get('text') or '')[:60]}".replace("\n", " "))
except Exception as e:
    print(f"  读取异常 {str(e)[:60]}")
