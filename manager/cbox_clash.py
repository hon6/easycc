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
import sys
import socket
import subprocess
import tempfile
import threading
import time
import zipfile
from urllib.parse import urlsplit

from cbox_import import LIMIT, SafeConfig, VERGE_DIR, clash_dirs, yaml

PREFIX = "clash:"
SUFFIX = ".node.easycc.invalid"
TYPES = {"vless", "vmess", "trojan", "ss", "ssr", "hysteria", "hysteria2", "tuic", "socks5", "http", "anytls", "mieru"}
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


# Fixed resolver, only for first-hop server names and only after explicit opt-in.
_DOH = {"enable": True, "ipv6": False, "enhanced-mode": "redir-host",
        "default-nameserver": ["system"], "nameserver": ["system"],
        "proxy-server-nameserver": ["https://223.5.5.5/dns-query"]}


def dns_marker(node):
    # Both legacy forwarders replace the display name before launching Mihomo.
    raw = json.dumps(dict(node, name="EASYCC_NODE"), sort_keys=True).encode()
    return _component_dir() / "node-dns" / hashlib.sha256(raw).hexdigest()


def can_set_dns(node):
    if os.environ.get("EASYCC_WSL") != "1" or not isinstance(node.get("server"), str):
        return False
    try:
        ipaddress.ip_address(node["server"])
        return False
    except ValueError:
        return "." in node["server"] and not node["server"].lower().rstrip(".").endswith((".local", ".localhost"))


def _resolvers(values, *, bootstrap=False, policy=False):
    """Allow public DNS endpoints, excluding userinfo, queries and proxy selectors."""
    servers = []
    if isinstance(values, str):
        values = [values]
    for value in values if isinstance(values, list) else ():
        if not isinstance(value, str) or len(value) > 256:
            continue
        # A subscription may explicitly disable verification for its own DoH
        # transport. Never propagate this option to the proxy or HTTPS tests.
        value = value.removesuffix("#DIRECT")
        endpoint = value.removesuffix("#skip-cert-verify=true")
        if endpoint != value and not (policy and endpoint.startswith("https://")):
            continue
        if value in ("system", "system://"):
            servers.append("system")
        else:
            if not re.fullmatch(r"(?:https://[A-Za-z0-9.-]+(?::[0-9]+)?/dns-query(?:/[A-Za-z0-9_.~-]+)?|"
                                r"(?:tls|quic|tcp|udp)://[A-Za-z0-9.-]+(?::[0-9]+)?|[0-9.]+(?::[0-9]+)?)", endpoint):
                continue
            addr = urlsplit(value if "://" in value else "udp://" + value)
            try:
                if not addr.hostname or addr.port == 0:
                    continue
            except ValueError:
                continue
            try:
                ip = ipaddress.ip_address(addr.hostname)
            except ValueError:
                if (bootstrap or addr.scheme not in ("https", "tls", "quic")
                        or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*", addr.hostname)
                        or addr.hostname.endswith((".local", ".localhost"))):
                    continue
            else:
                if not ip.is_global or ip.is_multicast:
                    continue
            servers.append(value)
        if len(servers) == 4:
            break
    return servers


def _dns_sources(directory=None):
    # Verge may remove subscription DNS when generating its runtime config.
    # Never inspect profiles other than the one identified by profiles.yaml.
    directory = directory or next(clash_dirs(), None)
    if directory is None:
        return
    errors = (OSError, ValueError, TypeError, RecursionError, yaml.YAMLError)
    try:
        active = _active_profile(directory)
    except errors:
        active = None
    runtime = directory / "clash-verge.yaml"
    if not runtime.is_file():
        runtime = next((directory / f for f in ("config.yaml", "config.yml") if (directory / f).is_file()), None)
    for path in (runtime, active):
        if path is None:
            continue
        try:
            dns = _load(path).get("dns")
        except errors:
            continue
        if isinstance(dns, dict):
            yield dns


