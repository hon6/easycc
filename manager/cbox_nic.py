"""Host settings stay private. Only an explicit allowlist enters the guest."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import sys
import time
from urllib.parse import urlsplit


def settings(path):
    conf = {}
    for line in Path(path).read_text().splitlines():
        if re.match(r"^[A-Z_0-9]+=", line):
            k, v = line.split("=", 1)
            values = shlex.split(v, comments=True)
            conf[k] = values[0] if values else ""
    return conf


def route(path):
    c = settings(path)
    if c.get("PROXY_URL") == "offline":
        return None
    data = {"IP": "192.168.127.2", "Proxy": c.get("PROXY_URL", ""), "Relay": c.get("RELAY_URL", ""),
            "UDP": c.get("SOCKS_UDP") == "1"}
    for raw in [data["Proxy"]] + ([data["Relay"]] if data["Relay"] else []):
        u = urlsplit(raw)
        if u.scheme not in ("socks5", "socks5h", "http") or not u.hostname or not u.port or u.path or u.query or u.fragment:
            raise ValueError("网卡需要有效的 SOCKS5 或 HTTP 代理")
    if data["UDP"] and (data["Relay"] or urlsplit(data["Proxy"]).scheme == "http"):
        raise ValueError("UDP 仅支持单跳 SOCKS5")
    return data


def prepare(d, project, vm):
    d, project = Path(d).resolve(), Path(project).resolve()
    base = d.parent
    if base == project or project in base.parents or (base in project.parents and base / "_files" not in project.parents):
        raise ValueError("项目目录不能包含 easyCC 私有数据")
    source = d / "conf/config.env"
    network = route(source)
    cfg = settings(source)
    guest = d / "guest"
    guest.mkdir(mode=0o700, exist_ok=True)
    # Only persist a random identity for exit-baseline changes in the VM.
    current = d / "network.json"
    digest = hashlib.sha256(json.dumps(network).encode()).hexdigest()
    old = json.loads(current.read_text()) if current.exists() else {}
    if old.get("digest") != digest:
        old = {"id": secrets.token_hex(16), "digest": digest}
        current.write_text(json.dumps(old))
    cfg["NETWORK_ID"] = old["id"]
    cfg["NIC_OFFLINE"] = "1" if network is None else "0"
    if network is None:
        cfg["TZ_OVERRIDE"] = cfg.get("TZ_OVERRIDE") or str(Path("/etc/localtime").resolve()).partition("/zoneinfo/")[2] or "UTC"
        cfg["ACCEPT_LANGUAGE"] = cfg.get("ACCEPT_LANGUAGE") or "zh-CN, zh, en"
    keys = ("NIC_OFFLINE", "VIRTUAL_GPS", "HOME_DESKTOP", "INSTANCE", "NETWORK_ID", "PROJECT", "EXPECT_IP", "EXIT_RULE", "TZ_OVERRIDE", "ACCEPT_LANGUAGE",
            "SCREEN", "VNC_PASSWORD", "ADMIN_TOKEN", "AUTOSTART_BROWSER", "FP_SEED", "BROWSER", "CHECK_INTERVAL",
            "FORWARD_PORTS", "FORWARD_LOCALHOST", "KITELINE_UPDATE_URL", "PIP_INDEX_URL")
    previous = guest / "config.env"
    if previous.exists():
        recent = settings(previous)
        if previous.stat().st_mtime > source.stat().st_mtime and "PROJECT" in recent:
            cfg["PROJECT"] = recent["PROJECT"]
        if "KITELINE_AUTO_UPDATE" in recent:
            keys += ("KITELINE_AUTO_UPDATE",)
            cfg["KITELINE_AUTO_UPDATE"] = recent["KITELINE_AUTO_UPDATE"]
    tmp = guest / (".config-" + secrets.token_hex(8))
    with tmp.open("x") as out:
        for k in keys:
            if k in cfg:
                print(k + "=" + shlex.quote(cfg[k]), file=out)
    tmp.replace(guest / "config.env")
    for name in ("authorized_keys", "ssh_host_ed25519_key", "ssh_host_rsa_key"):
        f = d / "conf" / name
        if f.is_file() and (name == "authorized_keys" or not (guest / name).exists()):
            shutil.copyfile(f, guest / name, follow_symlinks=False)
    if not vm:
        (d / "sock").mkdir(mode=0o700, exist_ok=True)
        return
    shares = base / "vm/shares"
    shares.mkdir(mode=0o700, exist_ok=True)
    ident = hashlib.sha256(d.name.encode()).hexdigest()[:16]
    spec = {"id": ident, "home": str(d / "home"), "projects": str(project), "conf": str(guest)}
    temp = shares / (ident + ".tmp")
    if len(os.fsencode(shares.parent / (ident + "-tunnel"))) > 103:
        raise ValueError("网卡套接字路径过长，请缩短 easyCC 数据目录路径")
    temp.write_text(json.dumps(spec))
    temp.replace(shares / (d.name + ".json"))
    for _ in range(80):
        if (shares.parent / (ident + "-nic")).is_socket():
            time.sleep(0.5)
            print(ident)
            return
        time.sleep(.1)
    raise ValueError("虚拟机未挂载网卡，请停止旧虚拟机并重试")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        prepare(sys.argv[1], sys.argv[2], sys.argv[3] == "1")
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
