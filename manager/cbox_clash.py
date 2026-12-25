"""Read local nodes and run a dedicated host-only Mihomo instance for one hop."""
import contextlib
import gzip
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit

from cbox_import import LIMIT, SafeConfig, VERGE_DIR, clash_dirs, yaml

PREFIX = "clash:"
SUFFIX = ".node.easycc.invalid"
TYPES = {"vless", "vmess", "trojan", "ss", "ssr", "hysteria", "hysteria2", "tuic", "socks5", "http", "anytls"}
MISSING = "所选 Clash 节点已变更或不可用，请重新选择并测试"


WSL_CORE = "/usr/local/bin/easycc-mihomo"


# Windows 0.10.5/6 run the unpatched port forwarder from the original application.
# Offer an optional, verified relay component only in the dedicated WSL distribution.
COMPONENT = "https://easycc.betac.cn/releases/components/mihomo/1.19.36/"
ARCHIVE_SHA = "fd5dffb1d8b3a9428fc63b42dc31c7620165cb46a76e0fe313eb1d41ef4d0f69"
ARCHIVE_SIZE = 25160087
_install_lock = threading.Lock()
_downloaded = 0


def _component_dir():
    return Path.home() / ".local/share/easycc/relay/1.19.36"


def _legacy_link():
    # Do not copy secrets or overwrite an existing Clash installation.
    folder = Path.home() / ".local/share" / VERGE_DIR
    source = config_path()
    if not source:
        raise ValueError(MISSING)
    link = folder / "clash-verge.yaml"
    active = _component_dir() / "active.yaml"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not os.path.lexists(link):
        try:
            link.symlink_to(active)
        except FileExistsError:
            pass
    if not link.is_symlink() or os.readlink(link) != str(active):
        raise ValueError("WSL 内已有独立的 Clash 配置，未覆盖。请使用新版 Windows 完整安装包。")
    if active.is_symlink() and os.readlink(active) == str(source):
        return
    tmp = active.with_name("link-" + secrets.token_hex(8))
    try:
        tmp.symlink_to(source)
        tmp.replace(active)
    finally:
        tmp.unlink(missing_ok=True)


def _node_dns():
    """Use only the active Verge upstream resolver settings for node names.

    No DNS listener, fake IP, routing rules, proxy selectors or scripts are imported.
    """
    try:
        path = next(clash_dirs()) / "clash-verge.yaml"
        dns = _load(path).get("dns")
        if not isinstance(dns, dict) or dns.get("enable") is not True:
            return {}
        values = dns.get("proxy-server-nameserver") or dns.get("nameserver")
        if not isinstance(values, list):
            return {}
        servers = []
        for value in values:
            if not isinstance(value, str) or len(value) > 256:
                continue
            if re.fullmatch(r"(?:https://[A-Za-z0-9.-]+(?::[0-9]+)?/dns-query|(?:tls|tcp|udp)://[A-Za-z0-9.-]+(?::[0-9]+)?|[0-9.]+)", value) is None:
                continue
            addr = urlsplit(value if "://" in value else "udp://" + value)
            if not addr.hostname or addr.port == 0:
                continue
            try:
                ip = ipaddress.ip_address(addr.hostname)
            except ValueError:
                if addr.scheme not in ("https", "tls") or "." not in addr.hostname:
                    continue
            else:
                if not ip.is_global or ip.is_multicast:
                    continue
            servers.append(value)
        if servers:
            return {"enable": True, "ipv6": False, "enhanced-mode": "redir-host",
                    "default-nameserver": ["system"], "nameserver": ["system"],
                    "proxy-server-nameserver": servers[:4]}
    except (OSError, ValueError, StopIteration, TypeError, RecursionError, yaml.YAMLError):
        pass
    return {}