def _policy_matches(pattern, hostname):
    # Mihomo '*' matches exactly one label, '+.' includes the root, '.' excludes it.
    labels = hostname.lower().rstrip(".").split(".")
    suffix = pattern.startswith(("+.", "."))
    parts = pattern.split(".")[1:] if suffix else pattern.split(".")
    if len(labels) < len(parts) or (not suffix and len(labels) != len(parts)):
        return False
    if pattern.startswith(".") and len(labels) == len(parts):
        return False
    return all(p == "*" or h == p for h, p in zip(reversed(labels), reversed(parts)))


def _node_dns(server=None, *, directory=None):
    """Let Mihomo apply domain precedence, exclusively to first-hop DNS queries."""
    sources = list(_dns_sources(directory))

    def first(field, **kwargs):
        for dns in sources:
            if field == "nameserver" and dns.get("enable") is False:
                continue
            values = _resolvers(dns.get(field), **kwargs)
            if values:
                return values
        return []

    servers = first("proxy-server-nameserver") or first("nameserver")
    policy = {}
    for field in ("proxy-server-nameserver-policy", "nameserver-policy"):
        for dns in sources:
            rules = dns.get(field)
            if not isinstance(rules, dict):
                continue
            for patterns, raw in rules.items():
                if not isinstance(patterns, str) or ":" in patterns:
                    continue
                values = _resolvers(raw, policy=True)
                if not values:
                    continue
                for item in patterns.split(","):
                    pattern = item.strip().lower()
                    if len(pattern) > 253 or not re.fullmatch(
                            r"(?:\+?\.)?(?:[a-z0-9_-]+|\*)(?:\.(?:[a-z0-9_-]+|\*))*", pattern):
                        continue
                    if server is None or _policy_matches(pattern, str(server)):
                        policy.setdefault(pattern, values)
    if not servers and not policy:
        return {}
    result = {"enable": True, "ipv6": False, "enhanced-mode": "redir-host",
              "default-nameserver": first("default-nameserver", bootstrap=True) or ["system"],
              "nameserver": ["system"], "proxy-server-nameserver": servers or ["system"]}
    if policy:
        result["proxy-server-nameserver-policy"] = policy
    return result


# Windows executable integrity is checked both at provisioning and at every launch.
NATIVE_FILES = {
    "bridge.exe": "f211d798bdf8d5dc320a945b0d15ab0a6fd31e496c71a54558d42117969aef94",
    "mihomo.exe": "b52a72e207ada0074425e75e7bdf8c0cfdf30d5db507a6d9bc52acd7efa1a74b",
}

# The installed 0.10.5/6 gateway starts its own process with a minimal environment.
# Run the very same private launcher from the manager and the older gateway.
_NATIVE_SCRIPT = r"""import asyncio, hashlib, signal, struct

async def native(cfg, settings):
    directory = Path(settings["folder"])
    for filename, digest in PINNED.items():
        with (directory / filename).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                raise ValueError("invalid native component")
    env = dict(os.environ)
    interop = settings.get("interop")
    if interop and Path(interop).is_socket():
        env["WSL_INTEROP"] = interop
    proc = await asyncio.create_subprocess_exec(str(directory / "bridge.exe"),
        cwd=directory, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    reader, writer = proc.stdout, proc.stdin
    clients = {}
    seq = 0

    def send(index, chunk):
        writer.write(struct.pack("!II", index, 0xffffffff if chunk is None else len(chunk)) + (chunk or b""))

    async def client(r, w):
        nonlocal seq
        if len(clients) >= 500 or writer.is_closing():
            w.close()
            return
        seq += 1
        index = seq
        clients[index] = w
        try:
            send(index, None)
            while True:
                packet = await r.read(32768)
                if not packet:
                    break
                send(index, packet)
                await writer.drain()
        except (OSError, RuntimeError):
            pass
        finally:
            clients.pop(index, None)
            w.close()
            if not writer.is_closing():
                send(index, b"")

    async def replies():
        while True:
            index, length = struct.unpack("!II", await reader.readexactly(8))
            if not index or length > 32768:
                raise ValueError("invalid response")
            chunk = await reader.readexactly(length)
            w = clients.get(index)
            if w is None or w.is_closing():
                continue
            if not length or w.transport.get_write_buffer_size() > 2097152:
                w.close()
                continue
            try:
                w.write(chunk)
            except OSError:
                w.close()

    main = asyncio.current_task()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, main.cancel)
    try:
        payload = json.dumps(cfg).encode()
        writer.write(struct.pack("!I",len(payload))+payload)
        await writer.drain()
        if await asyncio.wait_for(reader.readexactly(13), 8) != struct.pack("!II",0,5) + b"ready":
            raise ValueError("native relay unavailable")
        async with await asyncio.start_server(client, "127.0.0.1", cfg["socks-port"]):
            await replies()
    finally:
        for w in list(clients.values()):
            w.close()
        writer.close()
        try:
            await asyncio.wait_for(proc.wait(), 1.2)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()

try:
    asyncio.run(native(cfg, json.loads((root / "windows" / "native.json").read_text())))
except asyncio.CancelledError:
    pass
except Exception:
    print("easycc-native-launch-failed", file=sys.stderr)
    sys.exit(1)
sys.exit(0)
"""


