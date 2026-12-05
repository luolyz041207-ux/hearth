"""代理端口自愈。

教训（2026-11-30 7893、2026-12-02 7892 两次事故）：代理客户端端口漂移一次，
绑死端口的成员就倒一片，而且报错全是误导性的「模型被拒绝」「超时」。
这里做的事很简单：发轮前先探配置端口活不活；死了就在候选端口里找活的，
把 *_PROXY 环境变量改写过去。谁都不活着就原样放行——报错信息里带上探测结果，
下次诊断不用再猜。
"""

import os
import re
import socket
import threading
import time


def _fallback_endpoints():
    # 本机候选全灭时的最后退路：备用代理主机，env HEARTH_PROXY_FALLBACK="host:port,..."，默认空=禁用
    out = []
    for part in os.environ.get("HEARTH_PROXY_FALLBACK", "").split(","):
        host, _, port = part.strip().partition(":")
        if host and port.isdigit():
            out.append((host, int(port)))
    return out

DEFAULT_CANDIDATES = (7890, 7892, 7897, 7893, 7891, 10808, 10809, 1080)
PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "GROK_PROXY")
_PORT_RE = re.compile(r"^(?P<scheme>[a-zA-Z0-9]+)://(?P<host>[^:/]+):(?P<port>\d+)")

_cache = {}
_cache_lock = threading.Lock()
CACHE_TTL = 60.0


def _port_alive(host, port, timeout=0.6):
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _parse(value):
    match = _PORT_RE.match((value or "").strip())
    if not match:
        return None, None
    return match.group("host"), int(match.group("port"))


def _probe(host, port, now):
    key = (host, port)
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_TTL:
            return hit[1]
        alive = _port_alive(host, port)
        _cache[key] = (now, alive)
        return alive


def ensure_live_proxy(env_map, candidates=None, now=None):
    """检查并修复 network_env 里的代理端口。

    返回 (env_map, note)：env_map 可能被改写（原字典不被修改），
    note 是给人看的诊断一句话；一切正常时是空串。
    """
    if not env_map:
        return env_map, ""
    sample = ""
    for key in PROXY_KEYS:
        value = env_map.get(key)
        if isinstance(value, str) and value.strip():
            sample = value.strip()
            break
    if not sample:
        return env_map, ""
    host, port = _parse(sample)
    if not port or host not in ("127.0.0.1", "localhost", "::1"):
        # 非本机代理不在自愈范围（够不着也不敢乱改）
        return env_map, ""
    candidates = tuple(candidates or DEFAULT_CANDIDATES)
    now = now if now is not None else time.time()
    if _probe(host, port, now):
        return env_map, ""
    for candidate in candidates:
        if candidate == port:
            continue
        if not _probe(host, candidate, now):
            continue
        fixed = {}
        for key, value in env_map.items():
            if key in PROXY_KEYS and isinstance(value, str):
                fixed[key] = re.sub(r":\d+", f":{candidate}", value, count=1) if f":{port}" in value else value
            else:
                fixed[key] = value
        return fixed, f"代理端口 {port} 无监听，已自动改用存活端口 {candidate}"
    for fb_host, fb_port in _fallback_endpoints():
        if not _probe(fb_host, fb_port, now):
            continue
        fixed = {}
        for key, value in env_map.items():
            if key in PROXY_KEYS and isinstance(value, str) and f"{host}:{port}" in value:
                fixed[key] = value.replace(f"{host}:{port}", f"{fb_host}:{fb_port}")
            else:
                fixed[key] = value
        return fixed, f"本机代理端口全部无监听，已自动切换网关 {fb_host}:{fb_port}"
    return env_map, f"代理端口 {port} 无监听，候选端口 {list(candidates)} 与网关全部不存活"