def _legacy_bin(root):
    # 0.10.5/6 forwarders clear the child environment. Apply the same WSL QUIC
    # settings at the private component entry point without changing system PATH.
    folder = root / "wsl"
    folder.mkdir(mode=0o700, exist_ok=True)
    launcher = folder / "mihomo"
    # The legacy forwarder builds its own config before invoking this launcher.
    # Limit address racing to the existing single-node listener.
    script = """#!/usr/bin/python3 -I
import json, os, sys
from pathlib import Path
root = Path(__file__).resolve().parent.parent
args = sys.argv[1:]
path = Path(args[args.index("-f")+1])
cfg = json.loads(path.read_bytes())
if cfg.get("rules") != ["MATCH,EASYCC_NODE"] or len(cfg["proxies"]) != 1:
    sys.exit(1)
cfg["tcp-concurrent"] = True
dns = json.loads((root / "wsl" / "dns.json").read_text())
if dns:
    cfg["dns"] = dns
path.write_text(json.dumps(cfg))
os.environ.update(QUIC_GO_DISABLE_GSO="1", QUIC_GO_DISABLE_ECN="1")
os.execv(root / "mihomo", ["mihomo", *args])
"""
    dns_path = folder / "dns.json"
    settings = json.dumps(_node_dns())
    if not dns_path.exists() or dns_path.read_text() != settings:
        with tempfile.NamedTemporaryFile(dir=folder, mode="w", delete=False) as f:
            f.write(settings)
        os.replace(f.name, dns_path)
    if not launcher.exists() or launcher.read_text() != script:
        with tempfile.NamedTemporaryFile(dir=folder, mode="w", delete=False) as f:
            f.write(script)
        os.chmod(f.name, 0o700)
        os.replace(f.name, launcher)
    return folder


def forwarder_env(env):
    if os.environ.get("EASYCC_WSL") != "1":
        return
    root = _component_dir()
    if os.access(root / "mihomo", os.X_OK):
        try:
            env["PATH"] = str(_legacy_bin(root)) + os.pathsep + env.get("PATH", "")
            _legacy_link()
        except (OSError, ValueError, TypeError, RecursionError, yaml.YAMLError):
            # The original forwarder keeps the network offline if the node is missing.
            pass


def component_status():
    return {"busy": _install_lock.locked(), "received": _downloaded, "total": ARCHIVE_SIZE}


def install_component():
    global _downloaded
    if os.environ.get("EASYCC_WSL") != "1" or not nodes():
        return {"ok": False, "message": "请先在 Windows Clash Verge 中启用订阅。"}
    if not _install_lock.acquire(False):
        return {"ok": False, "message": "中转组件正在安装，请稍后刷新节点。"}
    try:
        _downloaded = 0
        root = _component_dir()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as d:
            archive = Path(d) / "core.gz"
            digest = hashlib.sha256()
            conn = http.client.HTTPSConnection("easycc.betac.cn", timeout=30)
            try:
                conn.request("GET", urlsplit(COMPONENT).path + "core.gz")
                response = conn.getresponse()
                if response.status != 200:
                    raise OSError("download failed")
                with archive.open("wb") as stream:
                    while True:
                        chunk = response.read(128 * 1024)
                        if not chunk:
                            break
                        if _downloaded + len(chunk) > ARCHIVE_SIZE:
                            raise ValueError("中转组件大小异常，已取消安装。")
                        stream.write(chunk)
                        digest.update(chunk)
                        _downloaded += len(chunk)
            finally:
                conn.close()
            if _downloaded != ARCHIVE_SIZE or digest.hexdigest() != ARCHIVE_SHA:
                raise ValueError("中转组件校验未通过，请重试。")
            binary = Path(d) / "mihomo"
            with gzip.open(archive, "rb") as src, binary.open("wb") as dest:
                shutil.copyfileobj(src, dest)
            binary.chmod(0o700)
            _legacy_link()
            binary.replace(root / "mihomo")
        return {"ok": True}
    except ValueError as exc:
        return {"ok": False, "message": str(exc)}
    except (OSError, http.client.HTTPException, yaml.YAMLError, TypeError, RecursionError):
        return {"ok": False, "message": "中转组件安装失败，请检查网络和磁盘空间后重试。"}
    finally:
        _install_lock.release()