def native_enabled():
    return os.environ.get("EASYCC_WSL") == "1" and (_component_dir() / "windows-enabled").is_file()


def _native_folder():
    base = Path(os.environ.get("EASYCC_HOME", ""))
    if not base.is_absolute() or base.name != ".easycc":
        raise ValueError("无法定位 Windows 应用目录")
    return base / "_components" / ("native-" + NATIVE_FILES["bridge.exe"][:16])


def _atomic_text(path, value, executable=False):
    if path.exists() and path.read_text() == value:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        f.write(value)
    if executable:
        os.chmod(f.name, 0o700)
    os.replace(f.name, path)


def _legacy_bin(root, *, native=None):
    # 0.10.5/6 forwarders clear the child environment. Apply the same WSL QUIC
    # settings at the private component entry point without changing system PATH.
    native = native_enabled() if native is None else native
    folder = root / ("windows" if native else "wsl")
    folder.mkdir(mode=0o700, exist_ok=True)
    launcher = folder / "mihomo"
    # The legacy forwarder builds its own config before invoking this launcher.
    # Read the current policy at launch. Never persist private DoH path tokens
    # in the component directory, and use the exact same filter as tests.
    module = Path(__file__).absolute().parent
    vendor = Path(yaml.__file__).absolute().parents[2]
    directory = next(clash_dirs(), None)
    script = """#!/usr/bin/python3 -I
import hashlib, json, os, sys
from pathlib import Path
root = Path(__file__).resolve().parent.parent
args = sys.argv[1:]
path = Path(args[args.index("-f")+1])
cfg = json.loads(path.read_bytes())
if cfg.get("rules") != ["MATCH,EASYCC_NODE"] or len(cfg["proxies"]) != 1:
    sys.exit(1)
cfg["tcp-concurrent"] = True
if "dns" not in cfg:
    key = hashlib.sha256(json.dumps(cfg["proxies"][0], sort_keys=True).encode()).hexdigest()
    if (root / "node-dns" / key).is_file():
        dns = """ + repr(_DOH) + """
    else:
        module, vendor, directory = """ + repr((str(module), str(vendor), str(directory or ""))) + """
        if module.endswith(".zip"):
            with open(module, "rb") as bundle:
                if hashlib.file_digest(bundle, "sha256").hexdigest() != Path(module).stem:
                    sys.exit(1)
        sys.path[:0] = [module, vendor]
        from cbox_clash import _node_dns
        dns = _node_dns(cfg["proxies"][0].get("server"), directory=Path(directory)) if directory else {}
    if dns:
        cfg["dns"] = dns
"""
    if native:
        settings = {"folder": str(_native_folder()), "interop": os.environ.get("WSL_INTEROP", "")}
        _atomic_text(folder / "native.json", json.dumps(settings))
        script += "PINNED = " + repr(NATIVE_FILES) + "\n" + _NATIVE_SCRIPT
    else:
        script += """path.write_text(json.dumps(cfg))
os.environ.update(QUIC_GO_DISABLE_GSO="1", QUIC_GO_DISABLE_ECN="1")
os.execv(root / "mihomo", ["mihomo", *args])
"""
    _atomic_text(launcher, script, executable=True)
    return folder


