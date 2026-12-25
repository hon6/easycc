"""Local import of Clash nodes and plain or base64 subscriptions. No provider scripts."""
import base64
import collections
import os
from pathlib import Path
import re
import socket
import urllib.parse
import urllib.request

from vendor import yaml

LIMIT = 2 * 1024 * 1024


class SafeConfig(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ValueError("YAML alias")
        self.count = getattr(self, "count", 0) + 1
        if self.count > 60000:
            raise ValueError("configuration too large")
        return super().compose_node(parent, index)


def download(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("use https")

    class HTTPSOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if urllib.parse.urlsplit(newurl).scheme != "https":
                raise ValueError("use https")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    request = urllib.request.Request(url, headers={"User-Agent": "clash.meta easyCC"})
    with urllib.request.build_opener(HTTPSOnly()).open(request, timeout=20) as response:
        return response.read(LIMIT + 1).decode("utf-8-sig")


VERGE_DIR = "io.github.clash-verge-rev.clash-verge-rev"


def clash_dirs():
    home = Path.home()
    if os.environ.get("EASYCC_WSL") == "1":
        # The launcher resolves the current Windows user's roaming directory with wslpath.
        # Older launchers only provide <USERPROFILE>/.easycc. Never scan other users.
        roaming = os.environ.get("EASYCC_WINDOWS_APPDATA")
        base = os.environ.get("EASYCC_HOME")
        if roaming and Path(roaming).is_absolute():
            yield Path(roaming) / VERGE_DIR
        elif base and Path(base).is_absolute() and Path(base).name == ".easycc":
            yield Path(base).parent / "AppData/Roaming" / VERGE_DIR
        return
    yield home / "Library/Application Support" / VERGE_DIR
    yield home / ".local/share" / VERGE_DIR
    yield home / ".config/mihomo"
    yield home / ".config/clash"


def local_clash():
    for d in clash_dirs():
        for filename in ["clash-verge.yaml", "config.yaml", "config.yml"]:
            p = d / filename
            if not p.is_file():
                continue
            with p.open("r", errors="replace") as f:
                head = f.read(65536)
            for kind, port in re.findall(r"^(mixed-port|socks-port|port):[ \t]*(\d+)", head, re.M):
                if not 0 < int(port) <= 65535:
                    continue
                try:
                    with socket.create_connection(("127.0.0.1", int(port)), timeout=1):
                        return [{"name": "本机 Clash", "type": "http" if kind == "port" else "socks5",
                                 "host": "127.0.0.1", "port": int(port), "user": "", "pass": ""}], {}
                except OSError:
                    continue
    raise ValueError("no local Clash listener")


def parse(text):
    if not text or len(text.encode()) > LIMIT:
        raise ValueError("invalid length")
    text = text.strip().lstrip("\ufeff")
    if re.fullmatch(r"[\w+/=\s-]+", text, re.ASCII):
        text = base64.b64decode(re.sub(r"\s", "", text) + "===", altchars=b"-_").decode("utf-8-sig")
    if re.search(r"(?m)^\s*(?:proxies|payload)\s*:", text) or text.startswith(("{", "[")):
        config = yaml.load(text, Loader=SafeConfig)
        items = config if isinstance(config, list) else config.get("proxies", config.get("payload", []))
        if not isinstance(items, list):
            raise ValueError("no nodes")
    else:
        items = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                u = urllib.parse.urlsplit(line)
                if u.scheme not in ("socks", "socks5", "socks5h", "http"):
                    items.append({"type": u.scheme})
                    continue
                user, pwd = (urllib.parse.unquote(x or "") for x in (u.username, u.password))
                if u.path not in ("", "/") or u.query:
                    raise ValueError
                items.append({"type": u.scheme, "server": u.hostname, "port": u.port, "username": user,
                              "password": pwd, "name": urllib.parse.unquote(u.fragment)})
            except ValueError:
                items.append({})
    result, skipped = [], collections.Counter()
    if len(items) > 3000:
        raise ValueError("too many nodes")
    for raw in items:
        if not isinstance(raw, dict):
            skipped["格式"] += 1
            continue
        t = str(raw.get("type", "")).lower()
        if t not in ("http", "socks5", "socks", "socks5h") or raw.get("tls") or raw.get("dialer-proxy"):
            skipped[("TLS/多跳" if t in ("http", "socks5", "socks", "socks5h") else t if re.fullmatch("[a-z0-9-]{1,16}", t) else "其他")] += 1
            continue
        host = str(raw.get("server") or "")
        try:
            port = int(raw.get("port"))
        except (ValueError, TypeError):
            port = 0
        if not re.fullmatch("[A-Za-z0-9.-]{1,253}", host) or not 1 <= port <= 65535:
            skipped["格式"] += 1
            continue
        result.append({"name": str(raw.get("name") or "")[:100], "type": "http" if t == "http" else "socks5",
                       "host": host, "port": port, "user": str(raw.get("username", "")), "pass": str(raw.get("password", ""))})
    return result, skipped
