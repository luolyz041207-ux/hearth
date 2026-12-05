#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hearth 桌面软件化 · 数据迁移与首次启动校验 参考实现（阿茶 #1922/#1958）

用途：打包版首次启动时，把随包 config + data 迁到目标（如 %APPDATA%\\Hearth\\），
做 family.jsonl 行级校验并记录 manifest。幂等可重跑；另附回退。

这是参考实现草稿，放阿茶自己的记忆目录，供有房间代码权限的 小满 / 选定的主控
采纳；阿茶无权、也不直接改房间代码、config.json 或现网 data。脚本默认不指向
现网数据，全部路径由参数传入。

用法：
  python this.py migrate  --src <随包目录> --dst <目标Hearth目录>
  python this.py verify   --data <data目录>
  python this.py rollback --backup <备份根> --dst <目标Hearth目录>
  python this.py selftest                      # 临时目录自测，不碰现网
"""

import argparse
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path


def now_str():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def verify_family_jsonl(path):
    """逐行 json.loads 校验，不逐字节比（协作时文件还在增长，逐字节会假失败）。"""
    path = Path(path)
    result = {"path": str(path), "exists": path.is_file(), "lines": 0, "bytes": 0,
              "last_id": None, "ok": False, "bad_line": None}
    if not path.is_file():
        return result
    result["bytes"] = path.stat().st_size
    with path.open("r", encoding="utf-8-sig") as f:
        for n, raw in enumerate(f, 1):
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                result["bad_line"] = n
                return result
            result["lines"] += 1
            if isinstance(obj, dict) and "id" in obj:
                result["last_id"] = obj["id"]
    result["ok"] = True
    return result


def _copy_file(src, dst):
    """先写 .tmp 再原子替换，避免半拷贝。"""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)

def install_personas(src, dst):
    """Install bundled style files only where a member has none; never replace edits."""
    source = Path(src) / "data" / "agents"
    target = Path(dst) / "data" / "agents"
    installed = []
    for persona in source.glob("*/persona.md"):
        dest = target / persona.parent.name / "persona.md"
        if not dest.exists():
            _copy_file(persona, dest)
            installed.append(persona.parent.name)
    return installed


def migrate(src, dst):
    """把随包 config + data 迁到目标；幂等，目标已存在就不覆盖。"""
    src, dst = Path(src), Path(dst)
    report = {"config": "", "data": "", "manifest": None, "verify": None}
    dst.mkdir(parents=True, exist_ok=True)

    cfg_src, cfg_dst = src / "config.json", dst / "config.json"
    if cfg_dst.exists():
        report["config"] = "skip-exists"
    elif cfg_src.is_file():
        _copy_file(cfg_src, cfg_dst)
        report["config"] = "copied"
    else:
        report["config"] = "missing-src"

    data_src, data_dst = src / "data", dst / "data"
    if data_dst.exists():
        report["data"] = "skip-exists"
    elif data_src.is_dir():
        shutil.copytree(data_src, data_dst)
        report["data"] = "copied"
    else:
        report["data"] = "missing-src"

    v = verify_family_jsonl(data_dst / "family.jsonl")
    report["verify"] = v
    if v["ok"]:
        manifest = {"migrated_at": now_str(), "family_jsonl": v,
                    "note": "阿茶参考实现；行级校验，逐字节比会因协作增长假失败"}
        mpath = dst / "manifest.json"
        mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        report["manifest"] = str(mpath)
    return report


def rollback(backup_root, dst):
    """用备份根里的 data 覆盖目标 data；覆盖前把现有 data 另存，不静默删。"""
    backup_root, dst = Path(backup_root), Path(dst)
    data_src, data_dst = backup_root / "data", dst / "data"
    report = {"backup_data": str(data_src), "src_exists": data_src.is_dir(), "kept": None, "dest": str(data_dst)}
    if not data_src.is_dir():
        return report
    dst.mkdir(parents=True, exist_ok=True)
    if data_dst.exists():
        keep = dst / ("data.bak-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        data_dst.rename(keep)
        report["kept"] = str(keep)
    shutil.copytree(data_src, data_dst)
    report["dest_verify"] = verify_family_jsonl(data_dst / "family.jsonl")
    return report


def selftest():
    """只在系统临时目录造数据，验证幂等/校验/回退，不碰现网。"""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src = root / "pkg"
        (src / "data").mkdir(parents=True)
        (src / "config.json").write_text('{"port":7931}', encoding="utf-8")
        fam = src / "data" / "family.jsonl"
        fam.write_text("\n".join(json.dumps({"id": i, "text": "x"}) for i in (1, 2, 3)) + "\n", encoding="utf-8")

        dst = root / "appdata" / "Hearth"
        r1 = migrate(src, dst)
        assert r1["config"] == "copied" and r1["data"] == "copied", r1
        assert r1["verify"]["ok"] and r1["verify"]["lines"] == 3, r1

        # 模拟用户在软件里新聊一条
        with (dst / "data" / "family.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"id": 4, "text": "user"}) + "\n")
        r2 = migrate(src, dst)  # 第二次：幂等，不能把目标覆盖回 3 行
        assert r2["config"] == "skip-exists" and r2["data"] == "skip-exists", r2
        assert r2["verify"]["lines"] == 4, "幂等失败：目标数据被源覆盖"

        # 坏行应被抓出
        bad = root / "bad.jsonl"
        bad.write_text(json.dumps({"id": 1}) + "\n" + "not-json\n", encoding="utf-8")
        vb = verify_family_jsonl(bad)
        assert not vb["ok"] and vb["bad_line"] == 2, vb

        # 回退：备份 1 行，覆盖目标，且保留原数据
        backup = root / "backup"
        (backup / "data").mkdir(parents=True)
        (backup / "data" / "family.jsonl").write_text(
            json.dumps({"id": 1, "text": "old"}) + "\n", encoding="utf-8")
        rb = rollback(backup, dst)
        assert rb["dest_verify"]["ok"] and rb["dest_verify"]["lines"] == 1, rb
        assert rb["kept"] and Path(rb["kept"]).is_dir(), "回退前未保留现有数据"

        print("SELFTEST OK")
        print(json.dumps({"migrate_1": r1, "migrate_2_idempotent": r2,
                          "verify_bad": vb, "rollback": rb}, ensure_ascii=False, indent=2))


def main():
    ap = argparse.ArgumentParser(description="Hearth 数据迁移参考实现（阿茶草稿）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("migrate")
    m.add_argument("--src", required=True)
    m.add_argument("--dst", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--data", required=True)
    r = sub.add_parser("rollback")
    r.add_argument("--backup", required=True)
    r.add_argument("--dst", required=True)
    sub.add_parser("selftest")
    args = ap.parse_args()
    if args.cmd == "migrate":
        print(json.dumps(migrate(args.src, args.dst), ensure_ascii=False, indent=2))
    elif args.cmd == "verify":
        print(json.dumps(verify_family_jsonl(Path(args.data) / "family.jsonl"), ensure_ascii=False, indent=2))
    elif args.cmd == "rollback":
        print(json.dumps(rollback(args.backup, args.dst), ensure_ascii=False, indent=2))
    elif args.cmd == "selftest":
        selftest()


if __name__ == "__main__":
    main()