def forwarder_env(env):
    if os.environ.get("EASYCC_WSL") != "1":
        return
    root = _component_dir()
    if native_enabled() or os.access(root / "mihomo", os.X_OK):
        try:
            env["PATH"] = str(_legacy_bin(root)) + os.pathsep + env.get("PATH", "")
            _legacy_link()
        except (OSError, ValueError, TypeError, RecursionError, yaml.YAMLError):
            # The original forwarder keeps the network offline if the node is missing.
            pass


NATIVE_ARCHIVE = "native-win64-f211d798.zip"
NATIVE_SIZE = 26410790
NATIVE_DIGEST = "11ae21994a33a291eb742a084057482342ce9ca008495a64a60f9eaf38021d73"
_native_busy = False


def _native_ready():
    try:
        folder = _native_folder()
        return all((folder / name).is_file() for name in NATIVE_FILES)
    except (OSError, ValueError):
        return False


def _native_download(root):
    global _downloaded
    archive = root / (NATIVE_ARCHIVE + ".part")
    if archive.is_symlink():
        raise ValueError("中转组件缓存路径异常")
    offset = archive.stat().st_size if archive.exists() else 0
    if offset > NATIVE_SIZE:
        offset = 0
    _downloaded = offset
    if offset < NATIVE_SIZE:
        conn = http.client.HTTPSConnection("easycc.betac.cn", timeout=35)
        try:
            headers = {"Range": "bytes=%d-" % offset} if offset else {}
            conn.request("GET", urlsplit(COMPONENT).path + NATIVE_ARCHIVE, headers=headers)
            response = conn.getresponse()
            if response.status == 200:
                offset = _downloaded = 0
            elif response.status != 206 or response.getheader("Content-Range") != "bytes %d-%d/%d" % (offset, NATIVE_SIZE-1, NATIVE_SIZE):
                raise OSError("download failed")
            with archive.open("ab" if offset else "wb") as f:
                while _downloaded < NATIVE_SIZE:
                    chunk = response.read(min(131072, NATIVE_SIZE - _downloaded))
                    if not chunk:
                        raise OSError("short download")
                    f.write(chunk)
                    _downloaded += len(chunk)
        finally:
            conn.close()
    with archive.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if digest != NATIVE_DIGEST:
        archive.unlink()
        raise ValueError("原生组件校验失败，已清除损坏的缓存。")
    folder = _native_folder()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or folder.parent.is_symlink():
        raise ValueError("原生组件安装目录异常")
    with zipfile.ZipFile(archive) as z, tempfile.TemporaryDirectory(dir=folder) as d:
        for filename, expected in NATIVE_FILES.items():
            data = z.read(filename)
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError("原生组件文件校验失败")
            tmp = Path(d) / filename
            tmp.write_bytes(data)
            tmp.chmod(0o700)
            tmp.replace(folder / filename)
    archive.unlink()


