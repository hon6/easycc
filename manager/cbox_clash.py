"""Read local nodes and run a dedicated host-only Mihomo instance for one hop."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

from cbox_import import LIMIT, SafeConfig, yaml

PREFIX = "clash:"
SUFFIX = ".node.easycc.invalid"
TYPES = {"vless", "vmess", "trojan", "ss", "ssr", "hysteria", "hysteria2", "tuic", "socks5", "http", "anytls"}
MISSING = "所选 Clash 节点已变更或不可用，请重新选择并测试"


def core():
    for name in ("verge-mihomo", "verge-mihomo-alpha"):
        p = Path("/Applications/Clash Verge.app/Contents/MacOS") / name
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return shutil.which("mihomo")


def config_path():
    home = Path.home()
    for path in ("Library/Application Support/io.github.clash-verge-rev.clash-verge-rev/clash-verge.yaml",
                 ".local/share/io.github.clash-verge-rev.clash-verge-rev/clash-verge.yaml",
                 ".config/mihomo/config.yaml", ".config/clash/config.yaml"):
        if (home / path).is_file():
            return home / path


def nodes():
    try:
        path = config_path()
        if not path or path.stat().st_size > LIMIT:
            return {}
        data = yaml.load(path.read_text(encoding="utf-8-sig"), Loader=SafeConfig)
        result = {}
        for p in data.get("proxies", []):
            if not isinstance(p, dict) or p.get("type") not in TYPES or not p.get("server") or not p.get("port"):
                continue
            if not isinstance(p.get("name"), str) or not p["name"].strip():
                continue
            if any(p.get(k) for k in ("dialer-proxy", "interface-name", "routing-mark", "plugin",
                                      "certificate", "private-key", "ip-version-force")):
                continue
            key = hashlib.sha256(json.dumps(p, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]
            result[PREFIX + key] = p
        return result
    except Exception:
        return {}


def options():
    if not core():
        return {"nodes": [], "message": "未找到本机 Mihomo 内核"}
    items = [{"id": k, "name": v["name"], "type": v["type"]} for k, v in nodes().items()]
    return {"nodes": items, "message": "" if items else "未找到可独立运行的本地节点"}


def reference(key):
    if not re.fullmatch("clash:[0-9a-f]{32}", key):
        raise ValueError(MISSING)
    return {"id": key, "type": "socks5", "host": key[len(PREFIX):] + SUFFIX, "port": 1}


def config(node, port, user, password):
    # Deliberately exclude the user's groups, rules, listeners, DNS, API and TUN.
    return {"mode": "rule", "allow-lan": False, "bind-address": "127.0.0.1", "ipv6": False,
            "socks-port": port, "authentication": [user + ":" + password],
            "skip-auth-prefixes": [], "log-level": "silent", "tun": {"enable": False},
            "proxies": [dict(node, name="EASYCC_NODE")], "rules": ["MATCH,EASYCC_NODE"]}


def ready(port, user, password):
    # Require successful authentication, not just an open port.
    with socket.create_connection(("127.0.0.1", port), timeout=.4) as conn:
        with conn.makefile("rb") as reader:
            conn.sendall(bytes([5, 1, 2]))
            if reader.read(2) != bytes([5, 2]):
                return False
            conn.sendall(bytes([1, len(user)]) + user.encode() + bytes([len(password)]) + password.encode())
            return reader.read(2) == bytes([1, 0])


@contextlib.contextmanager
def activate(host):
    if not host or not host.endswith(SUFFIX):
        yield None, None
        return
    node = nodes().get(PREFIX + host[:-len(SUFFIX)])
    binary = core()
    if not node or not binary:
        raise ValueError(MISSING)
    user, password = secrets.token_hex(8), secrets.token_hex(24)
    with socket.socket() as temp:
        temp.bind(("127.0.0.1", 0))
        port = temp.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="easycc-node-") as d:
        path = Path(d) / "config.yaml"
        path.write_text(json.dumps(config(node, port, user, password)), encoding="utf-8")
        path.chmod(0o600)
        proc = subprocess.Popen([binary, "-d", d, "-f", str(path)], cwd=d,
                                env={"HOME": d, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(70):
                if proc.poll() is not None:
                    break
                try:
                    started = ready(port, user, password)
                except OSError:
                    started = False
                if started:
                    path.unlink()
                    yield {"host": "127.0.0.1", "port": port, "type": "socks5", "user": user, "pass": password}, proc
                    return
                time.sleep(.075)
            raise ValueError("独立节点启动失败，请检查本机 Mihomo 和节点配置")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


@contextlib.contextmanager
def gateway(configured):
    host = urlsplit(configured.get("Relay", "")).hostname
    with activate(host) as (relay, proc):
        if relay:
            url = "socks5://{user}:{pass}@127.0.0.1:{port}".format(**relay)
            configured = dict(configured, Relay=url)
        yield configured, proc
