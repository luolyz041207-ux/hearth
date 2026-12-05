"""读取并校验 config.json。路径里的 %VAR% / ~ 都会展开。"""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def expand(value):
    if isinstance(value, str):
        return os.path.expanduser(os.path.expandvars(value))
    if isinstance(value, list):
        return [expand(v) for v in value]
    if isinstance(value, dict):
        return {k: expand(v) for k, v in value.items()}
    return value


@dataclass
class Member:
    name: str
    avatar: str
    color: str
    adapter: str
    options: dict = field(default_factory=dict)
    title: str = ""


@dataclass
class Config:
    host: str
    port: int
    room_id: str
    room_title: str
    room_subtitle: str
    owner: str
    reply_timeout: int
    context_messages: int
    post_token: str
    data_dir: Path
    members: list
    project_dirs: list = field(default_factory=list)   # 家庭工程项目范围：成员在这些目录里有最高权限
    code_editors: list = field(default_factory=lambda: ["选定的主控", "小满"])  # 可直接改房间代码的人
    memory_schedule: str = ""                           # 每天几点整理记忆，例如 "23:30"；空表示不定时
    owner_facts: list = field(default_factory=list)     # 主人确认的事实，优先级最高
    discussion_rounds: int = 3                          # 讨论模式最多几轮互相回应（含第一轮）
    discussion_lead: str = ""                           # 讨论汇总人，空表示最后一轮第一个回复的人
    share_wheel_enabled: bool = False                   # 家庭闲聊话题转盘；公司/工程房应显式关闭
    room_scope: str = "家庭"                              # 房间资料边界用词：家庭/公司等
    room_links: list = field(default_factory=list)         # 统一窗口可切换的本地房间：id/title/url

    def public(self):
        """给浏览器看的部分：不含任何路径、会话编号、令牌。"""
        return {
            "room": {"id": self.room_id, "title": self.room_title, "subtitle": self.room_subtitle},
            "owner": self.owner,
            "replyTimeout": self.reply_timeout,
            "members": [{"name": m.name, "avatar": m.avatar, "color": m.color, "adapter": m.adapter, "title": m.title} for m in self.members],
            "roomLinks": self.room_links,
        }


def load(path=None):
    path = Path(path or os.environ.get("HEARTH_CONFIG") or ROOT / "config.json")
    if not path.exists():
        raise SystemExit(f"找不到配置文件 {path}。先把 config.example.json 复制成 config.json 再改。")
    raw = expand(json.loads(path.read_text(encoding="utf-8-sig")))  # 记事本存的 UTF-8 带 BOM 也能读
    room = raw.get("room") or {}
    members = []
    for m in raw.get("members") or []:
        if not m.get("name") or not m.get("adapter"):
            raise SystemExit("members 里每一项都要有 name 和 adapter")
        members.append(Member(name=m["name"], avatar=m.get("avatar") or m["name"][:1], color=m.get("color") or "#5b6472",
                              adapter=m["adapter"], options=m.get("options") or {}, title=m.get("title") or ""))
    names = [m.name for m in members]
    owner = raw.get("owner") or "主人"
    if len(set(names)) != len(names) or owner in names or "system" in names:
        raise SystemExit("成员名字不能重复，也不能和主人或 system 同名")
    data_dir = Path(raw.get("data_dir") or "data")
    if not data_dir.is_absolute():
        data_dir = (path.parent / data_dir).resolve()
    return Config(
        host=raw.get("host") or "127.0.0.1",
        port=int(raw.get("port") or 7931),
        room_id=room.get("id") or "family",
        room_title=room.get("title") or "家庭工程",
        room_subtitle=room.get("subtitle") or "主人说一句，大家各回一句",
        owner=owner,
        reply_timeout=int(raw.get("reply_timeout_sec") or 200),
        context_messages=int(raw.get("context_messages") or 12),
        post_token=raw.get("post_token") or "",
        data_dir=data_dir,
        members=members,
        project_dirs=[str(Path(p)) for p in raw.get("project_dirs") or []],
        code_editors=raw.get("code_editors") or ["选定的主控", "小满"],
        memory_schedule=raw.get("memory_schedule") or "",
        owner_facts=[str(f) for f in raw.get("owner_facts") or []],
        discussion_rounds=int(raw.get("discussion_rounds") or 3),
        discussion_lead=raw.get("discussion_lead") or "",
        share_wheel_enabled=bool(raw.get("share_wheel_enabled", False)),
        room_scope=str(raw.get("room_scope") or "家庭"),
        room_links=[{"id": str(x.get("id") or ""), "title": str(x.get("title") or x.get("id") or ""), "url": str(x.get("url") or "")}
                    for x in raw.get("room_links") or []
                    if isinstance(x, dict) and x.get("id") and str(x.get("url") or "").startswith(("http://127.0.0.1:", "http://localhost:"))],
    )