def _probe_windows(root):
    # Only a local SOCKS login. No subscription credentials or remote traffic.
    launcher = _legacy_bin(root, native=True) / "mihomo"
    with socket.socket() as temp:
        temp.bind(("127.0.0.1", 0))
        port = temp.getsockname()[1]
    user, password = secrets.token_hex(8), secrets.token_hex(24)
    cfg = config({"type": "socks5", "server": "127.0.0.1", "port": 1}, port, user, password)
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "config.yaml"
        path.write_text(json.dumps(cfg))
        p = subprocess.Popen([launcher, "-f", path], stdin=subprocess.DEVNULL, cwd=d,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(120):
                if p.poll() is not None:
                    break
                try:
                    if ready(port, user, password):
                        return True
                except OSError:
                    pass
                time.sleep(.1)
            return False
        finally:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(2)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()


def switch_native(enable):
    global _downloaded, _native_busy
    if os.environ.get("EASYCC_WSL") != "1" or type(enable) is not bool:
        return {"ok": False, "message": "仅 Windows 支持此选项"}
    if not _install_lock.acquire(False):
        return {"ok": False, "message": "组件正在安装"}
    try:
        _downloaded, _native_busy = 0, True
        root = _component_dir()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        marker = root / "windows-enabled"
        if not enable:
            marker.unlink(missing_ok=True)
            return {"ok": True}
        _legacy_link()
        if not _native_ready():
            _native_download(root)
        if not _probe_windows(root):
            return {"ok": False, "message": "Windows 原生内核未通过本机启动验证，请检查 WSL 互操作和应用权限。"}
        _atomic_text(marker, "enabled")
        return {"ok": True}
    except (OSError, ValueError, http.client.HTTPException, zipfile.BadZipFile, yaml.YAMLError, KeyError):
        return {"ok": False, "message": "原生组件安装失败，请检查网络与目录权限，重试可续传。"}
    finally:
        _native_busy = False
        _install_lock.release()


def component_status():
    return {"busy": _install_lock.locked(), "received": _downloaded, "total": NATIVE_SIZE if _native_busy else ARCHIVE_SIZE}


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
        if native_enabled():
            return str(_legacy_bin(_component_dir()) / "mihomo")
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
        candidates = list(data.get("proxies") or [])
        # Read self-contained inline providers only. Never follow a path or
        # fetch a URL, or bypass provider-specific filters / overrides.
        providers = data.get("proxy-providers")
        if isinstance(providers, dict):
            for provider in providers.values():
                if (isinstance(provider, dict) and provider.get("type") == "inline"
                        and not set(provider).difference({"type", "payload", "health-check"})
                        and isinstance(provider.get("payload"), list)):
                    candidates.extend(provider["payload"])
        for p in candidates:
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
        result.update(windows=True, native=native_enabled(), nativeReady=_native_ready())
        for item in items:
            node = entries[item["id"]]
            if can_set_dns(node):
                item["nodeDoh"] = dns_marker(node).is_file()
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


def config(node, port, user, password, *, node_doh=None):
    # Do not inherit groups, rules, listeners, API or TUN.
    result = {"mode": "rule", "allow-lan": False, "bind-address": "127.0.0.1", "ipv6": False,
            "tcp-concurrent": os.environ.get("EASYCC_WSL") == "1",
            "socks-port": port, "authentication": [user + ":" + password],
            "skip-auth-prefixes": [], "log-level": "silent", "tun": {"enable": False},
            "proxies": [dict(node, name="EASYCC_NODE")], "rules": ["MATCH,EASYCC_NODE"]}
    if os.environ.get("EASYCC_WSL") == "1":
        if node_doh is None and can_set_dns(node):
            node_doh = dns_marker(node).is_file()
        if node_doh and not can_set_dns(node):
            raise ValueError(MISSING)
        dns = _DOH if node_doh else _node_dns(node.get("server"))
        if dns or node_doh is not None:
            # Explicitly override a previously saved choice during a draft test.
            result["dns"] = dns or {"enable": False}
    elif sys.platform == "darwin":
        try:
            ipaddress.ip_address(node.get("server"))
        except ValueError:
            path = config_path()
            if path and node.get("server"):
                dns = _node_dns(node["server"], directory=path.parent)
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


# Diagnostic text is assembled from fixed labels and timings. No raw subprocess
# output, URLs, credentials, IPs or provider-supplied names go into the trace.
_trace_context = threading.local()
_traces = {}
_trace_lock = threading.Lock()


def trace(message):
    sink = getattr(_trace_context, "sink", None)
    if sink:
        sink(message)


def trace_lines(key):
    with _trace_lock:
        item = _traces.get(key)
        return list(item[1]) if item and time.monotonic() - item[0] < 300 else []


def traced(key, action, version, *, standalone=False):
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
        return action()
    start, lines = time.monotonic(), []
    with _trace_lock:
        for old in list(_traces):
            if start - _traces[old][0] >= 300:
                del _traces[old]
        if len(_traces) >= 64:
            del _traces[next(iter(_traces))]
        _traces[key] = (start, lines)

    last, repeats = "", 0
    def emit(message):
        nonlocal last, repeats
        with _trace_lock:
            repeats = repeats + 1 if message == last else 1
            last = message
            if repeats > 2:
                lines.pop()
            suffix = "（重复 %d 次）" % (repeats - 1) if repeats > 1 else ""
            lines.append("+%5d ms  %s%s" % (1000 * (time.monotonic() - start), message, suffix))
            del lines[:-80]

    _trace_context.sink = emit
    try:
        emit("easyCC %s · %s · %s" % (version, time.strftime("%H:%M:%S"), "仅测中转" if standalone else "完整链路测试"))
        result = action()
        emit("测试通过" if result.get("ok") else "测试失败")
        return dict(result, trace=list(lines))
    finally:
        _trace_context.sink = None


def error_tag(exc):
    import ssl
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "TLS 证书验证失败"
    if isinstance(exc, ssl.SSLError):
        return "TLS 握手失败"
    if isinstance(exc, socket.gaierror):
        return "DNS 解析失败"
    if isinstance(exc, TimeoutError):
        return "超时"
    if isinstance(exc, ConnectionRefusedError):
        return "连接被拒绝"
    if isinstance(exc, ConnectionResetError):
        return "对端重置连接"
    if isinstance(exc, ConnectionError):
        return "连接中断"
    if isinstance(exc, OSError):
        return "系统错误 %s" % (exc.errno if type(exc.errno) is int else "-")
    return "响应异常"


def _kernel_tag(line):
    text = line.lower()
    if "dial easycc_node" not in text or "error:" not in text:
        return ""
    detail = text.split("error:", 1)[1]
    # Preserve the useful low-level error identifiers only.
    tags = [s for s in ("dial tcp", "dial udp", "dns resolve", "no such host", "lookup",
            "no route to host", "network is unreachable", "connection refused",
            "authentication failed", "unauthorized", "certificate", "x509", "tls handshake",
            "i/o timeout", "context deadline exceeded", "no recent network activity",
            "connection reset by peer", "actively refused", "wsasend", "connectex",
            "failed to respond", "permission denied", "eof", "wsaioctl", "listen udp", "winapi error #10045", "connection timed out") if s in detail]
    if re.search(r"\b198\.(18|19)\.\d+\.\d+\b",detail):
        tags.append("解析地址落在 198.18.0.0/15，请检查 Fake-IP")
    return " / ".join(tags) or "拨号失败（无匹配错误码）"


def _diagnosis(line, protocol):
    # Keep only a fixed classification. Never store the raw diagnostic, host or account.
    message = line.lower()
    if "dial easycc_node" not in message or "error:" not in message:
        return ""
    detail = message.split("error:", 1)[1]
    for patterns, reason in (
        (("dns resolve", "no such host", "lookup ", "couldn't find ip"), "中转节点域名解析失败，请检查 DNS 和节点地址"),
        (("authentication failed", "unauthorized", "invalid password"), "中转节点认证失败，请刷新订阅后重新选择节点"),
        (("x509:", "certificate", "tls handshake"), "中转节点 TLS 验证失败，请检查节点域名、证书和系统时间"),
        (("network is unreachable", "no route to host"), "中转节点网络不可达，请检查网络路由"),
        (("connection refused",), "中转连接被拒绝，请检查节点和端口"),
        (("dial tcp",), "中转节点 TCP 拨号超时" if "timeout" in detail or "timed out" in detail else "中转节点 TCP 拨号失败"),
        (("deadline exceeded", "timeout", "timed out", "no recent network activity"),
         "独立中转连接超时"),
    ):
        if any(text in detail for text in patterns):
            return protocol.upper() + " · " + reason
    return ""


def _read_warnings(proc, protocol, emit=None):
    with proc.stdout as output:
        for line in output:
            text = line.decode("utf-8", errors="replace")
            reason = _diagnosis(text, protocol)
            if text.strip() == "easycc-native-launch-failed":
                reason = "Windows 原生组件启动失败，请检查 WSL 互操作与文件权限"
            if emit:
                tag = _kernel_tag(text)
                if tag:
                    emit("Mihomo · %s · %s" % (protocol.upper(), tag))
                elif text.strip() == "easycc-native-launch-failed":
                    emit(reason)
                elif "initial configuration error" in text.lower():
                    emit("Mihomo 配置解析失败")
                elif "address already in use" in text.lower():
                    emit("本地监听端口被占用")
            if reason:
                proc.relay_error = reason
                proc.relay_failed.set()


@contextlib.contextmanager
def activate(host, diagnose=False, *, node_doh=None, on_start=None):
    if not host or not host.endswith(SUFFIX):
        yield None, None
        return
    node = nodes().get(PREFIX + host[:-len(SUFFIX)])
    binary = core()
    if not node or not binary:
        trace("未找到所选节点或中转内核")
        raise ValueError(MISSING)
    side = ("Windows 原生" if native_enabled() else "WSL") if os.environ.get("EASYCC_WSL") == "1" else "本机"
    trace("%s · %s · 启动独立内核" % (side, node["type"].upper()))
    user, password = secrets.token_hex(8), secrets.token_hex(24)
    with socket.socket() as temp:
        temp.bind(("127.0.0.1", 0))
        port = temp.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="easycc-node-") as d:
        path = Path(d) / "config.yaml"
        cfg = config(node, port, user, password, node_doh=node_doh)
        try:
            ipaddress.ip_address(node["server"])
            trace("中转地址为 IP，无需 DNS")
        except ValueError:
            dns = cfg.get("dns", {})
            if dns.get("proxy-server-nameserver-policy"):
                count = len({url for group in dns["proxy-server-nameserver-policy"].values() for url in group})
                source = "Clash 订阅专用 DNS · 命中域名规则（%d 个解析器）" % count
            elif dns is _DOH:
                source = "阿里加密 DNS · 手动覆盖"
            elif dns.get("enable"):
                source = "Clash 节点 DNS"
            else:
                source = "系统 DNS"
            trace("中转地址为域名 · 使用" + source)
            if any(url.endswith("#skip-cert-verify=true")
                   for group in dns.get("proxy-server-nameserver-policy", {}).values() for url in group):
                trace("订阅指定的 DoH 解析器跳过证书校验 · HTTPS 测试仍校验证书")
        if node["type"] in ("anytls", "hysteria2"):
            trace("中转传输 · " + ("TCP" if node["type"] == "anytls" else "QUIC / UDP"))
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
        proc.relay_failed = threading.Event()
        if diagnose:
            threading.Thread(target=_read_warnings, args=(proc, node["type"], getattr(_trace_context, "sink", None)), daemon=True).start()
        try:
            if on_start is not None:
                on_start(proc)
            for _ in range(145 if native_enabled() else 70):
                if proc.poll() is not None:
                    break
                try:
                    started = ready(port, user, password)
                except OSError:
                    started = False
                if started:
                    trace("本机中转监听及认证通过，尚未验证远端节点")
                    path.unlink()
                    yield {"host": "127.0.0.1", "port": port, "type": "socks5", "user": user, "pass": password}, proc
                    return
                time.sleep(.075)
            trace("独立内核未就绪 · " + ("启动超时" if proc.poll() is None else "进程退出 %s" % proc.returncode))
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
