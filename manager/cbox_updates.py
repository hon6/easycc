"""Immutable client updater. Only version-bound, signed manager bundles are loaded."""
import base64
import hashlib
import http.client
import importlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

HERE = Path(__file__).resolve().parent
BASE_VERSION = (HERE.parent / "VERSION").read_text().strip()
PUBLIC_KEY = HERE / "hotfix-public.pem"
FILES = {"cbox_manager.py", "cbox_clash.py", "cbox_cloud.py", "cbox_import.py",
         "cbox_transfer.py", "cbox_vscode.py", "web/index.html", "web/qrcode.js"}
LIMIT = 4 * 1024 * 1024
SESSION = secrets.token_hex(12)
ACTIVE = 0
ASSETS = {}
LOCK = threading.Lock()
RELOADING = False
# Kept separate from project mounts, VM storage, and the application signature.
STORE = Path.home() / ".local" / "state" / "easycc" / "updates" / BASE_VERSION


class UpdateError(Exception):
    pass


def fetch(name, limit):
    conn = http.client.HTTPSConnection("easycc.betac.cn", timeout=12)
    try:
        conn.request("GET", "/releases/hot/" + BASE_VERSION + "/" + name,
                     headers={"Cache-Control": "no-cache"})
        response = conn.getresponse()
        if response.status == 404 and name == "latest.json":
            return None
        if response.status != 200:
            raise UpdateError("更新服务器暂时不可用，请稍后重试")
        data = response.read(limit + 1)
        if len(data) > limit:
            raise UpdateError("更新文件超出大小限制")
        return data
    finally:
        conn.close()


def verify(envelope, fresh=True):
    payload = base64.b64decode(envelope["payload"], validate=True)
    signature = base64.b64decode(envelope["signature"], validate=True)
    openssl = next((p for p in ("/usr/bin/openssl", "/bin/openssl") if os.access(p, os.X_OK)), None)
    if not openssl:
        raise UpdateError("需要安装 OpenSSL 才能验证更新")
    with tempfile.NamedTemporaryFile() as sig:
        sig.write(signature)
        sig.flush()
        result = subprocess.run([openssl, "dgst", "-sha256", "-verify", str(PUBLIC_KEY),
                                 "-signature", sig.name], input=payload, capture_output=True, timeout=8)
    if result.returncode:
        raise UpdateError("更新签名验证失败")
    meta = json.loads(payload)
    if (meta["base"] != BASE_VERSION or meta["format"] != 1
            or type(meta["revision"]) is not int or not 0 < meta["revision"] < 10**9
            or not re.fullmatch("[0-9a-f]{64}", meta["sha256"])
            or not isinstance(meta["notes"], str) or len(meta["notes"]) > 1500):
        raise UpdateError("此更新与客户端不兼容")
    if fresh and not time.time() < meta["expires"]:
        raise UpdateError("更新清单已过期，请稍后重新检查")
    return meta


def inspect_bundle(data, meta):
    if len(data) > LIMIT or hashlib.sha256(data).hexdigest() != meta["sha256"]:
        raise UpdateError("更新包校验失败")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if (len(z.namelist()) != len(FILES) or set(z.namelist()) != FILES
                or sum(f.file_size for f in z.infolist()) > LIMIT):
            raise UpdateError("更新包内容不完整")
        items = {name: z.read(name) for name in FILES}
    for name, raw in items.items():
        if name.endswith(".py"):
            compile(raw, name, "exec")
        elif not raw.decode("utf-8").strip():
            raise UpdateError("更新包缺少界面资源")
    if b'id="hotCheck"' not in items["web/index.html"]:
        raise UpdateError("更新界面缺少恢复入口")
    return {name: raw for name, raw in items.items() if name.startswith("web/")}


def asset(name):
    return ASSETS[name] if name in ASSETS else (HERE / name).read_bytes()


def write(path, data):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def state():
    try:
        s = json.loads((STORE / "state.json").read_bytes())
        if not isinstance(s, dict) or type(s.get("highest", 0)) is not int:
            raise ValueError("Invalid update state")
        return s
    except FileNotFoundError:
        return {}
    except (ValueError, OSError):
        return {"notice": "本地补丁信息无法读取，已使用安装版"}


def save(s):
    write(STORE / "state.json", json.dumps(s).encode())


def status():
    s = state()
    return {"ok": True, "version": BASE_VERSION, "revision": ACTIVE, "session": SESSION,
            "rollback": "previous" in s, "notice": s.get("notice", "")}


def package(meta):
    return STORE / (meta["sha256"] + ".zip")


def validate_saved(envelope):
    meta = verify(envelope, fresh=False)
    return meta, inspect_bundle(package(meta).read_bytes(), meta)


def prepare(action, revision=None):
    """Download without stopping the manager. Activation is a separate atomic step."""
    s = state()
    if action != "check":
        selected = verify(s["active"], fresh=False)["revision"] if s.get("active") else 0
        if selected != ACTIVE:
            raise UpdateError("其他窗口已切换版本，请重新打开客户端")
    if action == "rollback":
        if "previous" not in s:
            raise UpdateError("没有可恢复的版本")
        previous = s.pop("previous")
        if previous:
            validate_saved(previous)
        s.update(active=previous, notice="已回退到上一版本")
        return s
    raw = fetch("latest.json", 16384)
    if raw is None:
        if action == "check":
            return {"ok": True, "available": False, "message": "此版本暂无已发布的热更新"}
        raise UpdateError("此更新已撤回")
    envelope = json.loads(raw)
    meta = verify(envelope)
    rev = meta["revision"]
    if rev <= ACTIVE or rev < s.get("highest", 0):
        if action == "check":
            return {"ok": True, "available": False, "message": "当前已是最新补丁"}
        raise UpdateError("请重新检查更新")
    if action == "check":
        return {"ok": True, "available": True, "revision": rev, "notes": meta["notes"]}
    if action != "apply" or type(revision) is not int or rev != revision:
        raise UpdateError("更新内容已变化，请重新检查")
    data = fetch(meta["sha256"] + ".zip", LIMIT)
    inspect_bundle(data, meta)
    path = package(meta)
    write(path, data)
    # Import the signed backend in isolation before replacing the running service.
    probe = subprocess.run([sys.executable, "-I", "-B", "-c",
        "import sys;sys.path[:0]=sys.argv[1:];import cbox_manager as m;"
        "assert m.__file__.startswith(sys.argv[1]);assert callable(m.main) and m.Handler",
        str(path), str(HERE)], capture_output=True, timeout=15)
    if probe.returncode:
        raise UpdateError("新版管理服务启动检查失败，已保留当前版本")
    s.update(previous=s.get("active"), active=envelope, highest=rev, notice="已安装热更新")
    return s


def reload_manager():
    os.execv(sys.executable, [sys.executable, "-I", "-B", str(HERE / "cbox_manager.py"), "--no-open"])


def boot():
    """Called before importing patchable modules, also on ordinary app startup."""
    global ACTIVE, ASSETS
    s = state()
    if not s.get("active"):
        return
    try:
        meta, ASSETS = validate_saved(s["active"])
        ACTIVE = meta["revision"]
        sys.path.insert(0, str(package(meta)))
        module = importlib.import_module("cbox_manager")
        if not module.__file__.startswith(str(package(meta))):
            raise UpdateError("无法载入补丁")
        module.main()
    except Exception:
        # One rollback to the previously verified version, then the bundled version.
        s.update(active=s.pop("previous", None), notice="补丁未能启动，已自动回退")
        save(s)
        reload_manager()
    raise SystemExit(0)