def core():
    if os.environ.get("EASYCC_WSL") == "1":
        for binary in (WSL_CORE, str(_component_dir() / "mihomo")):
            if os.access(binary, os.X_OK):
                return binary
        return None
    for name in ("verge-mihomo", "verge-mihomo-alpha"):
        p = Path("/Applications/Clash Verge.app/Contents/MacOS") / name
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return shutil.which("mihomo")


def _load(path):
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("configuration too large")
    data = yaml.load(raw.decode("utf-8-sig"), Loader=SafeConfig)
    if not isinstance(data, dict):
        raise ValueError("invalid configuration")
    return data


def _profile_info(directory):
    index = directory / "profiles.yaml"
    if not index.is_file():
        return None
    data = _load(index)
    current = data.get("current")
    if not isinstance(current, str) or not current:
        return None
    for item in data.get("items") or []:
        if not isinstance(item, dict) or item.get("uid") != current:
            continue
        return item


def _active_profile(directory):
    item = _profile_info(directory) or {}
    filename = item.get("file")
    if not isinstance(filename, str) or not re.fullmatch(r"[A-Za-z0-9_-]+\.ya?ml", filename):
        return None
    folder = directory / "profiles"
    path = folder / filename
    if not folder.is_symlink() and not path.is_symlink() and path.is_file():
        return path


def _profile_hints():
    # These are saved group choices, not live results of automatic URL tests.
    # Don't expose the profile URL, quota, or any unmatched group names.
    try:
        directory = next(clash_dirs())
        info = _profile_info(directory) or {}
        choices = {item["now"] for item in info.get("selected") or []
                   if isinstance(item, dict) and isinstance(item.get("now"), str)}
        extra = info.get("extra")
        expires = extra.get("expire") if isinstance(extra, dict) else None
        if type(expires) is not int or not 0 < expires < 4102444800:
            expires = None
        return choices, expires
    except (StopIteration, OSError, TypeError, ValueError, RecursionError, yaml.YAMLError):
        return set(), None


def config_path():
    for directory in clash_dirs():
        for name in ("clash-verge.yaml", "config.yaml", "config.yml"):
            path = directory / name
            if path.is_file():
                if os.environ.get("EASYCC_WSL") == "1" and name == "clash-verge.yaml" and not _load(path).get("proxies"):
                    return _active_profile(directory) or path
                return path
        if os.environ.get("EASYCC_WSL") == "1":
            return _active_profile(directory)


def _read_nodes():
    windows = os.environ.get("EASYCC_WSL") == "1"
    try:
        path = config_path()
        if not path:
            return {}, ("未找到 Windows Clash Verge 配置，请在当前用户下启用订阅并刷新。" if windows else "未找到本机 Clash 配置")
        data = _load(path)
        result = {}
        for p in data.get("proxies") or []:
            if not isinstance(p, dict) or not isinstance(p.get("type"), str) or p["type"] not in TYPES or not p.get("server") or not p.get("port"):
                continue
            if not isinstance(p.get("name"), str) or not p["name"].strip():
                continue
            if any(p.get(k) for k in ("dialer-proxy", "interface-name", "routing-mark", "plugin",
                                      "certificate", "private-key", "ip-version-force")):
                continue
            try:
                key = hashlib.sha256(json.dumps(p, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]
            except (TypeError, ValueError):
                continue
            result[PREFIX + key] = p
        return result, "" if result else "已读取配置，未找到可独立运行的节点，请检查当前订阅。"
    except OSError:
        return {}, "无法读取 Clash 配置，请检查文件权限。"
    except (ValueError, TypeError, RecursionError, yaml.YAMLError):
        return {}, "Clash 配置格式不支持或超过 2 MiB，请检查当前配置。"


def nodes():
    return _read_nodes()[0]


def options():
    entries, message = _read_nodes()
    items = [{"id": k, "name": v["name"], "type": v["type"]} for k, v in entries.items()]
    result = {"nodes": items, "message": message}
    if items and os.environ.get("EASYCC_WSL") == "1":
        selected, expires = _profile_hints()
        result["selected"] = [item["id"] for item in items if item["name"] in selected]
        if expires and expires <= time.time():
            result["expiredAt"] = expires
    if items and not core():
        if os.environ.get("EASYCC_WSL") == "1":
            return dict(result, needsCore=True, message="已读取 %d 个节点。首次使用请安装独立中转组件。" % len(items))
        return {"nodes": [], "message": "未找到本机 Mihomo 内核"}
    return result


def reference(key):
    if not re.fullmatch("clash:[0-9a-f]{32}", key):
        raise ValueError(MISSING)
    return {"id": key, "type": "socks5", "host": key[len(PREFIX):] + SUFFIX, "port": 1}


def config(node, port, user, password):
    # Do not inherit groups, rules, listeners, API or TUN.
    result = {"mode": "rule", "allow-lan": False, "bind-address": "127.0.0.1", "ipv6": False,
            "tcp-concurrent": os.environ.get("EASYCC_WSL") == "1",
            "socks-port": port, "authentication": [user + ":" + password],
            "skip-auth-prefixes": [], "log-level": "silent", "tun": {"enable": False},
            "proxies": [dict(node, name="EASYCC_NODE")], "rules": ["MATCH,EASYCC_NODE"]}
    if os.environ.get("EASYCC_WSL") == "1":
        dns = _node_dns()
        if dns:
            result["dns"] = dns
    return result


def ready(port, user, password):
    # Require successful authentication, not just an open port.
    with socket.create_connection(("127.0.0.1", port), timeout=.4) as conn:
        with conn.makefile("rb") as reader:
            conn.sendall(bytes([5, 1, 2]))
            if reader.read(2) != bytes([5, 2]):
                return False
            conn.sendall(bytes([1, len(user)]) + user.encode() + bytes([len(password)]) + password.encode())
            return reader.read(2) == bytes([1, 0])


def _diagnosis(line, protocol):
    # Keep only a fixed classification. Never store the raw diagnostic, host or account.
    message = line.lower()
    if "dial easycc_node" not in message or "error:" not in message:
        return ""
    detail = message.split("error:", 1)[1]
    for patterns, reason in (
        (("dns resolve", "no such host", "lookup ", "couldn't find ip"), "中转节点域名解析失败，请检查 WSL 网络和节点地址"),
        (("authentication failed", "unauthorized", "invalid password"), "中转节点认证失败，请刷新订阅后重新选择节点"),
        (("x509:", "certificate", "tls handshake"), "中转节点 TLS 验证失败，请检查节点域名、证书和系统时间"),
        (("network is unreachable", "no route to host"), "中转节点网络不可达，请检查 WSL 网络"),
        (("connection refused",), "中转连接被拒绝，请检查节点和端口"),
        (("deadline exceeded", "timeout", "timed out", "no recent network activity"),
         "独立中转连接超时"),
    ):
        if any(text in detail for text in patterns):
            return protocol.upper() + " · " + reason
    return ""


def _read_warnings(proc, protocol):
    with proc.stdout as output:
        for line in output:
            reason = _diagnosis(line.decode("utf-8", errors="replace"), protocol)
            if reason:
                proc.relay_error = reason


@contextlib.contextmanager
def activate(host, diagnose=False):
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
        cfg = config(node, port, user, password)
        if diagnose:
            cfg["log-level"] = "warning"
        path.write_text(json.dumps(cfg), encoding="utf-8")
        path.chmod(0o600)
        env = {"HOME": d, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
        if os.environ.get("EASYCC_WSL") == "1":
            env.update(QUIC_GO_DISABLE_GSO="1", QUIC_GO_DISABLE_ECN="1")
        proc = subprocess.Popen([binary, "-d", d, "-f", str(path)], cwd=d, env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if diagnose else subprocess.DEVNULL,
                                stderr=subprocess.STDOUT if diagnose else subprocess.DEVNULL)
        proc.relay_error = ""
        if diagnose:
            threading.Thread(target=_read_warnings, args=(proc, node["type"]), daemon=True).start()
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
