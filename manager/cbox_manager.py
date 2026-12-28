"""easycc 客户端：本机管理服务（类似指纹浏览器客户端的后端）。
只监听 127.0.0.1，只用 Python 标准库。和 easycc 命令共用 ~/.easycc 下的数据：
  <实例>/meta.env、<实例>/conf/config.env   easycc 的原有格式
  <实例>/profile.json                         客户端附加信息（分组、备注、代理库引用、最近出口）
  proxies.json                                代理库
  manager.json                                客户端设置
启动、停止、建镜像等耗时操作调用 easycc 命令，放进任务队列，界面轮询进度。
CBOX_MANAGER_FAKE=1 时不碰容器运行时（演示 / 测试界面用）。"""
import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import platform
import re
import secrets
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cbox_updates as updates  # noqa: E402
if __name__ == "__main__":
    updates.boot()
# Native tools and the VM image always come from the original application.
HERE = str(updates.HERE)
import cbox_transfer  # noqa: E402
import cbox_clash  # noqa: E402
import cbox_cloud  # noqa: E402
try:
    VERSION = open(os.path.join(os.path.dirname(HERE), "VERSION")).read().strip()
except OSError:
    VERSION = "dev"
CLI = os.path.join(os.path.dirname(HERE), "easycc")
BASE = os.environ.get("EASYCC_HOME") or os.environ.get("CLAUDE_BOX_HOME") or os.path.expanduser("~/.easycc")
# 改名前的数据目录（~/.claude-box）自动搬过来
if not (os.environ.get("EASYCC_HOME") or os.environ.get("CLAUDE_BOX_HOME")) and not os.path.exists(BASE) \
        and os.path.isdir(os.path.expanduser("~/.claude-box")):
    os.rename(os.path.expanduser("~/.claude-box"), BASE)
FAKE = os.environ.get("CBOX_MANAGER_FAKE") == "1"
IS_MAC = platform.system() == "Darwin"
IS_WSL = os.environ.get("EASYCC_WSL") == "1"     # Windows 版：客户端跑在 easyCC 的 WSL 发行版里


def host_path(p):
    """Windows 版：界面里填的 Windows 路径（C:\\代码\\项目）换成 WSL 里的路径（/mnt/c/代码/项目）"""
    p = str(p or "").strip()
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", p)
    if IS_WSL and m:
        return "/mnt/%s/%s" % (m.group(1).lower(), m.group(2).replace("\\", "/"))
    return p
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


# ---------------- 文件工具 ----------------

def read_env(path):
    """读 KEY='value' / KEY=value 格式（兼容 shell 的 '\\'' 转义）"""
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return out
    for line in text.splitlines():
        m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
        if not m:
            continue
        out[m.group(1)] = unquote_shell(m.group(2).strip())
    return out


def unquote_shell(v):
    """'a'\\''b' → a'b；"x" → x；裸值原样（去掉行尾注释）"""
    if not v or v[0] not in "'\"":
        return v.split(" #", 1)[0].strip()
    out, i = [], 0
    while i < len(v):
        c = v[i]
        if c == "'":
            j = v.find("'", i + 1)
            if j < 0:
                out.append(v[i + 1:])
                break
            out.append(v[i + 1:j])
            i = j + 1
        elif c == '"':
            j = v.find('"', i + 1)
            out.append(v[i + 1:j if j >= 0 else len(v)])
            i = (j + 1) if j >= 0 else len(v)
        elif c == "\\" and i + 1 < len(v):
            out.append(v[i + 1])
            i += 2
        elif c.isspace():
            break
        else:
            out.append(c)
            i += 1
    return "".join(out)


def shq(v):
    return "'" + str(v).replace("'", "'\\''") + "'"


def update_env(path, updates, mode=0o600):
    """按键改写 env 文件，其它行（注释等）原样保留"""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    done = set()
    out = []
    for line in lines:
        m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)=", line)
        if m and m.group(1) in updates:
            if m.group(1) not in done:
                out.append("%s=%s" % (m.group(1), shq(updates[m.group(1)])))
                done.add(m.group(1))
            continue
        out.append(line)
    for k, v in updates.items():
        if k not in done:
            out.append("%s=%s" % (k, shq(v)))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


_write_lock = threading.RLock()     # 设置、profile 是「读-改-写」：多个线程同时改会互相覆盖


def write_json(path, data):
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())   # 临时文件各用各的，同时写不会撞
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# ---------------- 设置 ----------------

def settings():
    s = read_json(os.path.join(BASE, "manager.json"), {})
    s.setdefault("runtime", "auto")
    if s["runtime"] == "container":
        s["runtime"] = "auto"
    s.setdefault("arch", read_env(os.path.join(BASE, "settings.env")).get("ARCH", "amd64"))
    if not s.get("token"):
        s["token"] = secrets.token_urlsafe(24)
        os.makedirs(BASE, exist_ok=True)
        write_json(os.path.join(BASE, "manager.json"), s)
    return s


def save_settings(updates):
    with _write_lock:
        s = settings()
        s.update(updates)
        write_json(os.path.join(BASE, "manager.json"), s)
    if "arch" in updates:
        update_env(os.path.join(BASE, "settings.env"), {"ARCH": updates["arch"]}, 0o600)
    return s


APP_RES = os.path.abspath(os.path.join(HERE, "..", ".."))          # easyCC.app/Contents/Resources（从 App 里运行时）
VM_DIR = os.path.join(BASE, "vm")


def app_vm():
    """App 自带的虚拟机（macOS 12–25 / Intel 用）"""
    for d in (os.path.join(APP_RES, "vm"), "/Applications/easyCC.app/Contents/Resources/vm"):
        if os.access(os.path.join(d, "easycc-vm"), os.X_OK):
            return d
    return ""


def mac_major():
    try:
        return int(platform.mac_ver()[0].split(".")[0])
    except (ValueError, IndexError):
        return 0


def runtime():
    """container（macOS 26 + Apple 芯片）/ vm（更早的 macOS，App 自带虚拟机）/ docker / podman"""
    s = settings().get("runtime", "auto")
    if s == "vm":
        return "vm" if app_vm() else ""
    if s != "auto":
        return s if shutil.which(s) else ""
    if IS_MAC and app_vm():
        return "vm"
    for r in ("docker", "podman"):
        if shutil.which(r):
            return r
    return ""


def rt_bin(rt=None):
    """真正要执行的命令：vm 运行时用 App 自带的 docker 命令，连虚拟机的 docker.sock"""
    rt = rt or runtime()
    if rt == "vm":
        os.environ.pop("DOCKER_CONTEXT", None)
        os.environ["DOCKER_HOST"] = "unix://" + os.path.join(VM_DIR, "docker.sock")
        b = os.path.join(APP_RES, "bin", "docker")
        return b if os.access(b, os.X_OK) else "docker"
    return rt


def _vm_data_id():
    try:
        st = os.stat(os.path.join(VM_DIR, "data.img"))
        return "%d-%d" % (st.st_ino, int(st.st_birthtime if hasattr(st, "st_birthtime") else st.st_ctime))
    except OSError:
        return ""


def _vm_image_status(timeout=10):
    """A sleeping legacy VM may have an image even if it never wrote a marker."""
    disk = _vm_data_id()
    marker = os.path.join(VM_DIR, "image-loaded")
    if not vm_up():
        if not disk:
            return False if not os.path.exists(os.path.join(VM_DIR, "data.img")) else None
        try:
            with open(marker, encoding="ascii") as f:
                return True if f.read().strip() == disk else None
        except (OSError, UnicodeError):
            return None
    try:
        p = subprocess.run([rt_bin("vm"), "image", "inspect", "easycc:latest"],
                           capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode and b"no such image" not in p.stderr.lower() and b"no such object" not in p.stderr.lower():
        return None  # An unavailable daemon is not evidence of a missing image.
    present = p.returncode == 0
    if disk and disk == _vm_data_id():
        try:
            if present:
                with tempfile.NamedTemporaryFile(dir=VM_DIR, delete=False, mode="w") as f:
                    f.write(disk)
                try:
                    os.replace(f.name, marker)
                finally:
                    if os.path.exists(f.name):
                        os.remove(f.name)
            else:
                os.unlink(marker)
        except OSError:
            pass  # The live result remains valid if the cache cannot be updated.
    return present


def vm_ensure_image(job):
    """Verify the actual VM tag before downloading and after every import."""
    if not vm_up():
        _emit(job, "▸ 启动 easyCC 虚拟机")
        if _setup_command(job, _vm_start_args(), 180, env=cli_env()):
            return False
    _emit(job, "正在检查虚拟机中的 easycc:latest…")
    status = _vm_image_status(30)
    if status is None or not vm_up():
        _emit(job, "无法确认镜像状态，请检查虚拟机连接后重试，未重新下载")
        return False
    if status and not (job["kind"] == "build" and job.get("arg") == "rebuild"):
        _emit(job, "环境镜像已就绪，直接使用已有镜像")
        return True
    if job["kind"] != "build" and settings().get("imageURL"):
        return _pull_image(job) == 0
    # The bundled CLI rechecks the same cached archive and handles Rosetta.
    _download_for_import(job)
    _emit(job, "校验通过，正在导入虚拟机，请勿退出…")
    if _setup_command(job, ["bash", CLI, "build", "--arch", "amd64"], 900, env=cli_env()):
        _emit(job, "导入失败，已保留校验过的底包")
        return False
    return _verify_vm_import(job)


def _verify_vm_import(job):
    if vm_up() and _vm_image_status(30) is True:
        _emit(job, "环境镜像已就绪，可以创建或启动环境")
        return True
    _emit(job, "导入后未能验证 easycc:latest，请检查虚拟机连接和镜像标签")
    return False


def vm_up():
    # The two files survive a native crash. Never treat stale sockets as a live VM.
    try:
        if not stat.S_ISSOCK(os.stat(os.path.join(VM_DIR, "docker.sock")).st_mode):
            return False
        with open(os.path.join(VM_DIR, "vm.pid"), encoding="ascii") as f:
            pid = int(f.read(32).strip())
        if pid <= 1:
            return False
        os.kill(pid, 0)
        return True
    except (ValueError, OverflowError, OSError):
        return False


def _vm_start_args():
    # Apply the soft limit only to the VM launcher and its children. Do not
    # change launchd, lower an existing limit or raise a user's hard limit.
    return ["/bin/bash", "-c", """
soft=$(ulimit -Sn)
hard=$(ulimit -Hn)
target=8192
if [[ "$hard" != unlimited && "$hard" -lt "$target" ]]; then target=$hard; fi
if [[ "$soft" != unlimited && "$soft" -lt "$target" ]]; then
    ulimit -Sn "$target" || echo '无法提高虚拟机的文件描述符上限'
fi
echo "虚拟机文件描述符上限 $(ulimit -Sn)"
exec /bin/bash "$@"
""", "easycc-vm-start", CLI, "vm", "start"]


def _vm_stopped_reason():
    if vm_up():
        return ""
    if os.path.isfile(os.path.join(VM_DIR, "vm.pid")):
        try:
            with open(os.path.join(VM_DIR, "vm.log"), "rb") as f:
                f.seek(max(0, os.fstat(f.fileno()).st_size - 4096))
                if b"Too many open files" in f.read():
                    return "上次虚拟机达到文件描述符上限后退出。启动环境时会重新启动虚拟机。"
        except OSError:
            pass
        return "上次虚拟机未正常退出。启动环境时会自动恢复运行时。"
    return "虚拟机已停止，启动环境时会自动启动。"


def _mac_forwarder_python():
    """The original Mac CLI runs cbox_portfwd.py in a fresh isolated interpreter.
    Preload the verified relay module there too, without modifying the app bundle.
    All other CLI invocations use the original interpreter unchanged.
    """
    bootstrap = """import runpy, sys
from pathlib import Path
sys.argv = sys.argv[1:]
sys.path.insert(0, str(Path(sys.argv[0]).parent))
import cbox_updates as updates
meta, _ = updates.validate_saved(updates.state()['active'])
bundle = str(updates.package(meta))
sys.path.insert(0, bundle)
import cbox_clash
if not cbox_clash.__file__.startswith(bundle + '/'):
    sys.exit('Invalid relay module')
runpy.run_path(sys.argv[0], run_name='__main__')
"""
    exe = shlex.quote(sys.executable)
    forwarder = shlex.quote(os.path.join(HERE, "cbox_portfwd.py"))
    script = f"""#!/bin/sh
if [ "$1" = -I ] && [ "$2" = -B ] && [ "$3" -ef {forwarder} ]; then
    shift 2
    exec {exe} -I -B -c {shlex.quote(bootstrap)} "$@"
fi
exec {exe} "$@"
"""
    launcher = updates.STORE / ("forwarder-" + hashlib.sha256(script.encode()).hexdigest()[:16])
    cbox_clash._atomic_text(launcher, script, executable=True)
    return str(launcher)


def cli_env():
    env = dict(os.environ)
    rt = runtime()
    if rt:
        env["EASYCC_RUNTIME"] = rt
    env["EASYCC_ARCH"] = settings().get("arch", "amd64")
    env["EASYCC_HOME"] = BASE
    if IS_WSL and updates.ACTIVE:
        cbox_clash.forwarder_env(env)
    elif IS_MAC and updates.ACTIVE and not FAKE:
        env["EASYCC_PYTHON"] = _mac_forwarder_python()
    return env


# ---------------- 运行状态 ----------------

_fake_running = set()
_state_cache = {"t": 0, "names": set(), "error": ""}


class _VMDown(Exception):
    pass


def running_names():
    if FAKE:
        return set(_fake_running), ""
    if time.time() - _state_cache["t"] < 2:
        return _state_cache["names"], _state_cache["error"]
    rt = runtime()
    names, err = set(), ""
    if not rt:
        err = ("没找到容器运行时（Docker / OrbStack / Podman / Apple container）" if IS_MAC else
               "没找到容器运行时（Podman 或 Docker）" if platform.system() == "Linux" else "没找到容器运行时")
    else:
        cmd = [rt, "ls", "-q"] if rt == "container" else [rt_bin(rt), "ps", "--format", "{{.Names}}"]
        try:
            if rt == "vm" and not vm_up():
                raise _VMDown()
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
            if p.returncode == 0:
                names = {n.strip() for n in p.stdout.splitlines() if n.strip()}
            else:
                err = (p.stderr or "").strip().splitlines()[-1:] and (p.stderr or "").strip().splitlines()[-1] or "%s 没在运行" % rt
        except _VMDown:
            pass                       # 虚拟机没开：没有环境在运行，启动环境时会自动开
        except (OSError, subprocess.TimeoutExpired) as exc:
            err = "%s 不可用：%s" % (rt, exc)
    _state_cache.update(t=time.time(), names=names, error=err)
    return names, err


def rt_exec(name, args, timeout=150):
    """在容器里执行命令（root）"""
    if FAKE:
        time.sleep(1)
        return 0, "OK"
    rt = runtime()
    try:
        p = subprocess.run([rt_bin(rt), "exec", "easycc-" + name] + args, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


# ---------------- 首次运行与运行时修复 ----------------

def runtime_intro():
    with _jobs_lock:
        active = next((j["id"] for j in _jobs.values() if j["kind"] == "runtime-setup"
                       and j["state"] in ("queued", "running")), "")
    return {"platform": "Windows · WSL 2" if IS_WSL else "macOS" if IS_MAC else "Linux",
            "first": not FAKE and not settings().get("runtimeReady") and not env_names(), "job": active}


def _linux_install():
    # 使用系统目录中的包管理器，网页不能传入命令或参数。
    for tool, args in (("apt-get", ["install", "-y", "--no-remove", "podman"]),
                       ("dnf", ["install", "-y", "podman"]),
                       ("pacman", ["-S", "--needed", "--noconfirm", "podman"]),
                       ("zypper", ["--non-interactive", "install", "podman"])):
        if os.access("/usr/bin/" + tool, os.X_OK):
            return ["/usr/bin/" + tool] + args
    return []


def runtime_plan(rt, error):
    def plan(action, label, message, command=""):
        return dict(action=action, label=label, message=message, command=command)

    def linux_action(action, label, message, args):
        cmd = "sudo " + " ".join([os.path.basename(args[0])] + args[1:])
        if os.access("/usr/bin/pkexec", os.X_OK):
            return plan(action, label, message + "请在系统弹窗中授权。", cmd)
        return plan("check", "重新检测", message + "请在终端执行下方命令，完成后这里会自动检测。", cmd)

    if FAKE:
        return plan("check", "检查连接", "当前使用演示模式。")
    if rt == "vm" and (error or not vm_up()):
        return plan("vm", "启动虚拟机", "将启动 easyCC 自带的虚拟机。首次启动需要解压系统文件。")
    if rt and not error:
        return plan("check", "验证连接", "已检测到可用的运行时。验证连接后就可以创建环境。")
    if IS_WSL:
        if rt != "docker":
            return plan("check", "重新检测", "未找到内置 Docker。请确认运行时选择了自动，并重新打开 Windows 版 easyCC。")
        return plan("wsl", "启动 Docker", "正在使用 Windows 版自带的 WSL 2。Docker 服务尚未就绪，无需安装 Docker Desktop 或 Podman。")
    if IS_MAC:
        return plan("check", "重新检测", "请打开 Docker Desktop 或 OrbStack，或在设置中选择 easyCC 自带的虚拟机。")
    if not rt:
        if settings()["runtime"] == "docker":
            return plan("check", "重新检测", "未找到指定的 Docker。请安装 Docker，或在设置中选择自动。")
        args = _linux_install()
        if args:
            return linux_action("install", "安装 Podman", "未找到运行时。将从系统软件源安装 Podman 和所需依赖。", args)
        return plan("check", "重新检测", "请用系统的软件包管理器安装 Podman 或 Docker，然后重新检测。")
    if rt == "docker":
        if "permission denied" in error.lower():
            return plan("check", "重新检测", "当前用户没有访问 Docker 的权限。请联系系统管理员，或在设置中改用已安装的 Podman。")
        if (not os.getenv("DOCKER_HOST") and not os.getenv("DOCKER_CONTEXT")
                and "/var/run/docker.sock" in error and os.access("/usr/bin/systemctl", os.X_OK)
                and os.path.isdir("/run/systemd/system")):
            return linux_action("docker", "启动 Docker", "已安装 Docker，但本机服务未连接。", ["/usr/bin/systemctl", "start", "docker"])
    return plan("check", "重新检测", "运行时暂时无法连接。请检查服务和当前用户权限，或在设置中切换运行时。")


def _setup_command(job, args, timeout, env=None):
    # 将安装器的实际输出同步给引导页与任务日志，避免等待授权时阻塞管理服务。
    with subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace") as p:
        def read_output():
            for line in p.stdout:
                _emit(job, line)

        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        try:
            code = p.wait(timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            raise RuntimeError("等待运行时超时，请检查任务日志后重试")
        reader.join(1)
        return code


def _wsl_log_tail(job):
    try:
        with open("/var/log/dockerd.log", "rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 4096))
            for line in f.read().decode(errors="replace").splitlines()[-8:]:
                _emit(job, line)
    except OSError:
        pass


def _setup_runtime(job):
    def phase(step, text):
        job["step"] = step
        _emit(job, text)

    def fail(text):
        job["message"] = text
        _emit(job, text)
        return 1

    phase(1, "正在检查运行时")
    _state_cache["t"] = 0
    rt = runtime()
    _, error = running_names()
    plan = runtime_plan(rt, error)
    action = plan["action"]
    if action != "check" and action != job["arg"]:
        return fail("运行时状态已变化，请重新确认操作。")
    phase(2, {"wsl": "正在启动内置 Docker", "vm": "正在启动虚拟机", "install": "等待系统授权并安装 Podman",
              "docker": "等待系统授权并启动 Docker"}.get(action, "正在检查服务"))
    if action == "wsl":
        if _setup_command(job, ["/sbin/easycc-wsl-boot"], 20):
            return fail("内置 Docker 启动脚本执行失败，请重新打开 easyCC。")
    elif action == "vm":
        if _setup_command(job, _vm_start_args(), 180):
            return fail("虚拟机未启动。请查看下方日志，检查磁盘空间和虚拟化支持。")
    elif action in ("install", "docker"):
        args = _linux_install() if action == "install" else ["/usr/bin/systemctl", "start", "docker"]
        if not args or _setup_command(job, ["/usr/bin/pkexec"] + args, 1200):
            return fail("授权已取消或系统命令执行失败。可在终端执行下方命令后重新检测。")
    elif error:
        _emit(job, error)
        return fail(plan["message"])

    phase(3, "正在验证运行时连接")
    deadline = time.monotonic() + (60 if action == "wsl" else 0)
    while True:
        _state_cache["t"] = 0
        _, error = running_names()
        if runtime() == "vm" and not vm_up():
            error = "虚拟机暂未启动"
        if not error:
            save_settings({"runtimeReady": True})
            phase(4, "运行时已就绪")
            return 0
        if time.monotonic() >= deadline:
            break
        time.sleep(1)
    _emit(job, error)
    if IS_WSL:
        _wsl_log_tail(job)
        return fail("内置 Docker 未能连接。请退出 easyCC，在 PowerShell 执行 wsl --update，再重新打开。")
    return fail("未能连接运行时。请查看日志或切换运行时后重试。")


# ---------------- 环境 ----------------

def inst_dir(name):
    return os.path.join(BASE, name)


def env_names():
    try:
        return sorted(n for n in os.listdir(BASE) if os.path.isfile(os.path.join(BASE, n, "meta.env")))
    except OSError:
        return []


def parse_proxy(url):
    u = urlsplit(url or "")
    try:
        port = u.port or 1080
    except ValueError:
        port = 1080
    t = (u.scheme or "socks5").lower()
    return {"type": "http" if t in ("http", "https") else "socks5", "host": u.hostname or "", "port": port,
            "user": unquote(u.username or ""), "pass": unquote(u.password or "")}


def build_proxy(d):
    auth = ""
    if d.get("user"):
        auth = quote(d["user"], safe="") + (":" + quote(d.get("pass", ""), safe="") if d.get("pass") else "") + "@"
    return "%s://%s%s:%s" % (d.get("type") or "socks5", auth, d["host"], int(d["port"]))


def env_info(name, running=None):
    d = inst_dir(name)
    meta = read_env(os.path.join(d, "meta.env"))
    conf = read_env(os.path.join(d, "conf", "config.env"))
    prof = read_json(os.path.join(d, "profile.json"), {})
    if running is None:
        running = ("easycc-" + name) in running_names()[0]
    p = parse_proxy(conf.get("PROXY_URL", ""))
    root = meta.get("ROOT_DIR") or meta.get("DIR", "")
    project = conf.get("PROJECT", "")
    guest_cfg = os.path.join(d, "guest", "config.env")
    if running and os.path.isfile(guest_cfg):
        project = read_env(guest_cfg).get("PROJECT", project)
    job = active_job(name)
    return {
        "name": name, "kind": prof.get("kind", "dev"), "group": prof.get("group", ""), "note": prof.get("note", ""), "color": prof.get("color", ""),
        "createdAt": prof.get("createdAt") or int(os.path.getmtime(os.path.join(d, "meta.env"))),
        "lastOpened": prof.get("lastOpened", 0), "proxyId": prof.get("proxyId", ""),
        "proxy": {"type": p["type"], "host": p["host"], "port": p["port"], "user": p["user"], "hasPass": bool(p["pass"])},
        "nativeDesktop": IS_MAC and runtime() == "vm",
        "virtualGPS": conf.get("VIRTUAL_GPS") == "1",
        "offline": conf.get("PROXY_URL") == "offline",
        "exit": {} if conf.get("PROXY_URL") == "offline" else prof.get("exit") or {},
        "root": root, "project": project, "path": root.rstrip("/") + ("/" + project if project else ""),
        "pathShort": short_path(root.rstrip("/") + ("/" + project if project else "")),
        "ports": {"admin": meta.get("ADMIN_PORT", ""), "vnc": meta.get("PORT", ""), "ssh": meta.get("SSH_PORT", "")},
        "hardwarePreset": hardware_preset(meta),
        "cpus": meta.get("CPUS", ""), "memory": meta.get("MEMORY", ""), "screen": conf.get("SCREEN", ""),
        "expectIP": conf.get("EXPECT_IP", ""), "tzOverride": conf.get("TZ_OVERRIDE", ""), "acceptLanguage": conf.get("ACCEPT_LANGUAGE", ""),
        "autostartBrowser": conf.get("AUTOSTART_BROWSER", "1") != "0",
        "browser": conf.get("BROWSER", "firefox") or "firefox",
        "status": ("busy" if job else "running" if running else "stopped"), "job": job,
        "sleeping": (not running) and os.path.exists(sleeping_flag(name)), "keepAwake": bool(prof.get("keepAwake")),
        "tabs": browser_tabs(name),
        "kiteline": _kl_cache.get(name) if running else None,
        "gate": _gate_cache.get(name) if running else None, "exitRule": conf.get("EXIT_RULE", "") or "country",
        "relayId": prof.get("relayId", ""),
        "relay": re.sub(r"(//[^:/@]*:)[^@]*@", r"\1***@", conf.get("RELAY_URL", "")),
        "cloud": {"name": prof.get("cloudName", ""), "version": prof.get("cloudVersion", 0), "syncedAt": prof.get("cloudSyncedAt", 0)},
        "lan": lan_read(name), "phoneActive": bool(name in _phones and _phones[name].port),
        "forwardLocalhost": conf.get("FORWARD_LOCALHOST", "0") == "1",
        "udp": conf.get("SOCKS_UDP") == "1", "hostAccess": False, "hostSsh": False,
        "forwards": [p for p in forwarded_ports(name, running) if p.get("host")] if running else [],
        "adminURL": ("http://127.0.0.1:%s/login?k=%s" % (meta.get("ADMIN_PORT"), conf.get("ADMIN_TOKEN", ""))) if meta.get("ADMIN_PORT") else "",
        "desktopURL": ("http://127.0.0.1:%s/easycc.html?name=%s&password=%s" % (meta.get("PORT"), quote(name), quote(conf.get("VNC_PASSWORD", "")))) if meta.get("PORT") else "",
    }


def short_path(p):
    """主目录换成 ~，太长只留最后三段"""
    home = os.path.expanduser("~")
    if p == home or p.startswith(home + "/"):
        p = "~" + p[len(home):]
    parts = p.split("/")
    return p if len(parts) <= 4 else "…/" + "/".join(parts[-3:])


_fwd_restart = {}
INTERNAL_PORTS = {22, 53, 1053, 2947, 5901, 6080, 7681, 7682, 7890, 7892, 9090} | set(range(8765, 8771))


def parse_forward_list(v):
    out = {}
    for item in str(v or "").replace(" ", "").split(","):
        a, _, b = item.partition(":")
        if a.isdigit() and 0 < int(a) < 65536:
            out[int(a)] = int(b) if b.isdigit() and 0 < int(b) < 65536 else int(a)
    return out


# Dev sessions normally run Openbox without a panel. Attach the packaged
# desktop on demand, without restarting X, running a second window manager
# or changing HOME_DESKTOP (which would disable development services).
_DEV_DESKTOP = r"""
set -eu
cd "$HOME"
for i in $(seq 1 40); do
    if [ -S /tmp/.X11-unix/X1 ] && xrandr --current >/dev/null 2>&1; then break; fi
    sleep .1
done
xrandr --current >/dev/null 2>&1 || exit 20
exec 9>>/tmp/.easycc-desktop-start.lock
flock -w 5 9 || exit 21
panel() { pgrep -u "$(id -u)" -x tint2 >/dev/null; }
files() { pgrep -u "$(id -u)" -f '(^|/)pcmanfm --desktop( |$)' >/dev/null; }
launch() { setsid "$@" 9>&- </dev/null >/dev/null 2>&1 & }
if [ -x /usr/local/bin/cbox-desktop ] && command -v tint2 >/dev/null && command -v pcmanfm >/dev/null; then
    if ! panel; then
        launch /usr/local/bin/cbox-desktop
    elif ! files; then
        launch pcmanfm --desktop
    fi
    for i in $(seq 1 35); do
        if panel && files; then exit 0; fi
        sleep .1
    done
    panel && exit 22
fi
# Older images or an unwritable panel config must still offer a usable session.
command -v xterm >/dev/null || exit 23
if ! pgrep -u "$(id -u)" -x xterm >/dev/null; then
    launch xterm -fa monospace -fs 12 -e bash -l
    sleep .4
fi
pgrep -u "$(id -u)" -x xterm >/dev/null && exit 24
exit 23
"""


def prepare_dev_desktop(name):
    profile = read_json(os.path.join(inst_dir(name), "profile.json"), {})
    if not IS_WSL or profile.get("kind", "dev") != "dev":
        return {"ok": False, "message": "仅适用于 Windows 开发环境"}
    if FAKE:
        return {"ok": True}
    code, _ = rt_exec(name, ["runuser", "-u", "dev", "--", "env", "-i",
                             "HOME=/home/dev", "USER=dev", "DISPLAY=:1", "LANG=en_US.UTF-8",
                             "PATH=/usr/local/bin:/usr/bin:/bin", "bash", "-c", _DEV_DESKTOP], timeout=18)
    messages = {20: "图形服务尚未就绪，请稍后重新打开桌面",
                21: "桌面正在启动，请稍后再试",
                22: "已启动任务栏，桌面图标未就绪",
                24: "任务栏未启动，已打开终端"}
    return {"ok": code in (0, 22, 24), "message": "" if not code else
            messages.get(code, "无法启动桌面组件，请检查环境运行状态")}


# Older installed images only ship the desktop viewer. Keep the same noVNC
# endpoint for native clipboard integration, including in existing sessions.
_BROWSER_VIEW = """const browserView = q.get('view') === 'browser';
document.title = (name ? name + ' ' : '') + (browserView ? '浏览器' : '桌面');
if (browserView) {
  document.getElementById('msgT').textContent = '正在打开浏览器…';
  // Keep canvas focus from scrolling the clipped display back into view.
  const inset = key => Math.min(160, Math.max(0, parseInt(q.get(key), 10) || 0));
  const top = inset('frame'), bottom = inset('panel');
  Object.assign(document.getElementById('screen').style, {
    position: 'fixed', left: '0', top: -top + 'px', height: 'calc(100% + ' + (top + bottom) + 'px)'
  });
}"""

_PREPARE_VIEW = r"""
import os, sys, tempfile
from pathlib import Path
page = Path('/usr/share/novnc/easycc.html')
if page.is_symlink() or not page.is_file():
    sys.exit(25)
old = page.read_text()
if 'const browserView =' not in old:
    prefix = "document.title = (name ? name + ' ' : '') + "
    title = next((line for line in old.splitlines() if line.startswith(prefix)), None)
    if not title:
        sys.exit(25)
    new = old.replace(title, sys.argv[1], 1)
    for label in ('桌面', '浏览器'):
        new = new.replace(f'<title>{label}</title>', '<title>easyCC</title>')
        new = new.replace(f'正在打开{label}…</span>', '正在连接…</span>')
    with tempfile.NamedTemporaryFile('w', dir=page.parent, delete=False) as tmp:
        tmp.write(new)
        os.fchmod(tmp.fileno(), 0o644)
    os.replace(tmp.name, page)
"""

# Activate the selected browser on the shared display. The guest provides
# libX11 and Openbox but neither wmctrl nor xdotool is in released images.
_FOCUS_BROWSER = r"""
import ctypes as c, os, subprocess, sys, time
from functools import lru_cache

os.chdir(os.environ['HOME'])
engine = sys.argv[1]
classes = {b'google-chrome', b'google-chrome-stable', b'chromium'} if engine == 'chrome' else {b'firefox', b'firefox-esr'}
x = c.CDLL('libX11.so.6')
x.XOpenDisplay.restype = c.c_void_p
x.XDefaultRootWindow.restype = c.c_ulong
# Windows can disappear between listing and inspection.
ignore = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_void_p)(lambda *_: 0)
x.XSetErrorHandler(ignore)
for _ in range(40):
    display = c.c_void_p(x.XOpenDisplay(None))
    if display:
        break
    time.sleep(.1)
else:
    sys.exit(20)
root = x.XDefaultRootWindow(display)

@lru_cache(None)
def atom(key):
    return x.XInternAtom(display, key.encode(), 0)

def prop(window, key):
    kind, fmt, count, rest, data = c.c_ulong(), c.c_int(), c.c_ulong(), c.c_ulong(), c.c_void_p()
    x.XGetWindowProperty(display, window, atom(key), 0, 1024, 0, 0,
                         *map(c.byref, (kind, fmt, count, rest, data)))
    if not data:
        return []
    try:
        if fmt.value == 8:
            return c.string_at(data, count.value).lower().split(b'\0')
        if fmt.value == 32:
            return c.cast(data, c.POINTER(c.c_ulong))[:count.value]
        return []
    finally:
        x.XFree(data)

def find():
    for w in reversed(prop(root, '_NET_CLIENT_LIST_STACKING')):
        if classes.intersection(prop(w, 'WM_CLASS')) and atom('_NET_WM_WINDOW_TYPE_NORMAL') in prop(w, '_NET_WM_WINDOW_TYPE'):
            return w

def send(w, key, *values):
    # XClientMessageEvent, padded to sizeof(XEvent) on Linux.
    event = (c.c_long * 24)(33, 0, 1, display.value, w, atom(key), 32, *values)
    x.XSendEvent(display, root, 0, (1 << 19) | (1 << 20), c.byref(event))

started = False
begin = time.monotonic()
deadline = begin + 18
while time.monotonic() < deadline:
    w = find()
    if w:
        x.XMapRaised(display, w)
        send(w, '_NET_WM_STATE', 1, atom('_NET_WM_STATE_MAXIMIZED_VERT'), atom('_NET_WM_STATE_MAXIMIZED_HORZ'), 2)
        send(w, '_NET_ACTIVE_WINDOW', 2, 0)
        x.XFlush(display)
        for _ in range(20):
            time.sleep(.05)
            if prop(root, '_NET_ACTIVE_WINDOW') == [w]:
                area = prop(root, '_NET_WORKAREA')
                height = x.XDisplayHeight(display, 0)
                bottom = height - area[3] if len(area) >= 4 and area[1] == 0 else 0
                frame = prop(w, '_NET_FRAME_EXTENTS')
                top = frame[2] if len(frame) == 4 else 0
                print(bottom if 0 < bottom <= 160 else 0, top if 0 < top <= 80 else 0)
                sys.exit(0)
    elif not started:
        # A keeper or an open-link request may already be starting the app.
        process = 'chrome' if engine == 'chrome' else 'firefox(-bin)?'
        # Chrome may keep background processes after its last window closes.
        background = engine == 'chrome' and time.monotonic() - begin > 5
        if background or subprocess.call(['pgrep', '-u', str(os.getuid()), '-x', process], stdout=subprocess.DEVNULL):
            subprocess.Popen(['/usr/local/bin/cbox-browser'], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            started = True
    time.sleep(.15)
sys.exit(22)
"""


def prepare_browser(name):
    if FAKE:
        return {"ok": True, "panel": 0, "frame": 0}
    # Only the packaged viewer needs root. Run all display and browser
    # operations as dev, with the lock closed before launching Firefox.
    script = r"""
set -eu
python3 -I -B -c "$1" "$2" || exit 25
exec runuser -u dev -- env -i HOME=/home/dev USER=dev DISPLAY=:1 LANG=en_US.UTF-8 PATH=/usr/local/bin:/usr/bin:/bin \
    bash -c 'source /usr/local/lib/cbox/browser.sh
    engine=$(cbox_engine)
    test "$engine" = "$0" || exit 26
    exec flock -w 2 -E 21 -o /tmp/.easycc-browser-open.lock python3 -I -B -c "$1" "$engine"' "$0" "$3"
"""
    engine = configured_browser(name)
    code, out = rt_exec(name, ["bash", "-c", script, engine, _PREPARE_VIEW, _BROWSER_VIEW, _FOCUS_BROWSER], timeout=30)
    if code == 26:
        if engine == "chrome" and runtime() == "vm":
            return {"ok": False, "installChrome": True, "message": "当前环境尚未启用 Google Chrome"}
        return {"ok": False, "message": "环境尚未切换到所选浏览器，请检查镜像并重启环境"}
    if not code:
        dims = re.fullmatch(r"([0-9]{1,3}) ([0-9]{1,2})", out)
        return {"ok": True, "panel": int(dims[1]) if dims else 0, "frame": int(dims[2]) if dims else 0}
    messages = {20: "图形服务尚未就绪，请稍后再试", 21: "浏览器正在打开，请稍后再试",
                22: "未能激活浏览器窗口，请打开桌面检查浏览器状态", 25: "浏览器显示组件未就绪，请检查环境镜像"}
    return {"ok": False, "message": messages.get(code, "无法打开环境浏览器，请检查环境运行状态")}


def screen_sharing(name):
    """Offer the local VNC display to the Mac viewer for a single session."""
    if not IS_MAC or runtime() != "vm" or "easycc-" + name not in running_names()[0]:
        return {"ok": False, "message": "请先启动 Mac 虚拟机里的环境"}
    import select
    conf = read_env(os.path.join(inst_dir(name), "conf", "config.env"))
    ident = hashlib.sha256(name.encode()).hexdigest()[:16]
    address = os.path.join(VM_DIR, ident + "-tunnel")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.listen(1)
    listener.settimeout(60)

    def serve():
        try:
            with listener:
                front, _ = listener.accept()
            with front, socket.socket(socket.AF_UNIX) as back:
                back.settimeout(8)
                back.connect(address)
                back.sendall((conf["ADMIN_TOKEN"] + " DESKTOP\n").encode())
                if _recv_exact(back, 3) != b"OK\n":
                    return
                back.settimeout(None)
                while True:
                    for src in select.select([front, back], [], [])[0]:
                        data = src.recv(131072)
                        if not data:
                            return
                        (back if src is front else front).sendall(data)
        except (OSError, KeyError):
            return

    threading.Thread(target=serve, daemon=True).start()
    result = subprocess.run(["/usr/bin/open", "-b", "com.apple.ScreenSharing", "vnc://127.0.0.1:%d" % port], timeout=10)
    if result.returncode:
        listener.close()
        return {"ok": False, "message": "无法启动屏幕共享，请点显示器图标"}
    return {"ok": True, "password": conf["VNC_PASSWORD"]}


# LAN permissions live on the host. They are never part of an exported
# workspace, guest config, proxy subscription or clone.
_LAN_NETS = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
_LAN_VIRTUAL = ipaddress.IPv4Network("192.168.127.0/24")
_lan_status = {}
_lan_tasks = {}


def _lan_ip(value):
    try:
        ip = ipaddress.IPv4Address(str(value))
        return str(ip) if any(ip in net for net in _LAN_NETS) and ip not in _LAN_VIRTUAL else ""
    except ValueError:
        return ""


def lan_policy(data):
    if not isinstance(data, dict):
        raise ValueError("局域网设置无效")
    ips = data.get("ips", [])
    if isinstance(ips, str):
        ips = re.split(r"[，,、;；\s]+", ips.strip())
    if not isinstance(ips, list) or any(not isinstance(ip, str) for ip in ips):
        raise ValueError("请填写内网 IPv4 地址")
    peers = list(dict.fromkeys(ip.strip() for ip in ips if ip.strip()))
    if len(peers) > 64:
        raise ValueError("每个环境最多允许 64 个内网 IP")
    if any(not _lan_ip(ip) for ip in peers):
        raise ValueError("只允许填写单个私有 IPv4 地址，不支持公网、网段、域名或虚拟网卡地址")
    inbound = data.get("inbound") is True
    outbound = data.get("outbound") is True
    if (inbound or outbound) and not peers:
        raise ValueError("开启局域网访问前，请先填写设备 IP 白名单")
    return {"inbound": inbound, "outbound": outbound, "ips": peers}


def lan_read(name):
    try:
        return lan_policy(read_json(os.path.join(inst_dir(name), "lan.json"), {}))
    except ValueError:
        return lan_policy({})


def lan_save(name, policy):
    value = lan_policy(policy)
    if value == lan_read(name):
        return
    write_json(os.path.join(inst_dir(name), "lan.json"), value)
    _stop_phone(name)
    _stop_lan(name)


def _stop_lan(name):
    # Revoke running connections without waiting for Docker's status poll.
    task = _lan_tasks.pop(name, None)
    if task and not task.done():
        try:
            task.get_loop().call_soon_threadsafe(task.cancel)
        except RuntimeError:
            pass


# An ephemeral guest worker only handles explicit private IPv4 destinations.
# The local control pipe carries connection IDs, never data or proxy credentials.
# The host rechecks each destination before connecting. All traffic uses the
# existing authenticated guest service tunnel. No changes to the default route.
_LAN_GUEST = r"""
import asyncio, fcntl, json, os, secrets, socket, struct, subprocess, sys
from pathlib import Path
run = Path('/run/cbox')
peers = set(sys.argv[1:])
pending = {}
chain = 'ECC_LAN_TCP'
lock = open('/run/cbox/lan.lock', 'a')
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

def ipt(*args, check=True):
    return subprocess.run(['iptables','-w','2','-t','nat',*args], check=check,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)

jump = ['OUTPUT','-p','tcp','-m','owner','--uid-owner','dev','-j',chain]
def cleanup():
    if not peers: return
    ipt('-D',*jump,check=False)
    ipt('-F',chain,check=False)
    ipt('-X',chain,check=False)

def ready(check_firewall=False):
    try:
        return ((run/'state').read_text().strip() == 'running' and not (run/'paused').exists()
                and json.loads((run/'gate.json').read_text()).get('open') is True
                and (not check_firewall or subprocess.check_output(
                    ['iptables','-w','1','-S','CBOX_GATE'],timeout=2).strip() == b'-N CBOX_GATE'))
    except (OSError, ValueError, subprocess.SubprocessError):
        return False

async def copy(r,w):
    try:
        while True:
            b = await r.read(65536)
            if not b: break
            w.write(b)
            await w.drain()
    finally:
        w.close()

async def handle(r,w):
    try:
        if not ready(): return
        raw = w.get_extra_info('socket').getsockopt(socket.SOL_IP, 80, 16)  # SO_ORIGINAL_DST
        ip, port = socket.inet_ntoa(raw[4:8]), struct.unpack('!H',raw[2:4])[0]
        if ip == '127.0.0.1':
            key = (await asyncio.wait_for(r.readexactly(32), 5)).decode('ascii')
            waiter = pending.pop(key,None)
            if waiter is None or waiter.done(): return
            waiter.set_result((r,w))
            w = None
        elif ip in peers and port != 53 and len(pending) < 64:
            key = secrets.token_hex(16)
            waiter = pending[key] = asyncio.get_running_loop().create_future()
            try:
                print('OPEN',key,ip,port,flush=True)
                other, dest = await asyncio.wait_for(waiter, 10)
                await asyncio.gather(copy(r,dest), copy(other,w))
            finally:
                pending.pop(key,None)
    except (OSError,ValueError,asyncio.IncompleteReadError,asyncio.TimeoutError):
        pass
    finally:
        if w is not None: w.close()

async def main():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_reader(0, stop.set)
    server = None
    try:
        cleanup()
        while not stop.is_set():
            if not ready(True):
                if server is not None: return
                print('PAUSED',flush=True)
            else:
                if server is None:
                    server = await asyncio.start_server(handle,'127.0.0.1',0)
                    port = str(server.sockets[0].getsockname()[1])
                    if peers:
                        ipt('-N',chain)
                        for ip in peers:
                            ipt('-A',chain,'-p','tcp','-d',ip,'!','--dport','53','-j','REDIRECT','--to-ports',port)
                        ipt('-A',*jump)
                print('READY',port,flush=True)
            try: await asyncio.wait_for(stop.wait(),1)
            except asyncio.TimeoutError: pass
    finally:
        if server: server.close()
        cleanup()
asyncio.run(main())
"""


def _lan_tunnel_path(name):
    if runtime() == "vm":
        return os.path.join(VM_DIR, hashlib.sha256(name.encode()).hexdigest()[:16] + "-tunnel")
    if IS_WSL:
        return "/run/easycc/" + name + "/tunnel.sock"
    return os.path.join(inst_dir(name), "sock", "tunnel.sock")


async def _lan_tunnel(path, token, port):
    r, w = await asyncio.wait_for(asyncio.open_unix_connection(path), 4)
    try:
        w.write(("%s CONNECT %d\n" % (token, port)).encode())
        await w.drain()
        if await asyncio.wait_for(r.readline(), 5) != b"OK\n":
            raise ConnectionError()
        return r, w
    except BaseException:
        w.close()
        raise


async def _lan_pipe(r, w):
    try:
        while True:
            data = await r.read(65536)
            if not data:
                return
            w.write(data)
            await w.drain()
    finally:
        w.close()


# WSL's NAT address is usually unreachable from the physical LAN. Bind only
# specific Windows LAN addresses and pass approved clients to a private, mutual
# handshake on WSL localhost. Do not add Windows firewall or portproxy rules.
_LAN_PS = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
_LAN_WIN_LISTEN = r"""
$ErrorActionPreference = 'Stop'
$inputPipe = [IO.StreamReader]::new([Console]::OpenStandardInput())
$cfg = $inputPipe.ReadLine() | ConvertFrom-Json
$stop = $inputPipe.ReadLineAsync()
$listeners = @()
$streams = [Collections.ArrayList]::new()
$failed = 0
foreach ($nic in [Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
  if ($nic.OperationalStatus -ne 'Up' -or $nic.NetworkInterfaceType -notin @('Wireless80211','Ethernet') -or
      $nic.Description -match 'Hyper-V|Virtual|VPN|Tunnel|TAP|WireGuard|Loopback') { continue }
  foreach ($ua in $nic.GetIPProperties().UnicastAddresses) {
    $ip = $ua.Address.ToString()
    if ($ip -notmatch '^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.)' -or $ip -match '^192\.168\.127\.') { continue }
    foreach ($mapping in $cfg.ports) {
      try {
        $s = [Net.Sockets.TcpListener]::new($ua.Address,[int]$mapping.hostPort)
        $s.Start(32)
        $listeners += @{socket=$s;port=$mapping.port;address=($ip + ':' + $mapping.hostPort)}
      } catch { $failed++ }
    }
  }
}
$bound = @($listeners | ForEach-Object { @{port=$_.port;address=$_.address} })
[Console]::WriteLine((@{bound=$bound;failed=$failed} | ConvertTo-Json -Compress -Depth 4))
while (!$stop.IsCompleted) {
  foreach ($entry in $listeners) {
    if (!$entry.socket.Pending()) { continue }
    $client = $entry.socket.AcceptTcpClient()
    $peer = $client.Client.RemoteEndPoint.Address.ToString()
    if ($peer -notin $cfg.ips -or $streams.Count -ge 64) { $client.Dispose();continue }
    $local = [Net.Sockets.TcpClient]::new()
    try {
      if (!$local.ConnectAsync('127.0.0.1',[int]$cfg.callback).Wait(2000)) { throw 'timeout' }
      $back = $local.GetStream()
      $back.ReadTimeout = 2000
      $reader = [IO.StreamReader]::new($back)
      if ($reader.ReadLine() -cne $cfg.challenge) { throw 'not easyCC' }
      $head = [Text.Encoding]::ASCII.GetBytes($cfg.secret + ' ' + $peer + ' ' + $entry.port + [char]10)
      $back.Write($head,0,$head.Length)
      $front = $client.GetStream()
      [void]$streams.Add(@{a=$client;b=$local;rx=$back.CopyToAsync($front);tx=$front.CopyToAsync($back)})
    } catch { $client.Dispose();$local.Dispose() }
  }
  for ($i=$streams.Count-1;$i -ge 0;$i--) {
    $pair=$streams[$i]
    if ($pair.rx.IsCompleted -or $pair.tx.IsCompleted) {
      $pair.a.Dispose();$pair.b.Dispose();$streams.RemoveAt($i)
    }
  }
  [Threading.Thread]::Sleep(25)
}
"""


class LanSession:
    def __init__(self, name, policy, token, ports, addresses):
        self.name, self.policy, self.token = name, policy, token
        self.path = _lan_tunnel_path(name)
        self.ports, self.addresses = ports, addresses
        self.tasks, self.servers = set(), []
        self.windows = None
        self.ready = False
        self.state = {"message": "正在检查联网状态", "addresses": {}}

    def allowed(self, ip, direction):
        return self.ready and self.policy[direction] and ip in self.policy["ips"] and bool(_lan_ip(ip))

    def incoming(self, r, w, port):
        peer = w.get_extra_info("peername")
        if not peer or not self.allowed(peer[0], "inbound") or port not in self.ports or port in INTERNAL_PORTS or len(self.tasks) >= 64:
            w.close()
            return
        self.spawn(self.bridge(port, r, w))

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def bridge(self, port, r=None, w=None, dest=None):
        guest = None
        try:
            if dest:
                key, ip, target = dest
                if not self.allowed(ip, "outbound") or not 0 < target <= 65535 or target == 53:
                    return
                r, w = await asyncio.wait_for(asyncio.open_connection(ip, target, family=socket.AF_INET), 5)
            source, guest = await _lan_tunnel(self.path, self.token, port)
            if dest:
                guest.write(key.encode("ascii"))
                await guest.drain()
            await asyncio.gather(_lan_pipe(r, guest), _lan_pipe(source, w))
        except (OSError, asyncio.TimeoutError, ValueError):
            pass
        finally:
            if guest:
                guest.close()
            if w:
                w.close()

    async def listen_windows(self):
        challenge, secret = secrets.token_hex(24), secrets.token_hex(24)

        async def verify(r, w):
            try:
                w.write((challenge + "\n").encode())
                await w.drain()
                proof, peer, dest = (await asyncio.wait_for(r.readline(), 3)).decode("ascii").split()
                port = int(dest)
                if (hmac.compare_digest(proof, secret) and self.allowed(peer, "inbound")
                        and port in self.ports and port not in INTERNAL_PORTS):
                    await self.bridge(port, r, w)
            except (OSError, ValueError, asyncio.TimeoutError):
                pass
            finally:
                w.close()

        def accept(r, w):
            if self.ready and len(self.tasks) < 64:
                self.spawn(verify(r, w))
            else:
                w.close()

        server = await asyncio.start_server(accept, "127.0.0.1", 0, limit=512)
        self.servers.append(server)
        config = {"challenge": challenge, "secret": secret, "callback": server.sockets[0].getsockname()[1],
                  "ips": self.policy["ips"], "ports": [{"port": k, "hostPort": v} for k,v in self.ports.items()]}
        self.windows = await asyncio.create_subprocess_exec(
            _LAN_PS, "-NoProfile", "-NonInteractive", "-Command", _LAN_WIN_LISTEN,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.windows.stdin.write(json.dumps(config).encode() + b"\n")
        await self.windows.stdin.drain()
        result = json.loads(await asyncio.wait_for(self.windows.stdout.readline(), 10))
        urls = {}
        for item in result["bound"]:
            urls.setdefault(str(item["port"]), []).append(item["address"])
        msg = "白名单已生效" if urls else "未找到可监听的 Windows 局域网网卡"
        if result["failed"]:
            msg = "部分 Windows 端口无法监听，请检查端口占用"
        self.state.update(message=msg, addresses=urls)

    async def listen(self):
        if IS_WSL and self.ports and self.policy["inbound"]:
            try:
                await self.listen_windows()
            except (OSError, ValueError, asyncio.TimeoutError):
                self.state.update(message="Windows 局域网监听未启动，请检查 WSL 本机端口转发")
            return
        urls, failures = {}, []
        if self.policy["inbound"]:
            for port, host in self.ports.items():
                for ip in self.addresses:
                    if not _lan_ip(ip):
                        continue
                    try:
                        server = await asyncio.start_server(lambda r,w,p=port: self.incoming(r,w,p), ip, host, family=socket.AF_INET)
                    except OSError:
                        failures.append("%s:%d" % (ip, host))
                    else:
                        self.servers.append(server)
                        urls.setdefault(str(port), []).append("%s:%d" % (ip, host))
        msg = "白名单已生效"
        if self.policy["inbound"]:
            if not self.ports:
                msg = "请在「端口」中手动添加要共享的服务"
            elif not self.addresses:
                msg = "未找到可绑定的内网 IPv4 地址"
            elif failures:
                msg = "无法监听 " + "、".join(failures)
        self.state.update(message=msg, addresses=urls)

    async def run(self):
        peers = self.policy["ips"] if self.policy["outbound"] else []
        proc = await asyncio.create_subprocess_exec(rt_bin(), "exec", "-i", "easycc-" + self.name,
            "python3", "-I", "-B", "-c", _LAN_GUEST, *peers, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            while True:
                line = (await asyncio.wait_for(proc.stdout.readline(), 8)).decode("ascii").strip()
                if line == "PAUSED" and not self.ready:
                    self.state.update(message="联网检查未通过，局域网已暂停")
                elif re.fullmatch(r"READY [0-9]{1,5}", line):
                    if self.windows and self.windows.returncode is not None:
                        self.state.update(message="Windows 局域网监听已退出，请检查 WSL 互操作", addresses={})
                    if not self.ready:
                        control = int(line.split()[1])
                        self.ready = True
                        await self.listen()
                elif self.ready and re.fullmatch(r"OPEN [0-9a-f]{32} [0-9.]{7,15} [0-9]{1,5}", line):
                    _, key, ip, port = line.split()
                    if len(self.tasks) < 64:
                        self.spawn(self.bridge(control, dest=(key, ip, int(port))))
                else:
                    return
        finally:
            self.ready = False
            for server in self.servers:
                server.close()
            for task in list(self.tasks):
                task.cancel()
            self.state.update(message="局域网已暂停，等待重新连接", addresses={})
            proc.stdin.close()
            if self.windows:
                self.windows.stdin.close()
                if self.windows.returncode is None:
                    try:
                        await asyncio.wait_for(self.windows.wait(), 2)
                    except asyncio.TimeoutError:
                        self.windows.kill()
                        await self.windows.wait()
            try:
                await asyncio.wait_for(proc.wait(), 4)
            except asyncio.TimeoutError:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()


def _lan_settings(name):
    policy = lan_read(name)
    if not (policy["inbound"] or policy["outbound"]):
        return None
    conf = read_env(os.path.join(inst_dir(name), "conf", "config.env"))
    if conf.get("PROXY_URL", "offline") in ("offline", "") or not conf.get("ADMIN_TOKEN"):
        return None
    manual = parse_forward_list(conf.get("FORWARD_PORTS", "")) if policy["inbound"] else {}
    ports = {p: h for p, h in manual.items() if p not in INTERNAL_PORTS and h not in INTERNAL_PORTS}
    return policy, conf["ADMIN_TOKEN"], ports


async def _lan_loop():
    sessions = {}
    addresses, next_check = (), 0
    try:
        while not updates.RELOADING:
            try:
                configs = {n: _lan_settings(n) for n in env_names() if NAME_RE.fullmatch(n)}
                configs = {n: c for n,c in configs.items() if c}
                if configs:
                    running, err = await asyncio.to_thread(running_names)
                    configs = {n: c for n, c in configs.items() if not err and "easycc-" + n in running
                               and (active_job(n) or {}).get("kind") not in ("stop", "sleep", "restart", "rm")}
                if not IS_WSL and any(c[2] for c in configs.values()) and time.monotonic() >= next_check:
                    ips = await asyncio.to_thread(lan_ips)
                    addresses = tuple(sorted({_lan_ip(row["ip"]) for row in ips
                                              if not row["iface"].startswith("bridge")} - {""}))
                    next_check = time.monotonic() + 5
            except (OSError, ValueError, subprocess.SubprocessError):
                configs = {}
            for name, (spec, task) in list(sessions.items()):
                if task.done() or name not in configs or spec != (*configs[name], addresses if configs[name][2] else ()):
                    if _lan_tasks.get(name) is task:
                        task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    del sessions[name]
                    _lan_tasks.pop(name, None)
                    _lan_status.pop(name, None)
            for name, config in configs.items():
                if name not in sessions:
                    if config != _lan_settings(name):
                        continue
                    spec = (*config, addresses if config[2] else ())
                    session = LanSession(name, *spec)
                    _lan_status[name] = session.state
                    _lan_tasks[name] = asyncio.create_task(session.run())
                    sessions[name] = spec, _lan_tasks[name]
            await asyncio.sleep(1)
    finally:
        for _, task in sessions.values():
            task.cancel()
        await asyncio.gather(*(t for _, t in sessions.values()), return_exceptions=True)
        _lan_tasks.clear()
        _lan_status.clear()


def ports_info(name):
    """「端口」面板：已转发的（含没服务在监听的）+ 环境里检测到但没转发的"""
    d = inst_dir(name)
    conf = read_env(os.path.join(d, "conf", "config.env"))
    manual = parse_forward_list(conf.get("FORWARD_PORTS", ""))
    running = ("easycc-" + name) in running_names()[0]
    if FAKE:
        st = {"ok": True, "error": "", "at": time.time(), "ports": [], "detected": [{"port": 5173, "proc": "vite"}, {"port": 9229, "proc": "node"}]}
        for ep, hp in sorted(manual.items()):
            st["ports"].append({"env": ep, "host": hp if hp != 3000 else 3001, "wantHost": hp, "proc": "node" if ep == 3000 else "",
                                "listening": ep == 3000, "manual": True})
    else:
        st = read_json(os.path.join(d, "ports.json"), {}) or {}
        if running and time.time() - st.get("at", 0) > 20:
            forwarded_ports(name, running)   # 转发进程不在了：拉起来
    return {"running": running, "auto": conf.get("FORWARD_LOCALHOST", "0") == "1", "ok": st.get("ok", False), "error": st.get("error", ""),
            "ports": st.get("ports") or [{"env": ep, "host": None, "wantHost": hp, "proc": "", "listening": False, "manual": True}
                                         for ep, hp in sorted(manual.items())],
            "lan": lan_read(name), "lanStatus": _lan_status.get(name, {}),
            "detected": st.get("detected", [])}


def ports_change(name, b):
    d = inst_dir(name)
    conf_path = os.path.join(d, "conf", "config.env")
    manual = parse_forward_list(read_env(conf_path).get("FORWARD_PORTS", ""))
    try:
        port = int(b.get("port") or 0)
        host = int(b.get("hostPort") or 0) or port
    except (TypeError, ValueError):
        return {"ok": False, "message": "端口要填数字"}
    if not 0 < port < 65536 or not 0 < host < 65536:
        return {"ok": False, "message": "端口要在 1–65535 之间"}
    if b.get("action") == "add":
        if port in INTERNAL_PORTS:
            return {"ok": False, "message": "%d 是环境内部用的端口（代理、远程桌面、后台、Kiteline 等），不能转发" % port}
        manual[port] = host
        msg = "已添加：环境 %d → 电脑 localhost:%d（几秒内生效，被占用会顺延）" % (port, host)
    elif b.get("action") == "remove":
        manual.pop(port, None)
        msg = "已停止转发 %d" % port
    else:
        return {"ok": False, "message": "未知操作"}
    update_env(conf_path, {"FORWARD_PORTS": ",".join(("%d" % e) if h == e else ("%d:%d" % (e, h)) for e, h in sorted(manual.items()))})
    if lan_read(name)["inbound"]:
        _stop_lan(name)
    return {"ok": True, "message": msg}


def forwarded_ports(name, running):
    """环境里转到电脑 localhost 的端口；运行中但转发进程不在了（App 重开、电脑睡眠后）就重新拉起"""
    st = read_json(os.path.join(inst_dir(name), "ports.json"), None)
    alive = bool(st) and time.time() - st.get("at", 0) < 20
    if running and not alive and not FAKE and not active_job(name) and time.time() - _fwd_restart.get(name, 0) > 30:
        _fwd_restart[name] = time.time()
        subprocess.Popen(["bash", CLI, "portfwd", name], env=cli_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    if FAKE and running:
        return [p for p in ports_info(name)["ports"]]
    return (st or {}).get("ports", []) if alive else []


def list_envs():
    names, err = running_names()
    envs = [env_info(n, ("easycc-" + n) in names) for n in env_names()]
    rt = "演示模式" if FAKE else runtime()
    return {"envs": envs, "usage": usage_info(envs), "runtime": rt, "runtimeError": err,
            "vmStopped": _vm_stopped_reason() if rt == "vm" else "",
            "groups": sorted({read_json(os.path.join(inst_dir(n), "profile.json"), {}).get("group", "") for n in env_names()} - {""})}


# ---------------- 环境浏览器的标签页数 ----------------
# 环境的 home 目录挂在电脑上，直接读 Firefox 的会话文件（mozlz4 = 魔数 + LZ4 块），不用进容器
_tabs_cache = {}


def _lz4_block(src, size):
    dst = bytearray()
    i, n = 0, len(src)
    while i < n:
        tok = src[i]
        i += 1
        lit = tok >> 4
        if lit == 15:
            while True:
                b = src[i]
                i += 1
                lit += b
                if b != 255:
                    break
        dst += src[i:i + lit]
        i += lit
        if i >= n:
            break
        off = src[i] | (src[i + 1] << 8)
        i += 2
        ml = tok & 15
        if ml == 15:
            while True:
                b = src[i]
                i += 1
                ml += b
                if b != 255:
                    break
        ml += 4
        start = len(dst) - off
        if off >= ml:
            dst += dst[start:start + ml]
        else:
            for k in range(ml):
                dst.append(dst[start + k])
        if len(dst) > size:
            break
    return bytes(dst)


def browser_tabs(name):
    """环境浏览器里开着的标签页数（下次打开会恢复的那些）；读不到返回 None"""
    import glob
    home = os.path.join(inst_dir(name), "home")
    files = []
    for base in (".config/mozilla/firefox", ".mozilla/firefox"):
        for sub in ("sessionstore-backups/recovery.jsonlz4", "sessionstore.jsonlz4"):
            files += glob.glob(os.path.join(home, base, "*", sub))
    if not files:
        return None
    f = max(files, key=lambda x: os.path.getmtime(x))
    mt = os.path.getmtime(f)
    c = _tabs_cache.get(name)
    if c and c[0] == f and c[1] == mt:
        return c[2]
    try:
        raw = open(f, "rb").read()
        if raw[:8] != b"mozLz40\0":
            return None
        size = int.from_bytes(raw[8:12], "little")
        data = json.loads(_lz4_block(raw[12:], size)[:size])
        n = sum(len(w.get("tabs") or []) for w in data.get("windows") or [])
    except (OSError, ValueError, IndexError, KeyError):
        return None
    _tabs_cache[name] = (f, mt, n)
    return n


# ---------------- 云端账号 ----------------
CLOUD = None


def cloud():
    global CLOUD
    if CLOUD is None:
        CLOUD = cbox_cloud.Cloud(BASE, VERSION)
    return CLOUD


def cloud_info():
    c = cloud()
    st = c.state()
    return {"url": c.url(), "loggedIn": c.logged_in(), "email": st.get("email", ""), "user": st.get("user") if c.logged_in() else None,
            "deviceId": st.get("deviceId", ""), "reportedAt": st.get("reportedAt", 0), "defaultURL": cbox_cloud.DEFAULT_URL}


def cloud_call(fn, *a):
    try:
        r = fn(*a)
        return dict(r, ok=True) if isinstance(r, dict) else {"ok": True, "data": r}
    except cbox_cloud.CloudError as e:
        return {"ok": False, "message": str(e), "status": e.status, "data": e.data}


def cloud_envs():
    r = cloud_call(cloud().list_envs)
    if not r.get("ok"):
        return r
    local = {}
    for n in env_names():
        prof = read_json(os.path.join(inst_dir(n), "profile.json"), {})
        k = prof.get("cloudName") or n
        cur = {"name": n, "version": prof.get("cloudVersion", 0), "syncedAt": prof.get("cloudSyncedAt", 0)}
        if k not in local or cur["version"] > local[k]["version"]:
            local[k] = cur
    for e in r["envs"]:
        e["local"] = local.get(e["name"])
    return r


def env_cloud_meta(info):
    ex = info.get("exit") or {}
    return {"kind": info["kind"], "group": info["group"], "note": info["note"], "exitIP": ex.get("ip", ""), "country": ex.get("country", ""),
            "location": ex.get("location", ""), "proxyType": info["proxy"]["type"], "proxyHost": info["proxy"]["host"],
            "cpus": info["cpus"], "memory": info["memory"], "device": cbox_cloud.computer_name()}


def _cloud_push(job):
    name, force = job["env"], job["arg"] == "force"
    c = cloud()
    if not c.logged_in():
        _emit(job, "还没登录 easyCC 账号")
        return 1
    info = env_info(name)
    conf = read_env(os.path.join(inst_dir(name), "conf", "config.env"))
    prof = read_json(os.path.join(inst_dir(name), "profile.json"), {})
    cname = prof.get("cloudName") or name
    if info["status"] == "running":
        _emit(job, "▸ 环境正在运行：浏览器正在写的数据可能不完整（最好停止后再同步）")
    _emit(job, "▸ 打包环境（配置、浏览器登录状态、agent 登录）")
    fd, tmp = tempfile.mkstemp(prefix="easycc-push-", suffix=".cbox")
    os.close(fd)
    try:
        r = cbox_transfer.export_env(info, conf, os.path.join(inst_dir(name), "home"), tmp, with_login=True, with_password=True)
        _emit(job, "  %d 个文件，压缩后 %s" % (r["files"], _mb(r["archive"])))
        _emit(job, "▸ 上传到云端 %s" % c.url())
        try:
            res = c.upload(cname, tmp, env_cloud_meta(info), None if force else (prof.get("cloudVersion") or None))
        except cbox_cloud.CloudError as e:
            if e.status == 409:
                cur = (e.data or {}).get("current") or {}
                _emit(job, "✗ 云端有别的电脑刚同步的新版本 v%s（%s），为避免覆盖已停止。要覆盖请在菜单里选「强制同步」，或先从云端恢复。" % (
                    cur.get("version", "?"), (cur.get("meta") or {}).get("device", "")))
            else:
                _emit(job, "✗ %s" % e)
            return 1
        env = res["env"]
        save_profile(name, {"cloudName": cname, "cloudVersion": env["version"], "cloudSyncedAt": int(time.time())})
        _emit(job, "✓ 已同步到云端：%s v%d%s" % (cname, env["version"], "（内容没变）" if res.get("unchanged") else ""))
        threading.Thread(target=cloud_report, daemon=True).start()
        return 0
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def cloud_fetch(cname):
    """从云端下载环境包，返回和「导入」一样的预览信息（前端用同一个导入窗口确认名称、项目目录）"""
    try:
        path, ver = cloud().download(cname)
    except cbox_cloud.CloudError as e:
        return {"ok": False, "message": str(e)}
    r = import_inspect(path)
    if r.get("ok"):
        r.update(cloudName=cname, cloudVersion=ver)
        _imports[r["tmp"]] = _imports[r["tmp"]][:2] + (time.time() + 1800,)
        _cloud_pending[r["tmp"]] = (cname, ver)
    return r


_cloud_pending = {}


def cloud_report():
    c = cloud()
    if not c.logged_in():
        return {"ok": False}
    o, v = cbox_cloud.os_info()
    try:
        du = shutil.disk_usage(BASE).free
    except OSError:
        du = 0
    dev = {"name": cbox_cloud.computer_name(), "os": o, "osVersion": v, "arch": platform.machine(), "version": VERSION,
           "runtime": "演示模式" if FAKE else runtime(), "cpus": os.cpu_count(), "memory": _host_mem(), "diskFree": du}
    envs = []
    data = list_envs()
    for e in data["envs"]:
        u = e.get("usage") or {}
        ex = e.get("exit") or {}
        prof = read_json(os.path.join(inst_dir(e["name"]), "profile.json"), {})
        envs.append({"name": e["name"], "kind": e["kind"], "group": e["group"], "note": e["note"], "status": e["status"],
                     "exitIP": ex.get("ip", ""), "country": ex.get("country", ""), "location": ex.get("location", ""),
                     "proxyType": e["proxy"]["type"], "proxyHost": e["proxy"]["host"], "projectName": os.path.basename(e["path"].rstrip("/")),
                     "cpus": e["cpus"], "memory": e["memory"], "agents": cbox_cloud.installed_agents(os.path.join(inst_dir(e["name"]), "home")),
                     "tabs": e.get("tabs"), "forwards": len(e.get("forwards") or []), "hostAccess": e["hostAccess"],
                     "createdAt": e["createdAt"], "lastOpened": e["lastOpened"], "cpu": u.get("cpu"), "memUsed": u.get("mem"), "disk": u.get("disk"),
                     "cloudVersion": prof.get("cloudVersion", 0)})
    try:
        return dict(c.report(dev, envs), ok=True)
    except cbox_cloud.CloudError as e:
        return {"ok": False, "message": str(e)}


# 匿名使用统计：不登录也上报装机量和用量概况，开源项目靠它知道有多少人在用、哪些功能常用。
# 只发一个随机设备号（和电脑、账号都没关联）+ 系统和资源概况；不发环境名、备注、项目、代理地址、出口 IP。设置里可关。
TELEMETRY_ENV_KEYS = ("kind", "status", "country", "proxyType", "cpus", "memory", "agents", "tabs", "createdAt", "lastOpened", "cpu", "memUsed", "disk")


def device_id():
    p = os.path.join(BASE, "device.json")
    d = read_json(p, {})
    if not re.match(r"^[0-9a-f]{32}$", str(d.get("id", ""))):
        d = {"id": secrets.token_hex(16), "createdAt": int(time.time())}
        write_json(p, d)
    return d["id"]


def telemetry_report():
    if FAKE or settings().get("telemetry", True) is False:
        return {"ok": False}
    did = device_id()
    o, v = cbox_cloud.os_info()
    dev = {"os": o, "osVersion": v, "arch": platform.machine(), "version": VERSION, "runtime": runtime(),
           "cpus": os.cpu_count(), "memory": _host_mem(), "lang": (os.environ.get("LANG") or "")[:20]}
    envs = []
    for e in list_envs()["envs"]:
        u = e.get("usage") or {}
        row = {"id": hashlib.sha256((did + e["name"]).encode()).hexdigest()[:16], "kind": e["kind"], "status": e["status"],
               "country": (e.get("exit") or {}).get("country", ""), "proxyType": e["proxy"]["type"], "cpus": e["cpus"], "memory": e["memory"],
               "agents": cbox_cloud.installed_agents(os.path.join(inst_dir(e["name"]), "home")), "tabs": e.get("tabs"),
               "createdAt": e["createdAt"], "lastOpened": e["lastOpened"], "cpu": u.get("cpu"), "memUsed": u.get("mem"), "disk": u.get("disk")}
        envs.append({k: row[k] for k in ("id",) + TELEMETRY_ENV_KEYS})
    try:
        return dict(cloud().call("POST", "/v1/telemetry", {"deviceId": did, "device": dev, "envs": envs}, timeout=20), ok=True)
    except cbox_cloud.CloudError as e:
        return {"ok": False, "message": str(e)}


def _cloud_loop():
    time.sleep(20)
    while True:
        for f in (cloud_report, telemetry_report):
            try:
                f()
            except Exception:  # noqa: BLE001  上报失败不影响客户端
                pass
        time.sleep(600)


# ---------------- agent 安装加速 ----------------
# ---------------- Kiteline（经环境后台接口） ----------------
_kl_cache = {}


def env_admin(name, path, post=False, timeout=15):
    """调环境后台（容器里的 admin.py）的接口"""
    import urllib.request
    meta = read_env(os.path.join(inst_dir(name), "meta.env"))
    conf = read_env(os.path.join(inst_dir(name), "conf", "config.env"))
    req = urllib.request.Request("http://127.0.0.1:%s%s" % (meta.get("ADMIN_PORT"), path), data=b"{}" if post else None,
                                 headers={"Cookie": "cbox_admin=" + conf.get("ADMIN_TOKEN", ""), "X-CBox": "1", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def kiteline_info(name, renew=False):
    if FAKE:
        return {"installed": True, "running": True, "code": "382915", "expiry": int(time.time()) + 300, "qr": "", "devices": [{"name": "iPhone", "online": True}], "version": "demo", "sessions": 1}
    try:
        k = env_admin(name, "/api/kiteline/renew" if renew else "/api/kiteline", post=renew)
    except Exception as e:  # noqa: BLE001
        return {"installed": False, "reason": "环境后台连不上：%s" % e}
    devs = k.get("devices") or []
    _kl_cache[name] = {"devices": len(devs), "online": sum(1 for d in devs if d.get("online")), "installed": k.get("installed", False), "at": time.time()}
    return k


_gate_cache = {}


def gate_info(name):
    """环境的联网闸门：放行 / 关闭（原因）/ 暂停；列表里显示"""
    try:
        g = env_admin(name, "/api/gate")
    except Exception:  # noqa: BLE001
        return None
    bad = next((c for c in g.get("checks") or [] if c.get("state") not in ("passed", "warning")), None)
    _gate_cache[name] = {"open": bool(g.get("open")), "paused": bool(g.get("paused")), "reason": g.get("reason", ""),
                         "title": bad.get("title", "") if bad else "", "nextIn": g.get("nextIn"), "at": time.time()}
    return _gate_cache[name]


def _kl_loop():
    time.sleep(15)
    while True:
        try:
            names, _ = running_names()
            for n in env_names():
                if ("easycc-" + n) in names and time.time() - _kl_cache.get(n, {}).get("at", 0) > 50:
                    kiteline_info(n)
                if ("easycc-" + n) in names and time.time() - _gate_cache.get(n, {}).get("at", 0) > 25:
                    gate_info(n)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(20)


# ---------------- 资源占用 ----------------
# 后台线程采集：CPU / 内存每 5 秒（容器运行时的 stats），硬盘每 60 秒（du）。只在客户端界面开着时采集。
_usage = {"stats": {}, "disk": {}, "diskAt": 0, "wanted": 0, "started": False}
_usage_lock = threading.Lock()
_SIZE_UNITS = {"b": 1, "kb": 1e3, "kib": 1024, "mb": 1e6, "mib": 1 << 20, "gb": 1e9, "gib": 1 << 30, "tb": 1e12, "tib": 1 << 40}


def _parse_size(s):
    m = re.match(r"^\s*([\d.]+)\s*([A-Za-z]*)", str(s or ""))
    if not m:
        return 0
    return int(float(m.group(1)) * _SIZE_UNITS.get(m.group(2).lower() or "b", 1))


def _alloc_bytes(v):
    m = re.fullmatch(r"(\d+)([MG])", str(v or "").strip().upper())
    return int(m.group(1)) << (30 if m.group(2) == "G" else 20) if m else 0


def _collect_stats():
    rt = runtime()
    out = {}
    if FAKE:
        import random
        for n in _fake_running:          # 里面存的已经是容器名（easycc-<环境名>）
            out[n] = {"cpu": round(random.uniform(0.02, 0.6), 3), "mem": int(random.uniform(1.2, 2.4) * (1 << 30)), "memLimit": 0, "procs": 200}
        return out
    if rt == "container":
        p = subprocess.run([rt, "stats", "--no-stream", "--format", "json"], capture_output=True, text=True, timeout=20)
        for s in json.loads(p.stdout or "[]") if p.returncode == 0 else []:
            # cpuUtilization：用掉的核数（1.0 = 一个核跑满）
            out[s.get("id", "")] = {"cpu": float(s.get("cpuUtilization") or 0), "mem": int(s.get("memoryUsageBytes") or 0),
                                    "memLimit": int(s.get("memoryLimitBytes") or 0), "procs": int(s.get("numProcesses") or 0)}
    elif rt:
        p = subprocess.run([rt_bin(rt), "stats", "--no-stream", "--format", "{{json .}}"], capture_output=True, text=True, timeout=30)
        for line in p.stdout.splitlines() if p.returncode == 0 else []:
            try:
                s = json.loads(line)
            except ValueError:
                continue
            used, _, limit = str(s.get("MemUsage", "")).partition("/")
            out[s.get("Name", "")] = {"cpu": float(str(s.get("CPUPerc", "0")).rstrip("%") or 0) / 100, "mem": _parse_size(used),
                                      "memLimit": _parse_size(limit), "procs": int(s.get("PIDs") or 0)}
    return out


def _du(paths):
    paths = [p for p in paths if p and os.path.exists(p)]
    if not paths:
        return 0
    try:
        p = subprocess.run(["du", "-sk"] + paths, capture_output=True, text=True, timeout=120)
        return sum(int(l.split()[0]) for l in p.stdout.splitlines() if l.split() and l.split()[0].isdigit()) * 1024
    except (OSError, subprocess.TimeoutExpired):
        return 0


def _container_dirs(name):
    """容器自己的系统盘（Apple container：rootfs.ext4 等，按实际占用算）"""
    cands = [os.path.expanduser("~/Library/Application Support/easyCC/container/containers"),
             os.path.expanduser("~/Library/Application Support/com.apple.container/containers")]
    return [os.path.join(c, "easycc-" + name) for c in cands]


def _collect_disk():
    rt = runtime()
    out = {}
    docker_sz = {}
    if rt in ("docker", "podman", "vm") and not FAKE and (rt != "vm" or vm_up()):
        try:
            p = subprocess.run([rt_bin(rt), "ps", "-a", "-s", "--format", "{{.Names}}\t{{.Size}}"], capture_output=True, text=True, timeout=60)
            for line in p.stdout.splitlines():
                n, _, sz = line.partition("\t")
                docker_sz[n.strip()] = _parse_size(sz)          # "12.3MB (virtual 1.2GB)"：只算这个容器自己写的
        except (OSError, subprocess.TimeoutExpired):
            pass
    for n in env_names():
        system = docker_sz.get("easycc-" + n, 0) if docker_sz else _du(_container_dirs(n))
        data = _du([inst_dir(n)])                                 # 浏览器数据、Claude 登录、配置
        out[n] = {"system": system, "data": data, "total": system + data}
    return out


def _usage_loop():
    while True:
        if time.time() - _usage["wanted"] < 30:
            try:
                st = _collect_stats() if (FAKE or running_names()[0]) else {}
            except (OSError, ValueError, subprocess.TimeoutExpired):
                st = None
            if st is not None:
                with _usage_lock:
                    _usage["stats"] = st
            if time.time() - _usage["diskAt"] > 60:
                d = _collect_disk()
                with _usage_lock:
                    _usage["disk"], _usage["diskAt"] = d, time.time()
        time.sleep(5)


# ---------------- 弹性资源 ----------------
# Docker / Podman / easyCC 虚拟机里的 Docker：运行中按负载调每个环境的 CPU 配额和内存上限（docker update，不用重启）。
#   CPU：连续 30 秒用满配额 → 每次加半份，最多到设置值的 2 倍（且不超过机器核数）；闲 2 分钟（< 设置值的 30%）→ 回到设置值。
#   内存：用量超过上限的 85% → 上限加 50%，最多到设置值的 2 倍（且不超过机器内存的 75%）；用量回落到设置值 60% 以下 5 分钟 → 回到设置值。
# 只在设置值之上伸缩，不会比用户设的少（防止环境里的程序被 OOM 杀掉）；配额只是上限，没用到的 CPU / 内存本来就在宿主机手里。
# 环境里 nproc 看到的核数不变（配额不改 CPU 亲和性），机器身份不受影响。Apple container 不支持运行中改，跳过。
# 固定预设跳过伸缩。elastic=false 时自定义环境回到设置值。
_elastic = {}            # 环境名 → {"id", "hot", "idle", "memIdle"}
_rt_caps = {}


def _rt_capacity(rt):
    """运行时看到的总核数 / 内存（虚拟机运行时是虚拟机的，不是 Mac 的）"""
    if rt not in _rt_caps or time.time() - _rt_caps[rt]["at"] > 300:
        try:
            p = subprocess.run([rt_bin(rt), "info", "--format", "{{.NCPU}} {{.MemTotal}}"], capture_output=True, text=True, timeout=15)
            c, m = p.stdout.split()[:2]
            _rt_caps[rt] = {"cpus": int(c), "mem": int(m), "at": time.time()}
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return os.cpu_count() or 2, _host_mem()
    return _rt_caps[rt]["cpus"], _rt_caps[rt]["mem"]


def _elastic_tick(check_sleep=False):
    rt = runtime()
    if FAKE or not rt or (rt == "vm" and not vm_up()):
        return
    names, _ = running_names()
    envs = [n for n in env_names() if "easycc-" + n in names]
    for n in list(_elastic):
        if n not in envs:
            _elastic.pop(n, None)
    if not envs:
        return
    if rt == "container":          # Apple container 不能运行中改配额，只做空闲休眠
        if check_sleep:
            _sleep_tick(rt, envs, _collect_stats())
        return
    on = settings().get("elastic", True) is not False
    p = subprocess.run([rt_bin(rt), "inspect", "-f", "{{.Name}} {{.Id}} {{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}"] + ["easycc-" + n for n in envs],
                       capture_output=True, text=True, timeout=20)
    cur = {}
    for line in p.stdout.splitlines():
        f = line.split()
        if len(f) == 4 and f[2].isdigit() and f[3].isdigit():
            cur[f[0].lstrip("/")] = (f[1], int(f[2]) / 1e9, int(f[3]))
    stats = _collect_stats()
    if check_sleep:
        _sleep_tick(rt, envs, stats)
        names, _ = running_names()
        envs = [n for n in envs if "easycc-" + n in names]
    host_cpus, host_mem = _rt_capacity(rt)
    for n in envs:
        c = cur.get("easycc-" + n)
        s = stats.get("easycc-" + n)
        if not c or not s:
            continue
        cid, cpu_now, mem_now = c
        meta = read_env(os.path.join(inst_dir(n), "meta.env"))
        # 预设在容器创建时生效。编辑后保留旧容器的实际配额，避免在线缩容。
        if hardware_preset(meta) != "custom":
            _elastic[n] = dict(id=cid, cpus=cpu_now, mem=mem_now, baseCpus=cpu_now,
                               baseMem=mem_now, hot=0, idle=0, memIdle=0)
            continue
        base_cpu = float(meta.get("CPUS") or 0) or cpu_now or 2
        base_mem = _alloc_bytes(meta.get("MEMORY")) or mem_now or (4 << 30)
        st = _elastic.get(n)
        if not st or st["id"] != cid:          # 新启动的容器：计数清零
            st = _elastic[n] = {"id": cid, "hot": 0, "idle": 0, "memIdle": 0}
        cpu_new, mem_new = cpu_now or base_cpu, mem_now or base_mem
        if not on:
            cpu_new, mem_new = base_cpu, base_mem
        else:
            cap_cpu = max(base_cpu, min(base_cpu * 2, host_cpus))
            if s["cpu"] >= cpu_new * 0.9:
                st["hot"], st["idle"] = st["hot"] + 1, 0
            elif s["cpu"] < base_cpu * 0.3:
                st["hot"], st["idle"] = 0, st["idle"] + 1
            else:
                st["hot"] = st["idle"] = 0
            if st["hot"] >= 3 and cpu_new < cap_cpu:
                cpu_new, st["hot"] = min(cap_cpu, cpu_new + max(1, base_cpu / 2)), 0
            elif st["idle"] >= 12 and cpu_new > base_cpu:
                cpu_new = base_cpu
            cap_mem = max(base_mem, min(base_mem * 2, int(host_mem * 0.75)))
            if s["mem"] > mem_new * 0.85 and mem_new < cap_mem:
                mem_new, st["memIdle"] = min(cap_mem, (int(mem_new * 1.5) >> 26) << 26), 0
            elif mem_new > base_mem and s["mem"] < base_mem * 0.6:
                st["memIdle"] += 1
                if st["memIdle"] >= 30:
                    mem_new, st["memIdle"] = base_mem, 0
            else:
                st["memIdle"] = 0
        st.update(cpus=cpu_new, mem=mem_new, baseCpus=base_cpu, baseMem=base_mem)
        if abs(cpu_new - cpu_now) < 0.01 and mem_new == mem_now:
            continue
        # 交换上限跟着内存走（docker run -m 默认交换上限 = 2 倍内存；改内存时交换上限不能比它小）
        r = subprocess.run([rt_bin(rt), "update", "--cpus", "%.2f" % cpu_new, "--memory", str(mem_new), "--memory-swap", str(mem_new * 2), "easycc-" + n],
                           capture_output=True, text=True, timeout=30)
        print("弹性资源 %s：CPU %.1f → %.1f 核，内存 %d → %d MB%s" % (n, cpu_now, cpu_new, mem_now >> 20, mem_new >> 20,
              "" if r.returncode == 0 else "（失败：%s）" % (r.stderr.strip()[-200:])), flush=True)


# ---------------- 空闲休眠 ----------------
# Mac 上的运行时（Apple container、easyCC 虚拟机）都基于苹果虚拟化框架：虚拟机用过的内存不会还给 Mac（气球也不行，实测过），
# 只有整台关掉才还。所以环境闲着超过设定时间就「休眠」（停掉，磁盘、登录状态、浏览器数据都在），内存全部还给电脑；
# 下次在客户端打开、SSH / VS Code 连接（ssh_config 里的 Match exec 调 easycc wake）时自动唤醒。
# 「闲着」= 没人连着（SSH / 浏览器桌面 / 管理后台都没有连接）+ 没有 agent 在跑 + CPU 低于 0.1 核，全部持续满设定时间。
# 有 agent 进程就不休眠（哪怕在等模型回复、CPU 很低）；单个环境可在 profile 里设 keepAwake 常开。
# 虚拟机运行时：所有环境都停了 10 分钟后，虚拟机本身也关掉。设置 autoSleep=0 关闭。
_IDLE_PROBE = r'''command -v ss >/dev/null || { echo busy; exit 0; }
c=$(ss -Htn state established '( sport = :22 or sport = :6080 or sport = :5901 or sport = :7681 )' 2>/dev/null | wc -l)
a=$(ps -eo args= | grep -cE '(^|/)(claude|codex|gemini|qwen|opencode|cursor-agent|copilot|kimi)( |$)')
echo "$c $a"'''
_idle = {}               # 环境名 → 开始闲着的时间
_vm_idle_since = [0.0]


def sleep_minutes():
    try:
        return max(0, int(settings().get("autoSleep", 30)))
    except (TypeError, ValueError):
        return 30


def sleeping_flag(name):
    return os.path.join(inst_dir(name), "sleeping")


def _sleep_tick(rt, envs, stats):
    mins = sleep_minutes()
    if not mins:
        _idle.clear()
        return
    now = time.time()
    for n in list(_idle):
        if n not in envs:
            _idle.pop(n, None)
    for n in envs:
        if active_job(n) or (n in _phones and _phones[n].port) or read_json(os.path.join(inst_dir(n), "profile.json"), {}).get("keepAwake"):
            _idle.pop(n, None)
            continue
        s = stats.get("easycc-" + n)
        code, out = rt_exec(n, ["sh", "-c", _IDLE_PROBE], 20)
        f = out.split()
        busy = code != 0 or len(f) < 2 or not s or s["cpu"] >= 0.1 or f[0] != "0" or f[1] != "0"
        if busy:
            _idle.pop(n, None)
            continue
        since = _idle.setdefault(n, now)
        if now - since >= mins * 60:
            _idle.pop(n, None)
            try:
                with open(sleeping_flag(n), "w") as fh:
                    fh.write(str(int(now)))
            except OSError:
                continue
            print("空闲休眠：%s 闲了 %d 分钟，停掉把内存还给电脑" % (n, mins), flush=True)
            start_job("sleep", n)


def _vm_sleep_tick():
    """虚拟机运行时：没有运行中的环境 10 分钟 → 关虚拟机"""
    if not sleep_minutes() or runtime() != "vm" or not vm_up() or _jobs_busy():
        _vm_idle_since[0] = 0
        return
    names, error = running_names()
    if names or error:
        _vm_idle_since[0] = 0
        return
    if not _vm_idle_since[0]:
        _vm_idle_since[0] = time.time()
    elif time.time() - _vm_idle_since[0] >= 600:
        _vm_idle_since[0] = 0
        print("空闲休眠：虚拟机里没有运行中的环境 10 分钟，关掉虚拟机", flush=True)
        subprocess.run(["bash", CLI, "vm", "stop"], capture_output=True, env=cli_env(), timeout=120)
        _state_cache["t"] = 0


def _jobs_busy():
    with _jobs_lock:
        return any(j["state"] in ("queued", "running") for j in _jobs.values())


def _elastic_loop():
    k = 0
    while True:
        time.sleep(10)
        k += 1
        try:
            _elastic_tick(k % 6 == 0)
            if k % 6 == 0:
                _vm_sleep_tick()
        except Exception as exc:  # noqa: BLE001
            print("弹性资源 / 空闲休眠出错：%s" % exc, flush=True)


def _host_mem():
    try:
        if IS_MAC:
            return int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=3).stdout.strip())
        with open("/proc/meminfo") as f:
            return int(f.readline().split()[1]) * 1024
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


_host = {}


def usage_info(envs):
    """给环境列表加 usage，并算底部汇总"""
    _usage["wanted"] = time.time()
    if not _usage["started"]:
        _usage["started"] = True
        threading.Thread(target=_usage_loop, daemon=True).start()
    if not _host:
        _host.update(cpus=os.cpu_count() or 0, mem=_host_mem())
    with _usage_lock:
        stats, disk = dict(_usage["stats"]), dict(_usage["disk"])
    tot = {"cpuUsed": 0.0, "cpuAlloc": 0, "memUsed": 0, "memAlloc": 0, "disk": 0, "running": 0}
    for e in envs:
        s = stats.get("easycc-" + e["name"]) if e["status"] != "stopped" else None
        cpus = int(e["cpus"]) if str(e["cpus"]).isdigit() else 0
        el = _elastic.get(e["name"]) if s else None
        if el and el.get("cpus"):
            cpus = int(el["cpus"]) if float(el["cpus"]).is_integer() else round(el["cpus"], 1)   # 弹性调过的当前配额
        mem_alloc = (s or {}).get("memLimit") or _alloc_bytes(e["memory"])
        dk = disk.get(e["name"])
        e["usage"] = {"cpus": cpus, "memAlloc": mem_alloc, "elastic": bool(el and (el["cpus"] > el["baseCpus"] or el["mem"] > el["baseMem"])), "cpu": s["cpu"] if s else None, "mem": s["mem"] if s else None,
                      "disk": dk["total"] if dk else None, "diskSystem": dk["system"] if dk else None, "diskData": dk["data"] if dk else None}
        if dk:
            tot["disk"] += dk["total"]
        if e["status"] == "running":
            tot["running"] += 1
            tot["cpuAlloc"] += cpus
            tot["memAlloc"] += mem_alloc
            if s:
                tot["cpuUsed"] += s["cpu"]
                tot["memUsed"] += s["mem"]
    try:
        du = shutil.disk_usage(BASE)
        free, dtotal = du.free, du.total
    except OSError:
        free = dtotal = 0
    tot.update(hostCpus=_host["cpus"], hostMem=_host["mem"], diskFree=free, diskTotal=dtotal, ready=bool(disk) or not envs)
    return tot


def save_profile(name, updates):
    p = os.path.join(inst_dir(name), "profile.json")
    with _write_lock:
        prof = read_json(p, {})
        prof.update(updates)
        write_json(p, prof)


def validate_env_body(b, creating):
    errs = []
    name = str(b.get("name", "")).strip()
    if creating and not NAME_RE.match(name):
        errs.append("环境名只能用字母、数字、- 和 _（最长 40）")
    if creating and os.path.exists(inst_dir(name)):
        errs.append("已经有同名环境")
    px = b.get("proxy") or {}
    if b.get("proxyId"):
        lib = {p["id"]: p for p in proxies()}
        if b["proxyId"] not in lib:
            errs.append("选的代理已从代理库删除")
        else:
            px = lib[b["proxyId"]]
            if "udp" in px:
                b.setdefault("udp", px["udp"] and not b.get("relay"))
                if b["udp"] and not px["udp"]:
                    errs.append("请先在代理库中测试并启用 UDP")
            if px.get("relayId"):
                try:
                    b["relay"] = build_proxy(linked_proxy(px, lib)["relay"])
                    b["relayId"] = px["relayId"]
                except ValueError as exc:
                    errs.append(str(exc))
    if b.get("offline") is True:
        if creating and b.get("kind", "dev") == "dev" and not str(b.get("dir", "")).strip():
            errs.append("请选择项目目录")
        return errs, {}
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", str(px.get("host", ""))):
        errs.append("代理地址要填 IP 或域名")
    try:
        if not 1 <= int(px.get("port") or 0) <= 65535:
            raise ValueError
    except (TypeError, ValueError):
        errs.append("代理端口要在 1–65535 之间")
    if creating and b.get("kind", "dev") == "dev" and not str(b.get("dir", "")).strip():
        errs.append("请选择项目目录")
    if b.get("expectIP") and not re.fullmatch(r"[0-9a-fA-F.:]{3,45}", b["expectIP"]):
        errs.append("预期出口 IP 格式不对")
    if b.get("acceptLanguage") and not re.fullmatch(r"[A-Za-z0-9 ,;=.\-]{1,100}", b["acceptLanguage"]):
        errs.append("浏览器语言格式不对，例如 en-US, en")
    if b.get("memory") and not re.fullmatch(r"\d+[MG]", str(b["memory"])):
        errs.append("内存写成 4G 或 4096M")
    if px.get("type", "socks5") not in ("http", "socks5"):
        errs.append("仅支持 HTTP CONNECT 或 SOCKS5")
    relay = str(b.get("relay", "")).strip()
    if relay and not re.fullmatch(r"(?:(?:socks5h?|http)://)?(?:[a-zA-Z0-9._%+:~-]+@)?[a-zA-Z0-9.-]+:[0-9]{1,5}", relay.replace("***@", "x@")):
        errs.append("中转代理地址格式不正确")
    if relay:
        try:
            parsed = urlsplit(relay if "://" in relay else "socks5://" + relay)
            if not parsed.port or not parsed.hostname:
                raise ValueError
            if parsed.hostname == px.get("host") and str(parsed.port) == str(px.get("port")):
                errs.append("中转和落地不能是同一地址")
        except ValueError:
            errs.append("中转端口应在 1 到 65535 之间")
    if b.get("udp") and (relay or px.get("type") == "http"):
        errs.append("UDP 仅适用于单跳 SOCKS5")
    return errs, px


def proxy_url_from(b, px, name=None):
    """表单没填密码时沿用原密码（编辑）"""
    if b.get("offline") is True:
        return "offline"
    if not px.get("pass") and name and not b.get("proxyId"):
        cur = parse_proxy(read_env(os.path.join(inst_dir(name), "conf", "config.env")).get("PROXY_URL", ""))
        if cur["user"] == px.get("user", "") and cur["host"] == px.get("host") and str(cur["port"]) == str(px.get("port")):
            px = dict(px, **{"pass": cur["pass"]})
    return build_proxy(px)


# 新建环境时没指定的分辨率 / CPU 核数：在常见配置里随机挑（环境之间屏幕大小、核数是真的不同）
PERSONA_SCREENS = ["1920x1080", "1920x1080", "1536x864", "1440x900", "1366x768", "1680x1050", "1600x900", "1280x800", "2560x1440", "1600x1000"]


HARDWARE_PRESETS = {
    "entry": dict(label="入门电脑", cpus="2", memory="4G", screen="1366x768"),
    "standard": dict(label="普通电脑", cpus="4", memory="8G", screen="1600x900"),
    "office": dict(label="办公电脑", cpus="4", memory="8G", screen="1920x1080"),
}


def hardware_preset(meta):
    key = meta.get("HARDWARE_PRESET")
    return key if key in HARDWARE_PRESETS else "custom"


def apply_hardware(b, default="custom"):
    key = b.get("hardwarePreset", default)
    if key == "custom":
        return dict(b, hardwarePreset=key)
    if not isinstance(key, str) or key not in HARDWARE_PRESETS:
        return None
    hw = HARDWARE_PRESETS[key]
    return dict(b, hardwarePreset=key, cpus=hw["cpus"], memory=hw["memory"], screen=hw["screen"])


def random_hw():
    import random
    cores = os.cpu_count() or 4
    cpus = [c for c in (2, 4, 4, 6, 8) if c <= max(2, cores // 2)] or [2]
    return {"screen": random.choice(PERSONA_SCREENS), "cpus": str(random.choice(cpus))}


def persona_reset(name):
    """换一组机器身份：新的种子（MAC、主机名、machine-id、字体、渲染）+ 随机分辨率和核数，重启环境后生效"""
    d = inst_dir(name)
    if hardware_preset(read_env(os.path.join(d, "meta.env"))) != "custom":
        update_env(os.path.join(d, "conf", "config.env"), {"FP_SEED": secrets.token_hex(16)})
        return {"ok": True, "message": "已更换机器身份，硬件预设保持不变，下次启动生效"}
    hw = random_hw()
    update_env(os.path.join(d, "conf", "config.env"), {"FP_SEED": secrets.token_hex(16), "SCREEN": hw["screen"]})
    update_env(os.path.join(d, "meta.env"), {"CPUS": hw["cpus"]}, 0o644)
    running = ("easycc-" + name) in running_names()[0]
    return {"ok": True, "message": "已换成新的机器身份（%s · %s 核）%s" % (hw["screen"], hw["cpus"], "，重启环境后生效" if running else "，下次启动生效")}


def windows_browsers(name=""):
    """Check the Linux environment, not the browser installed on the host."""
    if not IS_WSL or FAKE:
        return {}
    if name and "easycc-" + name in running_names()[0]:
        code, out = rt_exec(name, ["sh", "-c",
            'cat /run/cbox/browser 2>/dev/null || echo unknown; '
            'if test -x /usr/bin/google-chrome; then echo installed; else echo missing; fi'], 8)
        if not code and out.splitlines()[-1:] in (["installed"], ["missing"]):
            return {"chrome": out.endswith("installed"), "current": out.splitlines()[0]}
        return {}
    if runtime() != "docker":
        return {}
    try:
        probe = subprocess.run([rt_bin(), "run", "--rm", "--pull=never", "--network", "none",
                                "--entrypoint", "/usr/bin/test", "easycc:latest", "-x", "/usr/bin/google-chrome"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=12)
        if probe.returncode in (0, 1):
            return {"chrome": probe.returncode == 0}
    except (OSError, subprocess.SubprocessError):
        pass
    return {}


_CHROME_MISSING = "当前环境镜像未安装 Google Chrome，无法切换。Windows 本机的 Chrome 不能直接用于隔离环境。"


def _apply_windows_browser(name, engine, auto):
    # The guest config is a filtered copy. Update only browser settings inside
    # the container, leaving host credentials and per-session settings alone.
    if engine not in ("chrome", "firefox") or auto not in ("0", "1"):
        return False
    script = r"""
set -eu
cfg=/etc/cbox/config.env
test -f "$cfg"
if [ "$1" = chrome ]; then test -x /usr/bin/google-chrome; fi
tmp=$(mktemp /etc/cbox/.browser.XXXXXX)
trap 'rm -f "$tmp"' EXIT
sed -e '/^BROWSER=/d' -e '/^AUTOSTART_BROWSER=/d' "$cfg" > "$tmp"
printf '\nBROWSER=%s\nAUTOSTART_BROWSER=%s\n' "$1" "$2" >> "$tmp"
mv -f "$tmp" "$cfg"
# Correcting an old Chrome fallback must not close the existing Firefox session.
if [ "$(cat /run/cbox/browser 2>/dev/null)" = "$1" ]; then exit 0; fi
# The older helper exits 1 when browser autostart is disabled.
if ! /usr/local/sbin/cbox-userland restart-browser; then test "$2" = 0; fi
test "$(cat /run/cbox/browser)" = "$1"
"""
    code, _ = rt_exec(name, ["bash", "-c", script, "easycc-browser", engine, auto], 25)
    return code == 0


def create_env(b):
    b = apply_hardware(b)
    if b is None:
        return {"ok": False, "field": "hardwarePreset", "message": "硬件预设无效"}
    hw = random_hw()
    if b.get("offline") is True:
        b = dict(b, proxyId="", relay="", udp=False)
    b = dict(b, screen=b.get("screen") or hw["screen"], cpus=b.get("cpus") or hw["cpus"])
    if "lan" in b:
        try:
            lan_policy(b["lan"])
        except ValueError as exc:
            return {"ok": False, "field": "lan", "message": str(exc)}
    errs, px = validate_env_body(b, True)
    if errs:
        return {"ok": False, "message": "；".join(errs)}
    name = b["name"].strip()
    if IS_WSL and not FAKE and b.get("browser") == "chrome" and windows_browsers().get("chrome") is not True:
        return {"ok": False, "message": _CHROME_MISSING, "field": "browser"}
    kind = b["kind"] if b.get("kind") in ("desktop", "browser") else "dev"
    d = os.path.expanduser(host_path(b.get("dir", "")))
    if not d:
        # 浏览器环境不需要项目目录：给它一个独立的文件夹（下载的文件也在这），根目录就是它自己，互不可见
        d = os.path.join(BASE, "_files", name)
        os.makedirs(d, exist_ok=True)
        b = dict(b, root=d)
    args = [CLI, "create", name, "--dir", d, "--proxy", proxy_url_from(b, px)]
    for flag, key in (("--root", "root"), ("--expect-ip", "expectIP"), ("--tz", "tzOverride"), ("--lang", "acceptLanguage"),
                      ("--cpus", "cpus"), ("--memory", "memory"), ("--screen", "screen"), ("--browser", "browser")):
        if str(b.get(key, "")).strip():
            args += [flag, str(b[key]).strip()]
    if b.get("autostartBrowser") is False:
        args.append("--no-autostart-browser")
    p = subprocess.run(["bash"] + args, capture_output=True, text=True, env=cli_env(), timeout=30)
    if p.returncode != 0:
        return {"ok": False, "message": (p.stderr or p.stdout).strip().splitlines()[-1] if (p.stderr or p.stdout).strip() else "创建失败"}
    if b["hardwarePreset"] != "custom":
        update_env(os.path.join(inst_dir(name), "meta.env"), {"HARDWARE_PRESET": b["hardwarePreset"]}, 0o644)
    relay = str(b.get("relay", "")).strip()
    if relay and "://" not in relay:
        relay = "socks5://" + relay
    update_env(os.path.join(inst_dir(name), "conf", "config.env"),
               {"VIRTUAL_GPS": "1" if b.get("virtualGPS") is True else "0",
                "HOME_DESKTOP": "1" if kind == "desktop" else "0", "RELAY_URL": relay, "SOCKS_UDP": "1" if b.get("udp") else "0", "EXIT_RULE": b.get("exitRule", "country"),
                "FORWARD_LOCALHOST": "1" if b.get("forwardLocalhost") else "0"})
    if "lan" in b:
        lan_save(name, b["lan"])
    save_profile(name, {"kind": kind, "group": b.get("group", "").strip(), "note": b.get("note", "").strip(), "proxyId": b.get("proxyId", ""), "relayId": b.get("relayId", ""),
                        "createdAt": int(time.time())})
    if b.get("openUrl"):
        start_job("open-url", name, b["openUrl"])
    elif b.get("startNow"):
        start_job("start", name)
    return {"ok": True, "message": "已创建环境 %s" % name, "name": name}


def edit_env(name, b):
    if not os.path.isfile(os.path.join(inst_dir(name), "meta.env")):
        return {"ok": False, "message": "环境不存在"}
    if b.get("offline") is True:
        b = dict(b, proxyId="", relay="", udp=False)
    if "lan" in b:
        try:
            lan_policy(b["lan"])
        except ValueError as exc:
            return {"ok": False, "field": "lan", "message": str(exc)}
    meta = read_env(os.path.join(inst_dir(name), "meta.env"))
    b = apply_hardware(b, hardware_preset(meta))
    if b is None:
        return {"ok": False, "field": "hardwarePreset", "message": "硬件预设无效"}
    errs, px = validate_env_body(b, False)
    if errs:
        return {"ok": False, "message": "；".join(errs)}
    d = inst_dir(name)
    conf_path = os.path.join(d, "conf", "config.env")
    old = read_env(conf_path)
    new_conf = {"PROXY_URL": proxy_url_from(b, px, name), "EXPECT_IP": b.get("expectIP", ""), "TZ_OVERRIDE": b.get("tzOverride", ""),
                "ACCEPT_LANGUAGE": b.get("acceptLanguage", "")}
    if "udp" in b:
        new_conf["SOCKS_UDP"] = "1" if b["udp"] else "0"
    if b.get("exitRule") in ("country", "region", "city", "any"):
        new_conf["EXIT_RULE"] = b["exitRule"]
    if "relay" in b:          # 链式代理的中转：整串地址，留空 = 不用；带 *** 沿用原密码
        rv = str(b.get("relay") or "").strip()
        if rv and "://" not in rv:
            rv = "socks5://" + rv
        if rv and not re.fullmatch(r"(socks5|socks5h|http|https)://([^@\s]+@)?[A-Za-z0-9.-]+:\d{1,5}", rv):
            return {"ok": False, "message": "中转代理地址不对，例如 socks5://用户名:密码@1.2.3.4:1080"}
        if "***@" in rv:
            m_old = re.search(r"//([^:/@]*):([^@]*)@", old.get("RELAY_URL", ""))
            if not m_old or re.sub(r"(//[^:/@]*:)[^@]*@", r"\1***@", old["RELAY_URL"]) != rv:
                return {"ok": False, "message": "中转地址已改变，请重新填写密码"}
            rv = old["RELAY_URL"]
        new_conf["RELAY_URL"] = rv
    if b.get("screen"):
        new_conf["SCREEN"] = b["screen"]
    if "virtualGPS" in b:
        new_conf["VIRTUAL_GPS"] = "1" if b["virtualGPS"] is True else "0"
    if "autostartBrowser" in b:
        new_conf["AUTOSTART_BROWSER"] = "1" if b["autostartBrowser"] else "0"
    if b.get("browser") in ("firefox", "chrome"):
        new_conf["BROWSER"] = b["browser"]
    if "forwardLocalhost" in b:
        new_conf["FORWARD_LOCALHOST"] = "1" if b["forwardLocalhost"] else "0"
    changed_browser = bool(new_conf.get("BROWSER") and (old.get("BROWSER") or "firefox") != new_conf["BROWSER"])
    if IS_WSL and not FAKE and changed_browser and new_conf["BROWSER"] == "chrome":
        available = windows_browsers(name).get("chrome")
        if available is not True:
            return {"ok": False, "message": _CHROME_MISSING if available is False else "无法确认 Chrome 是否已安装，请先启动环境", "field": "browser"}
    if ("easycc-" + name) in running_names()[0]:
        new_conf["PROJECT"] = env_info(name, True)["project"]
    update_env(conf_path, new_conf)
    if "lan" in b:
        lan_save(name, b["lan"])
    meta_up = {k: str(b[f]) for k, f in (("CPUS", "cpus"), ("MEMORY", "memory")) if str(b.get(f, "")).strip()}
    if b["hardwarePreset"] != hardware_preset(meta):
        meta_up["HARDWARE_PRESET"] = b["hardwarePreset"]
    meta_up = {k: v for k, v in meta_up.items() if meta.get(k) != v}
    if meta_up:
        update_env(os.path.join(d, "meta.env"), meta_up, 0o644)
    save_profile(name, {"group": b.get("group", "").strip(), "note": b.get("note", "").strip(), "proxyId": b.get("proxyId", ""), "relayId": b.get("relayId", ""),
                        **({"keepAwake": bool(b["keepAwake"])} if "keepAwake" in b else {})})
    running = ("easycc-" + name) in running_names()[0]
    msgs = ["已保存"]
    norm = lambda k, v: (v or "country") if k == "EXIT_RULE" else (v or "")   # noqa: E731
    net_changed = any(norm(k, old.get(k)) != norm(k, new_conf.get(k, old.get(k))) for k in ("PROXY_URL", "EXPECT_IP", "TZ_OVERRIDE", "ACCEPT_LANGUAGE", "EXIT_RULE", "RELAY_URL", "SOCKS_UDP"))
    gps_changed = old.get("VIRTUAL_GPS", "0") != new_conf.get("VIRTUAL_GPS", old.get("VIRTUAL_GPS", "0"))
    if running and (net_changed or gps_changed):
        start_job("restart", name)
        msgs.append("正在重启环境以重新绑定网卡，新代理不通时保持断网" if net_changed else "正在重启环境以应用模拟 GPS 设置")
    # 项目目录：根目录内直接切换，根目录外要换挂载（easycc project 会处理重启）
    newdir = os.path.expanduser(str(b.get("dir", "")).strip())
    if newdir and newdir.rstrip("/") != env_info(name, running)["path"].rstrip("/"):
        start_job("project", name, newdir)
        msgs.append("正在切换项目目录")
    if running and (meta_up or new_conf.get("SCREEN", old.get("SCREEN")) != old.get("SCREEN")):
        msgs.append("硬件配置重启环境后生效")
    if running and changed_browser and not (net_changed or gps_changed):
        engine = new_conf["BROWSER"]
        if runtime() == "vm" and engine == "chrome" and rt_exec(name, ["test", "-x", "/usr/bin/google-chrome"], 8)[0]:
            msgs.append("已选择 Chrome，点击地球图标安装并重启环境")
        elif (IS_WSL or runtime() == "vm") and not FAKE:
            auto = new_conf.get("AUTOSTART_BROWSER", old.get("AUTOSTART_BROWSER", "1"))
            if _apply_windows_browser(name, engine, auto):
                msgs.append("已设置 " + ("Chrome" if engine == "chrome" else "Firefox") +
                            ("，浏览器自启动已关闭" if auto == "0" else ""))
            else:
                msgs.append("浏览器切换未完成，请重启环境后检查")
        else:
            threading.Thread(target=rt_exec, args=(name, ["/usr/local/sbin/cbox-userland", "restart-browser"], 60), daemon=True).start()
            msgs.append("正在换成 %s（两个浏览器的登录数据各自独立）" % ("Chrome" if engine == "chrome" else "Firefox"))
    if running and not (net_changed or gps_changed) and "forwardLocalhost" in b and (old.get("FORWARD_LOCALHOST", "0") == "1") != bool(b["forwardLocalhost"]):
        subprocess.Popen(["bash", CLI, "portfwd", name], env=cli_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    return {"ok": True, "message": "，".join(msgs)}


def clone_env(name, b):
    src = env_info(name)
    conf = read_env(os.path.join(inst_dir(name), "conf", "config.env"))
    new = str(b.get("name", "")).strip()
    body = {"name": new, "offline": src["offline"], "kind": src["kind"], "dir": src["path"] if src["kind"] == "dev" else "", "root": src["root"], "proxy": parse_proxy(conf.get("PROXY_URL", "")),
            "udp": src["udp"], "relay": conf.get("RELAY_URL", ""), "proxyId": src["proxyId"], "expectIP": src["expectIP"], "tzOverride": src["tzOverride"], "acceptLanguage": src["acceptLanguage"],
            "hardwarePreset": src["hardwarePreset"], "cpus": src["cpus"], "memory": src["memory"], "screen": src["screen"], "group": src["group"], "note": src["note"],
            "virtualGPS": src["virtualGPS"], "autostartBrowser": src["autostartBrowser"], "browser": src["browser"]}
    return create_env(body)


# ---------------- 任务队列 ----------------

_jobs = {}
_writing = 0
_jobs_lock = threading.Lock()
_queue_lock = threading.Lock()   # 同一时间只跑一个启动 / 构建，避免把机器压垮


def active_job(name):
    with _jobs_lock:
        for j in _jobs.values():
            if j["env"] == name and j["state"] in ("queued", "running"):
                return {"id": j["id"], "kind": j["kind"], "state": j["state"], "line": j["lines"][-1] if j["lines"] else ""}
    return None


JOB_TITLES = {"runtime-setup": "准备运行时", "sleep": "空闲休眠", "storage-move": "更改存储位置", "storage-clean": "清理缓存", "cloud-push": "同步到云端", "image-pull": "下载环境镜像", "open-url": "打开链接", "start": "启动", "stop": "停止", "restart": "重启", "rm": "删除", "build": "构建镜像", "apply-net": "热更新网络", "project": "切换项目"}


def start_job(kind, name="", arg=""):
    jid = uuid.uuid4().hex[:10]
    job = {"id": jid, "kind": kind, "env": name, "arg": arg, "state": "queued", "lines": [], "code": None,
           "title": "%s%s" % (JOB_TITLES.get(kind, kind), (" · " + name) if name else ""), "createdAt": time.time(), "endedAt": 0}
    with _jobs_lock:
        if updates.RELOADING:
            raise RuntimeError("正在切换版本")
        if kind in ("start", "restart"):
            for other in _jobs.values():
                if (other["kind"] in ("start", "restart") and other.get("env") == name
                        and other["state"] in ("queued", "running") and not other.get("cancelRequested")):
                    return other["id"]
        if kind in ("runtime-setup", "build", "image-pull"):
            for other in _jobs.values():
                if other["kind"] == kind and other["state"] in ("queued", "running"):
                    return other["id"]
        if kind == "build":
            for other in _jobs.values():
                if other.get("preparingImage") and not other.get("cancelRequested"):
                    return other["id"]
        _jobs[jid] = job
        # 只留最近 60 个
        for old in sorted(_jobs.values(), key=lambda j: j["createdAt"])[:-60]:
            if old["state"] not in ("queued", "running"):
                _jobs.pop(old["id"], None)
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()
    return jid


def _emit(job, line):
    line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line.rstrip())
    if line:
        job["lines"].append(line)
        del job["lines"][:-400]


_BASE_FILE = "base-amd64-0.10.0.tar.gz"
_BASE_SIZE = 841592679
_BASE_SHA = "60b3262d9626ac4ba1706130c42bfc84ad5c1ec43e0ad6022419926315e97b5b"


class _DownloadCancelled(Exception):
    pass


def _can_cancel(job):
    if job.get("cancelRequested"):
        return False
    if job["state"] == "queued":
        return job["kind"] in ("build", "start", "restart", "image-pull")
    return job["state"] == "running" and bool(job.get("downloading") or job.get("waitingDocker"))


def cancel_job(jid):
    with _jobs_lock:
        job = _jobs.get(jid)
        if not job or not _can_cancel(job):
            return {"ok": False, "message": "当前阶段无法取消，请查看任务日志"}
        if job["state"] == "queued":
            job.update(state="cancelled", endedAt=time.time())
            _emit(job, "已取消排队，未执行任务")
        else:
            job["cancelRequested"] = True
            _emit(job, "正在取消等待 Docker" if job.get("waitingDocker") else "正在取消下载，已下载的部分会保留")
    return {"ok": True}


def _base_download(job):
    return _verified_download(job, _BASE_FILE, _BASE_SIZE, _BASE_SHA,
                              ["https://easycc.betac.cn/releases/" + _BASE_FILE], "底包")


def _verified_download(job, filename, size, digest, urls, label):
    import http.client
    import urllib.request
    from pathlib import Path
    folder = Path(BASE) / "_cache"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / filename
    part = dest.with_suffix(".part")
    if part.is_symlink() or dest.is_symlink():
        raise ValueError(label + "缓存路径异常，请检查 _cache 目录")

    def check_cancel():
        if job.get("cancelRequested"):
            raise _DownloadCancelled()

    def valid(path):
        if not path.is_file() or path.stat().st_size != size:
            return False
        _emit(job, "正在校验" + label + " SHA-256…")
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1048576), b""):
                check_cancel()
                h.update(chunk)
        return h.hexdigest() == digest

    if valid(dest):
        return dest
    for attempt in range(3):
        check_cancel()
        offset = part.stat().st_size if part.exists() else 0
        if offset > size:
            part.unlink()
            offset = 0
        if offset < size:
            headers = {"Range": "bytes=%d-" % offset} if offset else {}
            url = urls[attempt % len(urls)]
            _emit(job, "正在下载" + label + "，已缓存 %.1f / %.1f MiB" % (offset / 1048576, size / 1048576))
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as response:
                    if response.status == 200:
                        offset = 0
                    elif response.status != 206 or response.headers.get("Content-Range") != "bytes %d-%d/%d" % (offset, size-1, size):
                        raise ValueError("下载服务器返回的文件范围异常")
                    check_cancel()
                    got = offset
                    start = last = time.monotonic()
                    with part.open("ab" if offset else "wb") as out:
                        while got < size:
                            check_cancel()
                            chunk = response.read1(min(262144, size - got))
                            check_cancel()
                            if not chunk:
                                raise ConnectionError("下载中断")
                            out.write(chunk)
                            got += len(chunk)
                            now = time.monotonic()
                            if now - last >= 1 or got == size or "progress" not in job:
                                last = now
                                speed = (got - offset) / max(now - start, .01) / 1048576
                                job["progress"] = int(got * 100 / size)
                                _emit(job, "下载" + label + " %d%% · %.1f / %.1f MiB · %.2f MiB/s" %
                                      (job["progress"], got / 1048576, size / 1048576, speed))
            except (OSError, http.client.HTTPException) as exc:
                check_cancel()
                if attempt == 2 or isinstance(exc, OSError) and exc.errno == 28:
                    raise
                _emit(job, "下载中断，正在断点续传（%d/2）" % (attempt + 1))
                time.sleep(1)
                continue
        if valid(part):
            part.replace(dest)
            return dest
        part.unlink(missing_ok=True)
        _emit(job, label + "校验失败，已清除损坏的缓存")
    raise ValueError(label + "完整性校验失败，未导入")


# Pinned packages for the Ubuntu amd64 guest. Only the host downloads them.
_UBUNTU_POOLS = ("https://mirrors.aliyun.com/ubuntu/pool/main/", "https://archive.ubuntu.com/ubuntu/pool/main/")
_CHROME_PACKAGES = (
    ("chrome.deb", 151773312, "41145cd1d7b45a1e6138cb5dd57af3ceadd500693c011638c9befc8be8cede84",
     ["https://dl.google.com/linux/chrome/deb/pool/main/g/google-chrome-stable/google-chrome-stable_159.0.8154.112-1_amd64.deb"]),
    ("libnspr4.deb", 117398, "e579e72d091f6c7a13f5a756c31065b15aae5b81840d61b069355aa2283c07b4",
     [pool + "n/nspr/libnspr4_4.35-1.1build1_amd64.deb" for pool in _UBUNTU_POOLS]),
    ("libnss3.deb", 1444912, "e11fdf8c09a068d0f0c3fd90ed971253dfed7227cc20d3d487fd615d4771f1bb",
     [pool + "n/nss/libnss3_3.98-1ubuntu0.3_amd64.deb" for pool in _UBUNTU_POOLS]),
    ("fonts-liberation.deb", 1603290, "065c2ab1abc9108b17d401016dc594b79750904390f095845c93bb06e1153acc",
     [pool + "f/fonts-liberation/fonts-liberation_2.1.5-3_all.deb" for pool in _UBUNTU_POOLS]),
)
_CHROME_PROFILE = ("chrome-seccomp-v1.json", 13599, "d687c13513cf7a20f89413cc4b07bd7450be76fbf9c17de55e1b43bbf8d9dfec",
                   ["https://easycc.betac.cn/releases/hot/chrome-seccomp-v1.json"])
_CHROME_IMAGE = "easycc:chrome-amd64"


def configured_browser(name):
    conf = read_env(os.path.join(inst_dir(name), "conf", "config.env"))
    return "chrome" if conf.get("BROWSER") == "chrome" else "firefox"


def _chrome_layer(job, docker, packages, policy):
    # Build without a network or user mounts. Verify the bytes again inside
    # the throwaway container, before any package maintainer script runs.
    checks = "\n".join(f"{sha}  {file}" for file, _, sha, _ in _CHROME_PACKAGES)
    install = """set -eu
cd /tmp
printf '%s\\n' "$1" | sha256sum -c -
export DEBIAN_FRONTEND=noninteractive
echo repo_add_once=false >/etc/default/google-chrome
dpkg -i libnspr4.deb libnss3.deb fonts-liberation.deb chrome.deb
update-alternatives --set x-www-browser /usr/bin/firefox
rm -f chrome.deb libnspr4.deb libnss3.deb fonts-liberation.deb
google-chrome --version
"""
    name = "easycc-install-" + uuid.uuid4().hex
    def run(*args, timeout=120):
        result = subprocess.run([docker, *args], capture_output=True, text=True, timeout=timeout)
        if result.returncode:
            raise RuntimeError("Chrome 离线安装失败（%s）：%s" % (args[0], (result.stderr or result.stdout).strip()[-400:]))
        return result.stdout.strip()

    _emit(job, "校验完成，正在独立镜像中离线安装 Google Chrome…")
    try:
        run("create", "--name", name, "--network", "none", "--platform", "linux/amd64",
            "--pull=never", "--entrypoint", "/bin/bash", "easycc:latest", "-c", install, "_", checks)
        for path in packages:
            run("cp", str(path), name + ":/tmp/" + path.name)
        run("start", "-a", name, timeout=240)
        if run("inspect", "--format", "{{.State.ExitCode}}", name) != "0":
            raise RuntimeError("Chrome 安装失败，原有环境未重启")
        image = run("commit", "--change", 'ENTRYPOINT ["/usr/local/sbin/cbox-init"]', "--change", "CMD []", name)
    finally:
        subprocess.run([docker, "rm", "-f", name], capture_output=True, timeout=30)
    _emit(job, "正在验证 Chrome 沙箱和离线页面…")
    probe = """cd /tmp; export HOME=/tmp; ulimit -c 0
timeout 40 google-chrome --headless --no-first-run --no-default-browser-check --user-data-dir=/tmp/test \
  --dump-dom 'data:text/html,<h1>Chrome OK</h1>' 2>test.log | grep -F '<h1>Chrome OK</h1>'"""
    try:
        run("run", "--rm", "--network", "none", "--user", "dev", "--security-opt", "seccomp=" + str(policy),
            "--platform", "linux/amd64", "--entrypoint", "/bin/bash", image, "-o", "pipefail", "-c", probe)
        run("tag", image, _CHROME_IMAGE)
    except Exception:
        subprocess.run([docker, "image", "rm", image], capture_output=True, timeout=30)
        raise
    _emit(job, "Google Chrome 离线启动验证通过")


def ensure_vm_chrome(job):
    """Prepare the optional Chrome image before the CLI replaces the running guest."""
    from pathlib import Path
    name = job["env"]
    if configured_browser(name) != "chrome":
        return
    docker = rt_bin("vm")
    profile = Path(BASE) / "_chrome" / (name + ".json")
    inspect = subprocess.run([docker, "image", "inspect", _CHROME_IMAGE], capture_output=True, timeout=20)
    if inspect.returncode == 0 and profile.is_file():
        return
    if inspect.returncode:
        if b"no such" not in inspect.stderr.lower():
            raise RuntimeError("无法检查 Chrome 镜像，未重启环境")
        # docker import assigns a new image ID on each machine. The layer
        # digest of the uncompressed release archive is stable across imports.
        base = subprocess.check_output([docker, "image", "inspect", "--format",
                                       "{{.Architecture}} {{.RootFS.Layers}}", "easycc:latest"],
                                       text=True, timeout=20).strip()
        if base != "amd64 [sha256:60ab113891fd9625c2b87987e531b318df88592c0c26a84bee2f7122445e61f1]":
            raise RuntimeError("自动安装 Chrome 仅适用于官方 amd64 底包，请检查自定义镜像")
    _emit(job, "▸ 正在准备 Google Chrome，环境文件和浏览器数据将保留")
    with _jobs_lock:
        job["downloading"] = True
    try:
        policy = _verified_download(job, *_CHROME_PROFILE, " Chrome 沙箱配置")
        packages = []
        if inspect.returncode:
            for item in _CHROME_PACKAGES:
                packages.append(_verified_download(job, *item, " " + item[0]))
    finally:
        with _jobs_lock:
            job["downloading"] = False
            job.pop("progress", None)
    if job.get("cancelRequested"):
        raise _DownloadCancelled()
    if inspect.returncode:
        _chrome_layer(job, docker, packages, policy)
    if not profile.exists():
        profile.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = policy.read_bytes()
        if hashlib.sha256(data).hexdigest() != _CHROME_PROFILE[2]:
            raise RuntimeError("Chrome 沙箱配置校验失败")
        with tempfile.NamedTemporaryFile(dir=profile.parent, delete=False) as f:
            f.write(data)
        os.replace(f.name, profile)


def _download_for_import(job):
    with _jobs_lock:
        job["downloading"] = True
    try:
        return _base_download(job)
    finally:
        with _jobs_lock:
            job["downloading"] = False
            if job.get("cancelRequested"):
                raise _DownloadCancelled()


def _wsl_ready(job, cmd):
    def probe(timeout):
        try:
            return subprocess.run([cmd, "info"], capture_output=True, timeout=timeout).returncode == 0
        except subprocess.TimeoutExpired:
            return False

    if probe(5):
        return
    _emit(job, "内置 Docker 尚未连接，正在启动 WSL 内置服务…")
    if _setup_command(job, ["/sbin/easycc-wsl-boot"], 20):
        raise RuntimeError("内置 Docker 启动脚本执行失败，请查看任务日志")
    deadline = time.monotonic() + 60
    progress = 60
    with _jobs_lock:
        job["waitingDocker"] = True
    try:
        while time.monotonic() < deadline:
            if job.get("cancelRequested"):
                raise _DownloadCancelled()
            if probe(min(4, max(.1, deadline - time.monotonic()))):
                _emit(job, "内置 Docker 已就绪，继续启动")
                return
            remaining = max(0, int(deadline - time.monotonic()))
            if remaining <= 0:
                break
            if remaining <= progress:
                _emit(job, "等待内置 Docker 就绪，剩余 %d 秒" % remaining)
                progress = remaining - 5
            time.sleep(1)
        _wsl_log_tail(job)
        raise RuntimeError("内置 Docker 启动超时，未重新下载或重建镜像。请查看任务日志")
    finally:
        _state_cache["t"] = 0
        with _jobs_lock:
            job["waitingDocker"] = False
            if job.get("cancelRequested"):
                raise _DownloadCancelled("已取消启动，不再等待内置 Docker")


def _wsl_image(job):
    _emit(job, "正在检查 Windows 内置 Docker 和环境镜像…")
    cmd = rt_bin()
    _wsl_ready(job, cmd)
    if job["kind"] != "build":
        inspect = subprocess.run([cmd, "image", "inspect", "easycc:latest"], capture_output=True, timeout=15)
        if not inspect.returncode:
            return
        if not any(msg in inspect.stderr.lower() for msg in (b"no such image", b"no such object")):
            raise RuntimeError("内置 Docker 镜像状态无法确认，未重新下载。请检查运行时连接")
    path = _download_for_import(job)
    _emit(job, "底包校验通过，正在导入 Docker，解压期间请勿退出…")
    args = [cmd, "import", "--platform", "linux/amd64", "--change",
            "ENV LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 DISPLAY=:1", "--change", "WORKDIR /projects",
            str(path), "easycc:latest"]
    if _setup_command(job, args, 900):
        raise RuntimeError("导入环境镜像失败，已保留校验过的底包")
    _emit(job, "环境镜像已就绪")


def _run_job(job):
    heavy = job["kind"] in ("runtime-setup", "start", "restart", "build", "project", "image-pull", "storage-move", "storage-clean") or (job["kind"] == "open-url" and ("easycc-" + job["env"]) not in running_names()[0])
    job["heavy"] = heavy
    if heavy:
        _queue_lock.acquire()
    try:
        with _jobs_lock:
            if job.get("state") == "cancelled":
                return
            job["state"] = "running"
        if not FAKE and job["kind"] in ("stop", "sleep", "restart", "rm"):
            _stop_phone(job["env"])
            _stop_lan(job["env"])
        if job["kind"] == "runtime-setup":
            job["code"] = _setup_runtime(job)
            return
        if job["kind"] == "cloud-push":
            job["code"] = _cloud_push(job)
            return
        if job["kind"] == "storage-move" and not FAKE:
            job["code"] = _storage_move(job)
            return
        if job["kind"] == "storage-clean" and not FAKE:
            job["code"] = _storage_clean(job)
            return
        if FAKE:
            return _fake_job(job)
        if job["kind"] == "image-pull":
            job["code"] = _pull_image(job)
            return
        if IS_WSL and heavy and job["kind"] in ("start", "restart", "open-url", "build") and runtime() == "docker":
            job["preparingImage"] = True
            try:
                _wsl_image(job)
            finally:
                job["preparingImage"] = False
            if job["kind"] == "build":
                job["code"] = 0
                return
        if job["kind"] in ("start", "restart", "open-url", "build") and runtime() == "vm":
            job["preparingImage"] = True
            try:
                ready = vm_ensure_image(job)
            finally:
                job["preparingImage"] = False
            if not ready or job["kind"] == "build":
                job["code"] = 0 if ready else 1
                return
            if heavy:
                ensure_vm_chrome(job)
        if job["kind"] == "open-url":
            if ("easycc-" + job["env"]) not in running_names()[0]:
                _emit(job, "▸ 环境没在运行，先启动")
                p = subprocess.Popen(["bash", CLI, "start", job["env"]], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     env=cli_env(), stdin=subprocess.DEVNULL, bufsize=1)
                for line in p.stdout:
                    _emit(job, line)
                if p.wait() != 0:
                    job["code"] = 1
                    return
                save_profile(job["env"], {"lastOpened": int(time.time())})
                refresh_exit(job["env"])
                time.sleep(3)   # 等桌面和浏览器起来
            _emit(job, "▸ 在环境浏览器中打开 %s" % job["arg"])
            code, out = rt_exec(job["env"], ["bash", "-c",
                'source /usr/local/lib/cbox/browser.sh; test "$(cbox_engine)" = "$0" || exit 26; '
                'exec /usr/local/bin/cbox-browser "$1"', configured_browser(job["env"]), job["arg"]], 30)
            if code == 26:
                out = "尚未启用所选浏览器，请先点击环境的地球图标完成切换"
            if out:
                _emit(job, out)
            job["code"] = code
            return
        if job["kind"] == "apply-net":
            code, out = rt_exec(job["env"], ["/usr/local/sbin/cbox-net", "apply"])
            for l in out.splitlines():
                _emit(job, l)
            job["code"] = code
            if code in (0, 3):
                refresh_exit(job["env"])
            gate_info(job["env"])
            return
        args = {"start": ["start", job["env"]], "stop": ["stop", job["env"]], "sleep": ["stop", job["env"]], "restart": ["restart", job["env"]],
                "rm": ["rm", job["env"], "--purge"], "build": ["build", "--arch", settings().get("arch", "amd64")],
                "project": ["project", job["env"], job["arg"]]}[job["kind"]]
        p = subprocess.Popen(["bash", CLI] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=cli_env(),
                             stdin=subprocess.DEVNULL, bufsize=1)
        for line in p.stdout:
            _emit(job, line)
        job["code"] = p.wait()
        if job["kind"] in ("start", "restart") and job["code"] == 0:
            save_profile(job["env"], {"lastOpened": int(time.time())})
            refresh_exit(job["env"])
    except _DownloadCancelled as exc:
        job["state"] = "cancelled"
        _emit(job, str(exc) or "下载已取消，再次启动可继续下载")
    except Exception as exc:  # noqa: BLE001
        _emit(job, "出错：%s" % exc)
        if job["kind"] == "runtime-setup":
            job["message"] = "运行时准备失败。请查看日志后重试。"
        job["code"] = 1
    finally:
        if job.get("state") != "cancelled":
            job["state"] = "done" if job["code"] == 0 else "failed"
        job["endedAt"] = job.get("endedAt") or time.time()
        _state_cache["t"] = 0
        if heavy:
            _queue_lock.release()


def _pull_image(job):
    """下载预构建的环境镜像（OCI 归档）→ 校验 → 载入运行时"""
    import hashlib
    import urllib.request
    st = settings()
    url, want = st.get("imageURL", ""), (st.get("imageSHA256") or "").lower()
    if not url:
        _emit(job, "没有设置镜像下载地址")
        return 1
    dest = os.path.join(BASE, "_image.tar")
    _emit(job, "▸ 下载 %s" % url)
    h = hashlib.sha256()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "easycc"}), timeout=60) as r, open(dest, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            got, last = 0, 0
            while True:
                c = r.read(1 << 20)
                if not c:
                    break
                f.write(c)
                h.update(c)
                got += len(c)
                if time.time() - last > 1.5:
                    last = time.time()
                    _emit(job, "  %s / %s%s" % (_mb(got), _mb(total) if total else "?", "（%d%%）" % (got * 100 // total) if total else ""))
    except Exception as exc:  # noqa: BLE001
        _emit(job, "下载失败：%s" % exc)
        return 1
    if want and h.hexdigest() != want:
        _emit(job, "校验失败：文件不完整或被篡改")
        os.remove(dest)
        return 1
    _emit(job, "▸ 载入镜像（几十秒）")
    rt = runtime()
    if rt != "container":
        if rt == "vm" and not vm_up():
            _emit(job, "▸ 启动 easyCC 虚拟机")
            r = subprocess.run(_vm_start_args(), capture_output=True, text=True, env=cli_env(), timeout=180)
            for l in (r.stdout + r.stderr).splitlines()[-3:]:
                _emit(job, "  " + l)
        # 我们发布的是 OCI 镜像包（索引套了一层），Docker / Podman 都统一先转成 docker load 格式
        conv = subprocess.Popen([sys.executable, "-B", os.path.join(os.path.dirname(HERE), "tools", "oci-to-docker.py"), dest,
                                 "--platform", "linux/" + settings().get("arch", "amd64")], stdout=subprocess.PIPE)
        p = subprocess.run([rt_bin(rt), "load"], stdin=conv.stdout, capture_output=True, text=True)
        conv.wait()
    else:
        cmd = [rt, "image", "load", "-i", dest] if rt == "container" else [rt, "load", "-i", dest]
        p = subprocess.run(cmd, capture_output=True, text=True)
    for l in (p.stdout + p.stderr).splitlines()[-5:]:
        _emit(job, l)
    os.remove(dest)
    if rt == "vm" and not p.returncode:
        return 0 if _verify_vm_import(job) else 1
    return p.returncode


def _mb(n):
    return "%.0f MB" % (n / 1048576.0) if n < 1 << 30 else "%.2f GB" % (n / 1073741824.0)


def _fake_job(job):
    steps = {"start": ["▸ 启动 easycc-%s" % job["env"], "▸ 等待网络自检…", "  [cbox-net] 防火墙已生效：直连外网全部拒绝", "  [cbox-net] 出口 IP：203.0.113.45", "▸ 管理后台已就绪"],
             "build": ["▸ 构建镜像 easycc:latest（linux/amd64，含 Kiteline）", "#5 [2/9] RUN apt-get update …", "#9 [6/9] RUN 安装 Kiteline …", "镜像构建完成"]}
    for l in steps.get(job["kind"], ["▸ %s" % job["title"]]):
        _emit(job, l)
        time.sleep(0.6)
    if job["kind"] == "open-url":
        _emit(job, "▸ 在环境浏览器中打开 %s" % job["arg"])
    if job["kind"] in ("start", "restart", "open-url"):
        _fake_running.add("easycc-" + job["env"])
        save_profile(job["env"], {"lastOpened": int(time.time())})
    elif job["kind"] in ("stop", "rm"):
        _fake_running.discard("easycc-" + job["env"])
        if job["kind"] == "rm":
            shutil.rmtree(inst_dir(job["env"]), ignore_errors=True)
    job["code"] = 0


def refresh_exit(name):
    """从环境里读出口信息存起来（列表里显示国家、IP）"""
    if FAKE:
        return
    code, out = rt_exec(name, ["cat", "/run/cbox/status.env"], 15)
    if code == 0:
        st = {}
        for line in out.splitlines():
            m = re.match(r"([A-Z_]+)=(.*)", line)
            if m:
                st[m.group(1)] = m.group(2).strip("'")
        save_profile(name, {"exit": {"ip": st.get("EXIT_IP", ""), "country": st.get("COUNTRY", ""), "location": st.get("LOCATION", ""),
                                     "timezone": st.get("TIMEZONE", ""), "at": int(time.time())}})


def jobs_payload():
    with _jobs_lock:
        js = sorted(_jobs.values(), key=lambda j: j["createdAt"], reverse=True)[:30]
        return [{"id": j["id"], "kind": j["kind"], "env": j["env"], "title": j["title"],
                 "canCancel": _can_cancel(j), "progress": j.get("progress"),
                 "preparingImage": bool(j.get("preparingImage")), "waitingDocker": bool(j.get("waitingDocker")), "state": j["state"], "code": j["code"],
                 "createdAt": j["createdAt"], "endedAt": j["endedAt"], "last": j["lines"][-1] if j["lines"] else ""} for j in js]


def job_detail(jid):
    with _jobs_lock:
        j = _jobs.get(jid)
        if not j:
            return None
        result = dict(j, lines=list(j["lines"]), canCancel=_can_cancel(j))
        if j["state"] == "queued":
            current = next((v for v in _jobs.values() if v["state"] == "running" and v.get("heavy")), None)
            if current:
                result["lines"] = ["正在等待「%s」完成" % current["title"]] + current["lines"][-1:]
                result["progress"] = current.get("progress")
        return result


# ---------------- 代理库与检测（在本机直接按协议握手）----------------

def proxies():
    return read_json(os.path.join(BASE, "proxies.json"), [])


def save_proxies(lst):
    os.makedirs(BASE, exist_ok=True)
    write_json(os.path.join(BASE, "proxies.json"), lst)


def _recv_exact(s, n):
    buf = b""
    while len(buf) < n:
        c = s.recv(n - len(buf))
        if not c:
            raise ConnectionError("代理服务器提前断开")
        buf += c
    return buf


def _socks_login(s, px):
    methods = b"\x02" if px.get("user") else b"\x00"
    s.sendall(b"\x05" + bytes([len(methods)]) + methods)
    ver, method = _recv_exact(s, 2)
    if ver != 5:
        raise ValueError("对方不是 SOCKS5 服务")
    if method not in methods:
        raise ValueError("代理不接受认证方式（多半要用户名密码）")
    if method == 2:
        u, p = px.get("user", "").encode(), px.get("pass", "").encode()
        s.sendall(b"\x01" + bytes([len(u)]) + u + bytes([len(p)]) + p)
        if _recv_exact(s, 2) != b"\x01\x00":
            raise ValueError("用户名或密码错误")


def check_udp(px):
    """Require a DNS reply through the same SOCKS peer as the NIC gateway."""
    if px.get("type") != "socks5" or px.get("relay"):
        raise ValueError("UDP 仅适用于单跳 SOCKS5")
    with socket.create_connection((px["host"], int(px["port"])), timeout=5) as control:
        _socks_login(control, px)
        control.sendall(bytes([5, 3, 0, 1]) + bytes(6))
        header = _recv_exact(control, 4)
        if header[:3] != bytes([5, 0, 0]) or header[3] not in (1, 4):
            raise ValueError("节点拒绝 UDP 中继")
        address = _recv_exact(control, 4 if header[3] == 1 else 16)
        port = int.from_bytes(_recv_exact(control, 2), "big")
        peer = control.getpeername()[0]
        if not port or (any(address) and address != socket.inet_pton(control.family, peer)):
            raise ValueError("UDP 需要与 SOCKS5 节点相同的中继地址")
        # SOCKS5 UDP header for 1.1.1.1:53. Never dial the resolver directly.
        prefix = bytes([0, 0, 0, 1, 1, 1, 1, 1, 0, 53])
        qid = secrets.token_bytes(2)
        question = b"\x07example\x03com\x00\x00\x01\x00\x01"
        query = qid + b"\x01\x00\x00\x01" + bytes(6) + question
        with socket.socket(control.family, socket.SOCK_DGRAM) as data:
            data.settimeout(5)
            data.connect((peer, port))
            data.send(prefix + query)
            answer = data.recv(4096)
        dns = answer[len(prefix):]
        if (not answer.startswith(prefix + qid) or len(dns) < 12 or not dns[2] & 128 or dns[3] & 15
                or dns[4:6] != b"\x00\x01" or dns[6:8] == bytes(2) or not dns[12:].startswith(question)
                or len(dns) < 12 + len(question) + 16):
            raise ValueError("UDP 探测未收到有效响应")


def _socks_address(host):
    # Match the NIC gateway. Numeric addresses must not be sent as domain names.
    import ipaddress
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        domain = host.encode("idna")
        if not 0 < len(domain) <= 255:
            raise ValueError("目标域名长度无效")
        return bytes([3, len(domain)]) + domain
    return bytes([1 if address.version == 4 else 4]) + address.packed


def _tunnel(px, host, port, timeout=10, *, is_relay=False):
    """经指定链路建立隧道。中转失败时绝不尝试直连落地或目标。"""
    t0 = time.monotonic()
    chained = px.get("relay")
    if chained:
        cbox_clash.trace("开始通过中转连接落地代理")
        s, _ = _tunnel(chained, px["host"], int(px["port"]), timeout, is_relay=True)
    else:
        cbox_clash.trace("连接中转入口" if is_relay else "连接代理入口")
        try:
            s = socket.create_connection((px["host"], int(px["port"])), timeout=timeout)
        except OSError as exc:
            cbox_clash.trace("入口连接失败 · " + cbox_clash.error_tag(exc))
            raise
    stage = "中转到落地" if chained else "中转入口" if is_relay else "代理入口"
    try:
        s.settimeout(timeout)
        if px.get("type", "socks5") == "socks5":
            cbox_clash.trace(stage + " · 等待 SOCKS5 握手")
            _socks_login(s, px)
            cbox_clash.trace(stage + " · SOCKS5 握手通过")
            stage = "落地到目标" if chained else "中转到落地" if is_relay else "代理到目标"
            s.sendall(bytes([5, 1, 0]) + _socks_address(host) + port.to_bytes(2, "big"))
            head = _recv_exact(s, 4)
            if head[0] != 5 or head[2] != 0 or head[3] not in (1, 3, 4):
                raise ValueError("SOCKS5 响应无效")
            if head[1] == 1:
                raise ValueError("SOCKS5 服务器通用故障（错误码 1）")
            if head[1] != 0:
                raise ValueError("代理拒绝连接（错误码 %d）" % head[1])
            n = 4 if head[3] == 1 else 16 if head[3] == 4 else _recv_exact(s, 1)[0]
            _recv_exact(s, n + 2)
        else:
            cbox_clash.trace(stage + " · HTTP CONNECT")
            req = "CONNECT %s:%d HTTP/1.1\r\nHost: %s:%d\r\n" % (host, port, host, port)
            if px.get("user"):
                req += "Proxy-Authorization: Basic %s\r\n" % base64.b64encode(("%s:%s" % (px["user"], px.get("pass", ""))).encode()).decode()
            s.sendall((req + "\r\n").encode())
            data = b""
            while b"\r\n\r\n" not in data:
                c = s.recv(4096)
                if not c:
                    raise ConnectionError("代理服务器提前断开")
                data += c
                if len(data) > 16384:
                    raise ValueError("响应过长")
            status = data.split(b"\r\n", 1)[0].split()[1:2]
            if status != [b"200"]:
                raise ValueError("用户名或密码错误" if status == [b"407"] else "HTTP 代理拒绝连接")
        if is_relay or px["host"] == "127.0.0.1":
            cbox_clash.trace(stage + " · 本地请求已受理，远端尚未确认")
        else:
            cbox_clash.trace(stage + " · 本段代理已接受请求")
        return s, int((time.monotonic() - t0) * 1000)
    except (OSError, ValueError) as exc:
        s.close()
        # Only errors generated by easyCC, never server text or exception arguments.
        label = str(exc)
        if not re.fullmatch(r"用户名或密码错误|SOCKS5 服务器通用故障（错误码 1）|代理拒绝连接（错误码 [0-9]{1,3}）|SOCKS5 响应无效|对方不是 SOCKS5 服务|代理不接受认证方式（多半要用户名密码）|HTTP 代理拒绝连接", label):
            label = cbox_clash.error_tag(exc)
        cbox_clash.trace(stage + " · " + label)
        if isinstance(exc, socket.timeout):
            raise ConnectionError(stage + " · 握手超时") from exc
        if isinstance(exc, OSError):
            hint = "未收到落地代理的握手回复，请检查中转能否访问落地端口及落地协议" if chained and stage == "中转到落地" else "握手期间连接断开"
            raise ConnectionError(stage + " · " + hint) from exc
        raise ValueError(stage + " · " + str(exc)) from exc


def download_speed(px):
    """1 MiB HTTPS 样本，包含首字节等待，不含握手。测速失败单独显示。"""
    import http.client
    import ssl
    host, size = "speed.cloudflare.com", 1048576
    sock, ms = _tunnel(px, host, 443, timeout=7)
    with sock, ssl.create_default_context().wrap_socket(sock, server_hostname=host) as conn:
        start = time.monotonic()
        conn.sendall(("GET /__down?bytes=%d HTTP/1.1\r\nHost: %s\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n" % (size, host)).encode())
        with http.client.HTTPResponse(conn) as res:
            res.begin()
            if res.status != 200:
                raise ValueError("测速站响应 %d" % res.status)
            got = 0
            while got < size:
                remaining = 10 - (time.monotonic() - start)
                if remaining <= 0:
                    raise TimeoutError
                conn.settimeout(remaining)
                data = res.read1(min(65536, size - got))
                if not data:
                    raise ValueError("测速样本不完整")
                got += len(data)
    return ms, round(got * 8 / max(0.001, time.monotonic() - start) / 1e6, 2)


def _relay_failure(worker):
    if not worker:
        return ""
    # The kernel writes its warning on a different pipe from the SOCKS stream.
    if not worker.relay_error:
        worker.relay_failed.wait(.12)
    if worker.relay_error:
        cbox_clash.trace(worker.relay_error + "，停止重复探测")
    return worker.relay_error


def _verify_https(route, worker=None, *, fixed_target=False):
    import ssl
    context = ssl.create_default_context()
    # Match Mihomo's default TLS host, then try an IP without local DNS.
    targets = ("www.gstatic.com",) if fixed_target else ("www.gstatic.com", "1.1.1.1")
    for target in targets:
        cbox_clash.trace("校验 HTTPS · " + target)
        start = time.monotonic()
        try:
            sock, _ = _tunnel(route, target, 443, timeout=7)
            with sock, context.wrap_socket(sock, server_hostname=target):
                cbox_clash.trace("HTTPS 证书验证通过 · " + target)
                return int((time.monotonic() - start) * 1000)
        except (OSError, ValueError) as exc:
            if _relay_failure(worker):
                raise
            cbox_clash.trace("HTTPS 验证失败 · " + target + " · " + cbox_clash.error_tag(exc))
            if (target == targets[-1] or isinstance(exc, ssl.SSLCertVerificationError)
                    or "用户名或密码错误" in str(exc)):
                raise


def _landing_greeting(relay, landing):
    """Measure just the SOCKS5 method negotiation, stopping before authentication."""
    start = time.monotonic()
    sock, _ = _tunnel(relay, landing["host"], landing["port"], timeout=7, is_relay=True)
    with sock:
        method = 2 if landing["authenticated"] else 0
        sock.sendall(bytes([5, 1, method]))
        if _recv_exact(sock, 2) != bytes([5, method]):
            raise ValueError("落地未接受 SOCKS5 认证方式")
    return int((time.monotonic() - start) * 1000)


def test_relay(key, node_doh=None, *, on_start=None, landing=None):
    """Standalone tests never send landing credentials or issue a save ticket."""
    if not isinstance(key, str) or (node_doh is not None and type(node_doh) is not bool):
        return {"ok": False, "message": cbox_clash.MISSING}
    try:
        host = cbox_clash.reference(key)["host"]
        with cbox_clash.activate(host, diagnose=True, node_doh=node_doh, on_start=on_start) as (relay, worker):
            if not worker or not relay:
                return {"ok": False, "message": cbox_clash.MISSING}
            try:
                if landing is not None:
                    latency = _landing_greeting(relay, landing)
                elif on_start:
                    latency = _verify_https(relay, worker, fixed_target=True)
                else:
                    latency = _verify_https(relay, worker)
            except (OSError, ValueError):
                failed = "未收到落地 SOCKS5 握手确认" if landing else "中转未通过 HTTPS 验证"
                return {"ok": False, "message": worker.relay_error or failed}
            return {"ok": True, "latency": latency}
    except (OSError, ValueError):
        return {"ok": False, "message": "独立节点不可用，请刷新节点"}


_probe_slots = threading.BoundedSemaphore(3)
_probe_lock = threading.Lock()
_probe_workers = {}
_probe_stopped = {}


def relay_latency(body, *, stop=False):
    """Use a fixed TLS target or the saved SOCKS5 address, never a supplied host."""
    batch = body.get("batch") if isinstance(body, dict) else None
    if not isinstance(batch, str) or not re.fullmatch("[0-9a-f]{32}", batch):
        return {"ok": False, "message": "无效的测速任务"}
    cancelled = {"ok": False, "message": "测速已取消"}
    if stop:
        with _probe_lock:
            # A request from the browser may still be arriving after cancellation.
            _probe_stopped[batch] = time.monotonic()
            if len(_probe_stopped) > 128:
                del _probe_stopped[next(iter(_probe_stopped))]
            targets = [p for p, owner in _probe_workers.items() if owner == batch]
        for proc in targets:
            try:
                proc.terminate()
            except OSError:
                pass
        return {"ok": True}
    if not _probe_slots.acquire(timeout=2):
        return {"ok": False, "message": "测速繁忙，请稍后重测"}
    worker = None

    def register(proc):
        nonlocal worker
        with _probe_lock:
            if batch in _probe_stopped:
                raise ValueError("cancelled")
            worker = proc
            _probe_workers[proc] = batch

    try:
        with _probe_lock:
            if batch in _probe_stopped:
                return cancelled
        landing = None
        if "proxyId" in body:
            proxy = next((p for p in proxies() if p["id"] == body["proxyId"]), None)
            if not proxy or proxy.get("type") != "socks5":
                return {"ok": False, "message": "找不到已保存的 SOCKS5 落地代理"}
            landing = dict(host=proxy["host"], port=int(proxy["port"]), authenticated=bool(proxy.get("user")))
        result = test_relay(body.get("relayId"), body.get("nodeDoh"), on_start=register, landing=landing)
        with _probe_lock:
            return cancelled if batch in _probe_stopped else result
    finally:
        with _probe_lock:
            _probe_workers.pop(worker, None)
        _probe_slots.release()


def check_proxy(px, verify_tls=False):
    try:
        with cbox_clash.activate((px.get("relay") or {}).get("host"), diagnose=True,
                                 node_doh=px.get("nodeDoh")) as (relay, worker):
            if relay:
                px = dict(px, relay=relay)
            result = _check_proxy(px, worker)
            if not result["ok"] and worker and worker.relay_error:
                result["error"] = worker.relay_error
            if verify_tls and not FAKE and not result.get("mbps"):
                # A failed geolocation lookup is not proof that the route is down.
                # Verify HTTPS over the same full chain, never via a direct connection.
                if not result["ok"] and (worker and worker.relay_error or "用户名或密码错误" in result["error"]):
                    return result
                try:
                    latency = _verify_https(px, worker)
                    if not result["ok"]:
                        result.update(ok=True, error="", latency=latency, ip="出口未知",
                                      country="", countryName="", city="", timezone="", isp="")
                except (OSError, ValueError) as exc:
                    cbox_clash.trace("整条链路 HTTPS 验证失败 · " + cbox_clash.error_tag(exc))
                    if str(exc) == "落地到目标 · SOCKS5 服务器通用故障（错误码 1）":
                        result.update(ok=False, error=str(exc))
                    elif result["ok"]:
                        result.update(ok=False, error="HTTPS 连接验证失败，请检查代理或中转")
            return result
    except (OSError, ValueError):
        return {"ok": False, "error": "独立中转不可用，请检查本机节点或重新选择", "at": int(time.time())}


def _check_proxy(px, worker=None):
    """检测代理：能否连通、延迟、出口 IP、国家 / 城市 / 时区 / 运营商 / 是否机房"""
    if FAKE:
        time.sleep(0.8)
        ok = not px["host"].startswith("10.")
        return {"ok": ok, "latency": 180 + len(px["host"]) * 7, "ip": "203.0.113.%d" % (40 + len(px["host"]) % 50), "country": "US",
                "countryName": "United States", "city": "Los Angeles", "timezone": "America/Los_Angeles", "isp": "Example Hosting LLC",
                "hosting": True, "error": "" if ok else "连接超时", "at": int(time.time())}
    res = {"ok": False, "at": int(time.time())}
    try:
        cbox_clash.trace("开始 HTTPS 下载测速")
        ms, speed = download_speed(px)
        cbox_clash.trace("HTTPS 测速通过 · %.2f Mbps" % speed)
        res.update(ok=True, latency=ms, mbps=speed, error="")
    except Exception as exc:
        if _relay_failure(worker):
            return dict(res, error=worker.relay_error)
        cbox_clash.trace("测速失败 · " + cbox_clash.error_tag(exc))
        res["speedError"] = "无法完成 HTTPS 下载测速"
    try:
        cbox_clash.trace("开始查询出口信息")
        s, ms = _tunnel(px, "ip-api.com", 80, timeout=6)
        import http.client
        with s, http.client.HTTPResponse(s) as response:
            s.sendall(b"GET /json/?fields=status,message,query,country,countryCode,city,timezone,isp,org,hosting,proxy HTTP/1.1\r\n"
                      b"Host: ip-api.com\r\nConnection: close\r\nUser-Agent: easyCC\r\n\r\n")
            response.begin()
            body = json.loads(response.read(65536))
        if not body.get("query"):
            raise ValueError("出口查询失败")
        res.update(ok=True, latency=res.get("latency", ms), ip=body.get("query", ""), country=body.get("countryCode", ""), countryName=body.get("country", ""),
                   city=body.get("city", ""), timezone=body.get("timezone", ""), isp=body.get("isp", "") or body.get("org", ""),
                   hosting=bool(body.get("hosting")), error="")
    except ConnectionRefusedError:
        res["error"] = "连接被拒绝：地址或端口不对，或代理没开"
    except socket.timeout:
        res["error"] = "连接超时：代理不通或被墙"
    except socket.gaierror:
        res["error"] = "域名解析失败：代理地址写错了"
    except Exception as exc:  # noqa: BLE001
        res["error"] = str(exc) or type(exc).__name__
    cbox_clash.trace("出口查询通过" if res.get("ip") else "出口查询未完成")
    if res["ok"]:
        res.update(error="")
        res.setdefault("ip", "出口未知")
        for key in ("country", "countryName", "city", "timezone", "isp"):
            res.setdefault(key, "")
    return res


def add_proxies(text, name="", group=""):
    """一行一个：socks5://user:pass@host:port、http://…、host:port:user:pass、host:port"""
    lst = proxies()
    added, bad = 0, []
    for raw in str(text).splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "://" in line:
            try:
                u = urlsplit(line)
                if u.scheme not in ("http", "socks5", "socks5h") or not u.port or u.path or u.query or u.fragment:
                    raise ValueError
                p = parse_proxy(line)
            except ValueError:
                bad.append("地址格式无效")
                continue
        else:
            parts = line.split(":")
            if len(parts) in (2, 4):
                p = {"type": "socks5", "host": parts[0], "port": parts[1], "user": parts[2] if len(parts) == 4 else "",
                     "pass": parts[3] if len(parts) == 4 else ""}
            else:
                bad.append("格式无效")
                continue
        try:
            p["port"] = int(p["port"])
        except (TypeError, ValueError):
            bad.append("格式无效")
            continue
        if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", p["host"]) or not 1 <= p["port"] <= 65535:
            bad.append("格式无效")
            continue
        lst.append(dict(p, id=uuid.uuid4().hex[:8], name=name if (name and added == 0) else "", group=group, check={}, createdAt=int(time.time())))
        added += 1
    save_proxies(lst)
    return {"ok": added > 0, "added": added, "bad": bad,
            "message": "已添加 %d 个代理%s" % (added, "，%d 行格式不对" % len(bad) if bad else "")}


def proxy_public(p):
    q = dict(p)
    q["hasPass"] = bool(q.pop("pass", ""))
    q["usedBy"] = [n for n in env_names() if p["id"] in [read_json(os.path.join(inst_dir(n), "profile.json"), {}).get(k) for k in ("proxyId", "relayId")]]
    return q


def import_proxies(body):
    import cbox_import
    try:
        source = body.get("source")
        if source == "local":
            nodes, skipped = cbox_import.local_clash()
        else:
            text = cbox_import.download(body["url"].strip()) if source == "url" else body["text"]
            nodes, skipped = cbox_import.parse(text)
    except Exception:
        return {"ok": False, "message": "找不到本机 Clash 监听端口，请检查混合端口" if body.get("source") == "local"
                else "导入失败，请检查 HTTPS 地址、文件格式或大小（最多 2 MiB）"}
    with _write_lock:
        lst = proxies()
        seen = {build_proxy(p) for p in lst}
        count = 0
        for node in nodes:
            url = build_proxy(node)
            if url in seen:
                continue
            seen.add(url)
            lst.append(dict(node, id=uuid.uuid4().hex[:8], createdAt=int(time.time()), check={},
                            group=str(body.get("group", ""))[:60] or "导入"))
            count += 1
        if count:
            save_proxies(lst)
    message = "已导入 %s 个，重复 %s 个" % (count, len(nodes) - count)
    if skipped:
        message += "。已跳过 " + "、".join("%s × %s" % item for item in list(skipped.items())[:12])
    if not nodes:
        message += "。可在 Clash 中加载订阅，再选择本机 Clash 中转"
    return {"ok": bool(nodes), "added": count, "message": message}


def linked_proxy(p, library):
    if not p.get("relayId"):
        return dict(p)
    if p["relayId"].startswith(cbox_clash.PREFIX):
        return dict(p, relay=cbox_clash.reference(p["relayId"]))
    first = library.get(p["relayId"])
    if not first or first.get("relayId") or first["id"] == p["id"]:
        raise ValueError("中转节点不可用，请重新选择")
    return dict(p, relay=first)


def test_route(body):
    name = body.get("env", "")
    if name and name not in env_names():
        return {"ok": False, "error": "找不到环境"}
    b = dict(body)
    errors, px = validate_env_body(b, False)
    if errors or b.get("offline"):
        return {"ok": False, "error": "，".join(errors) or "网卡已离线"}
    try:
        outgoing = parse_proxy(proxy_url_from(b, px, name))
        first = str(b.get("relay", "")).strip()
        if first:
            if "://" not in first:
                first = "socks5://" + first
            if "***@" in first:
                old = read_env(os.path.join(inst_dir(name), "conf/config.env")).get("RELAY_URL", "")
                if re.sub(r"(//[^:/@]*:)[^@]*@", r"\1***@", old) != first:
                    raise ValueError
                first = old
            outgoing["relay"] = parse_proxy(first)
        return check_proxy(outgoing)
    except ValueError:
        return {"ok": False, "error": "请检查中转地址和密码"}


_proxy_tests = {}


def test_proxy_edit(body):
    prepared = update_proxy(body, preview=True)
    if not prepared["ok"]:
        cbox_clash.trace("代理配置检查未通过")
        return prepared
    route, key = prepared["route"], prepared["key"]
    result = check_proxy(route, verify_tls=True)
    if not result["ok"]:
        return {"ok": False, "message": result.get("error") or "代理连接失败"}
    if route.get("udp"):
        try:
            cbox_clash.trace("测试落地 UDP 转发")
            check_udp(route)
        except (OSError, ValueError):
            return {"ok": False, "message": "UDP 测试失败，请检查同地址中继和 UDP 转发，或取消勾选"}
        result["udp"] = True
    token = secrets.token_urlsafe(24)
    with _write_lock:
        now = time.monotonic()
        for old in list(_proxy_tests):
            if _proxy_tests[old][0] <= now:
                del _proxy_tests[old]
        if len(_proxy_tests) >= 128:
            del _proxy_tests[next(iter(_proxy_tests))]
        _proxy_tests[token] = (now + 300, key, result)
    return {"ok": True, "check": result, "testToken": token}


def update_proxy(body, *, preview=False):
    with _write_lock:
        lst = proxies()
        p = next((p for p in lst if p["id"] == body.get("id")), None)
        if not p:
            return {"ok": False, "message": "代理已删除，请刷新"}
        new = dict(p)
        for key in ("name", "group", "type", "host", "user"):
            if key in body:
                new[key] = str(body[key]).strip()
        try:
            new["port"] = int(body.get("port", p["port"]))
        except (ValueError, TypeError):
            return {"ok": False, "message": "端口应为 1 到 65535 之间的整数"}
        if body.get("clearPassword"):
            new["pass"] = ""
        elif body.get("pass"):
            new["pass"] = str(body["pass"])
        elif p.get("pass") and any(new[k] != p[k] for k in ("host", "port", "type", "user")):
            return {"ok": False, "message": "连接目标或账号已改变，请重新填写密码或勾选清除密码"}
        if new.get("pass") and not new.get("user"):
            return {"ok": False, "message": "请输入用户名或清除密码"}
        errors, _ = validate_env_body({"proxy": new}, False)
        if errors:
            return {"ok": False, "message": errors[0]}
        library = {item["id"]: item for item in lst}
        new["relayId"] = body.get("relayId", p.get("relayId", "")) or ""
        if new["relayId"]:
            if not isinstance(new["relayId"], str) or any(item.get("relayId") == p["id"] for item in lst):
                return {"ok": False, "message": "该节点已经是中转，不能再串接上游"}
            try:
                first = linked_proxy(new, library)["relay"]
                if (first["host"], first["port"]) == (new["host"], new["port"]):
                    raise ValueError("中转和落地不能是同一地址")
            except ValueError as exc:
                return {"ok": False, "message": str(exc)}
        marker, prior_doh, node_doh = None, None, body.get("nodeDoh")
        if new["relayId"].startswith(cbox_clash.PREFIX):
            chosen = cbox_clash.nodes().get(new["relayId"])
            if not chosen or not cbox_clash.core():
                return {"ok": False, "message": cbox_clash.MISSING}
            new["relayName"] = chosen["name"]
            if cbox_clash.can_set_dns(chosen):
                marker = cbox_clash.dns_marker(chosen)
                prior_doh = marker.is_file()
                if node_doh is None:
                    node_doh = prior_doh
        else:
            new.pop("relayName", None)
        if "udp" in body:
            if not isinstance(body["udp"], bool):
                return {"ok": False, "message": "UDP 选项格式无效"}
            new["udp"] = body["udp"]
        if new.get("udp") and (new["type"] != "socks5" or new["relayId"]):
            return {"ok": False, "message": "UDP 仅适用于单跳 SOCKS5"}
        route = linked_proxy(new, library)
        if node_doh is not None:
            if marker is None or type(node_doh) is not bool:
                return {"ok": False, "message": "节点 DNS 选项无效，请刷新节点"}
            route["nodeDoh"] = node_doh
        # Bind the short-lived proof to both hops, including stored passwords.
        key = hashlib.sha256(json.dumps([p["id"], build_proxy(p), p.get("relayId"), p.get("udp"),
                                        build_proxy(new), new["relayId"], new.get("udp"), cbox_clash.native_enabled(), prior_doh, node_doh,
                                        build_proxy(route["relay"]) if route.get("relay") else ""]).encode()).digest()
        if preview:
            return {"ok": True, "route": route, "key": key}
        proof = _proxy_tests.pop(str(body.get("testToken", "")), None)
        if not proof or proof[0] <= time.monotonic() or key != proof[1]:
            return {"ok": False, "message": "请先测试当前配置，测试结果有效期为 5 分钟"}
        udp_changed = bool(p.get("udp")) != bool(new.get("udp"))
        if "udp" not in p and new.get("udp") is False:
            udp_changed = any(read_env(os.path.join(inst_dir(n), "conf/config.env")).get("SOCKS_UDP") == "1"
                              for n in proxy_public(p)["usedBy"])
        changed = build_proxy(new) != build_proxy(p) or new["relayId"] != p.get("relayId", "") or udp_changed or node_doh != prior_doh
        bound = proxy_public(p)["usedBy"] if changed else []
        if any(active_job(n) for n in bound):
            return {"ok": False, "message": "关联环境有任务正在进行，请稍后保存"}
        configs = {}
        for name in bound:
            path = os.path.join(inst_dir(name), "conf", "config.env")
            conf = read_env(path)
            if not conf.get("PROXY_URL") or conf["PROXY_URL"] == "offline":
                continue
            profile = read_json(os.path.join(inst_dir(name), "profile.json"), {})
            is_exit = profile.get("proxyId") == p["id"]
            edits = {"PROXY_URL" if is_exit else "RELAY_URL": build_proxy(new)}
            if is_exit and (new["relayId"] or p.get("relayId")):
                edits["RELAY_URL"] = build_proxy(route["relay"]) if new["relayId"] else ""
            if is_exit and (udp_changed or ("udp" in new and not new["udp"])):
                edits["SOCKS_UDP"] = "1" if new["udp"] and not edits.get("RELAY_URL", conf.get("RELAY_URL")) else "0"
            if edits.get("SOCKS_UDP", conf.get("SOCKS_UDP")) == "1" and (new["type"] != "socks5" or edits.get("RELAY_URL")):
                return {"ok": False, "message": "请先关闭 %s 网卡的 UDP 转发" % name}
            configs[name] = (path, edits, {k: conf.get(k, "") for k in edits}, is_exit)
        new["check"] = proof[2]
        if changed:
            for item in lst:
                if item.get("relayId") == p["id"]:
                    item["check"] = {}
        running = running_names()[0] if configs else set()
        written = []
        try:
            for name, (path, edits, old, _) in configs.items():
                update_env(path, edits)
                written.append((path, old))
            p.update(new)
            if node_doh != prior_doh:
                if node_doh:
                    marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    cbox_clash._atomic_text(marker, "doh")
                else:
                    marker.unlink(missing_ok=True)
            save_proxies(lst)
        except OSError:
            if node_doh != prior_doh and marker.is_file() != prior_doh:
                if prior_doh:
                    cbox_clash._atomic_text(marker, "doh")
                else:
                    marker.unlink(missing_ok=True)
            for path, old in written:
                update_env(path, old)
            return {"ok": False, "message": "保存失败，请检查磁盘和文件权限"}
        restarted = []
        for name in configs:
            save_profile(name, {"exit": {}, **({"relayId": new["relayId"]} if configs[name][3] else {})})
            if "easycc-" + name in running:
                start_job("restart", name)
                restarted.append(name)
        return {"ok": True, "message": "代理已更新" + ("，正在重启 " + "、".join(restarted) if restarted else ""),
                "changed": changed, "restarted": restarted}


def check_proxies(ids):
    lst = proxies()
    targets = [p for p in lst if p["id"] in ids] if ids else lst
    results = {}
    library = {p["id"]: p for p in lst}

    def key(p, lib):
        first = lib.get(p.get("relayId"))
        return build_proxy(p), p.get("relayId"), build_proxy(first) if first else None

    def one(p):
        try:
            results[p["id"]] = check_proxy(linked_proxy(p, library))
        except ValueError:
            results[p["id"]] = {"ok": False, "at": int(time.time()), "error": "中转不可用"}
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(one, targets))
    originals = {p["id"]: key(p, library) for p in targets}
    with _write_lock:
        lst = proxies()
        current = {p["id"]: p for p in lst}
        for p in lst:
            if p["id"] in results and key(p, current) == originals[p["id"]]:
                p["check"] = results[p["id"]]
        save_proxies(lst)
    return {"ok": True, "results": results}


# ---------------- 导出 / 导入 ----------------

_downloads = {}   # 一次性下载链接：id → (文件, 下载名, 过期时间)
_imports = {}     # 上传待确认的导入：id → (文件, 清单)


def export_env_api(name, b):
    info = env_info(name)
    conf = read_env(os.path.join(inst_dir(name), "conf", "config.env"))
    out_dir = os.path.join(BASE, "_exports")
    os.makedirs(out_dir, exist_ok=True)
    os.chmod(out_dir, 0o700)
    fname = "%s-%s.cbox" % (name, time.strftime("%Y%m%d-%H%M"))
    out = os.path.join(out_dir, uuid.uuid4().hex + ".cbox")
    try:
        r = cbox_transfer.export_env(info, conf, os.path.join(inst_dir(name), "home"), out,
                                     with_login=b.get("withLogin", True) is not False, with_password=b.get("withPassword", True) is not False)
    except OSError as exc:
        return {"ok": False, "message": "导出失败：%s" % exc}
    did = secrets.token_urlsafe(16)
    _downloads[did] = (out, fname, time.time() + 300)
    return {"ok": True, "url": "/download/" + did, "filename": fname, "files": r["files"], "bytes": r["bytes"], "archive": r["archive"],
            "warning": "环境正在运行：浏览器正在写的数据可能不完整，最好先停止再导出" if info["status"] == "running" else ""}


def unique_name(name):
    base = re.sub(r"[^A-Za-z0-9_-]", "-", name or "env")[:34] or "env"
    if not os.path.exists(inst_dir(base)):
        return base
    for i in range(2, 100):
        if not os.path.exists(inst_dir("%s-%d" % (base, i))):
            return "%s-%d" % (base, i)
    return base + "-" + uuid.uuid4().hex[:4]


def import_inspect(path):
    try:
        m = cbox_transfer.read_manifest(path)
    except ValueError as exc:
        os.remove(path)
        return {"ok": False, "message": str(exc)}
    tid = uuid.uuid4().hex[:12]
    _imports[tid] = (path, m, time.time() + 1800)
    px = parse_proxy(m.get("proxy", ""))
    return {"ok": True, "tmp": tid, "offline": m.get("proxy") == "offline", "name": m["name"], "suggestedName": unique_name(m["name"]), "kind": m.get("kind", "dev"),
            "group": m.get("group", ""), "note": m.get("note", ""), "path": m.get("path", ""), "pathExists": os.path.isdir(m.get("path", "")),
            "proxy": {"type": px["type"], "host": px["host"], "port": px["port"], "user": px["user"]}, "needPassword": bool(px["user"]) and not px["pass"],
            "withLogin": m.get("withLogin"), "files": m["homeFiles"], "bytes": m["homeBytes"], "exportedAt": m.get("exportedAt"), "exit": m.get("exit") or {}}


def import_commit(b):
    item = _imports.get(b.get("tmp", ""))
    if not item:
        return {"ok": False, "message": "上传的文件已过期，请重新选择"}
    path, m, _ = item
    px = parse_proxy(m.get("proxy", ""))
    if b.get("pass"):
        px["pass"] = b["pass"]
    st = m.get("settings") or {}
    kind = m.get("kind", "dev")
    body = {"offline": m.get("proxy") == "offline", "name": str(b.get("name", "")).strip(), "kind": kind, "dir": str(b.get("dir", "")).strip(), "proxy": px,
            "group": m.get("group", ""), "note": m.get("note", ""), "expectIP": st.get("expectIP", ""), "tzOverride": st.get("tzOverride", ""),
            "hardwarePreset": st.get("hardwarePreset", "custom"),
            "acceptLanguage": st.get("acceptLanguage", ""), "screen": st.get("screen", ""), "cpus": st.get("cpus", ""), "memory": st.get("memory", ""),
            "autostartBrowser": st.get("autostartBrowser", True)}
    if kind == "dev" and body["dir"]:
        os.makedirs(os.path.expanduser(body["dir"]), exist_ok=True)
    r = create_env(body)
    if not r.get("ok"):
        return r
    name = r["name"]
    try:
        n = cbox_transfer.extract_home(path, os.path.join(inst_dir(name), "home"))
    except (OSError, tarfile_error()) as exc:
        return {"ok": False, "message": "环境已创建，但恢复用户数据失败：%s" % exc}
    prof = {"exit": m.get("exit") or {}, "importedAt": int(time.time())}
    if b.get("tmp") in _cloud_pending:
        cname, ver = _cloud_pending.pop(b["tmp"])
        taken = any(n != name and (read_json(os.path.join(inst_dir(n), "profile.json"), {}).get("cloudName") or n) == cname for n in env_names())
        if taken:
            # 本机已有环境对应这个云端条目：恢复出来的副本以后单独同步（用它自己的名字），两边不互相覆盖
            prof.update(cloudName=name, cloudVersion=0, restoredFromCloud=True)
        else:
            prof.update(cloudName=cname, cloudVersion=ver, cloudSyncedAt=int(time.time()), restoredFromCloud=True)
    save_profile(name, prof)
    _imports.pop(b["tmp"], None)
    try:
        os.remove(path)
    except OSError:
        pass
    if b.get("startNow"):
        start_job("start", name)
    return {"ok": True, "name": name, "message": "已%s环境 %s（恢复了 %d 个文件）" % ("从云端恢复" if prof.get("restoredFromCloud") else "导入", name, n)}


def tarfile_error():
    import tarfile
    return tarfile.TarError


def cleanup_transfers():
    now = time.time()
    for store in (_downloads, _imports):
        for k, v in list(store.items()):
            if v[-1] < now:
                store.pop(k, None)
                try:
                    os.remove(v[0])
                except OSError:
                    pass


# ---------------- 本机辅助：选文件夹、开终端 ----------------

def pick_folder(start="", title="选择项目目录"):
    if IS_WSL:
        # Windows 自带的选择文件夹窗口（经 WSL 互操作调 PowerShell），选好换成 WSL 路径
        ps = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        if os.path.exists(ps):
            p = subprocess.run([ps, "-NoProfile", "-STA", "-Command",
                                "Add-Type -AssemblyName System.Windows.Forms;$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
                                "$d.Description='%s';" % title.replace("'", "") + "if($d.ShowDialog() -eq 'OK'){[Console]::OutputEncoding=[Text.Encoding]::UTF8;$d.SelectedPath}"],
                               capture_output=True, text=True, timeout=600)
            path = p.stdout.strip()
            return {"ok": bool(path), "path": host_path(path), "message": "" if path else "已取消"}
    if FAKE:
        return {"ok": True, "path": os.path.expanduser("~/code/new-project")}
    if IS_MAC:
        script = 'POSIX path of (choose folder with prompt "%s"%s)' % (title.replace('"', ""), 
            ' default location POSIX file "%s"' % start.replace('"', "") if start and os.path.isdir(start) else "")
        p = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
        return {"ok": p.returncode == 0, "path": p.stdout.strip().rstrip("/"), "message": "" if p.returncode == 0 else "已取消"}
    if shutil.which("zenity"):
        p = subprocess.run(["zenity", "--file-selection", "--directory", "--title=" + title], capture_output=True, text=True)
        return {"ok": p.returncode == 0, "path": p.stdout.strip(), "message": "" if p.returncode == 0 else "已取消"}
    return {"ok": False, "message": "这台电脑不支持弹出选择窗口，请直接填路径"}


def open_terminal(name, what):
    if IS_WSL and not FAKE:
        # A semicolon in a shell string is a new tab to Windows Terminal.
        # Pass only individual, validated arguments to the system console.
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or what not in ("shell", "claude"):
            return {"ok": False, "message": "无效的终端请求"}
        if "easycc-" + name not in running_names()[0]:
            return {"ok": False, "message": "请先启动环境"}
        args = ["/mnt/c/Windows/System32/cmd.exe", "/d", "/c", "start", "", "wsl.exe",
                "-d", "easyCC", "-u", "root", "--exec", "/usr/bin/docker", "exec", "-it",
                "-u", "dev", "-w", "/workspace", "easycc-" + name]
        if what == "claude":
            args += ["tmux", "new-session", "-A", "-s", "claude", "-c", "/workspace",
                     "--", "/usr/local/bin/cbox-claude"]
        else:
            args += ["bash", "-l"]
        try:
            subprocess.run(args, cwd="/mnt/c/", timeout=8, check=True, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return {"ok": False, "message": "Windows 终端启动失败，请检查 WSL 互操作"}
        return {"ok": True, "message": "已请求打开环境终端"}
    # 新开的终端用的是系统环境，找不到 App 自带的运行时：把路径等一起带上
    env = cli_env()
    pre = "export PATH=%s EASYCC_HOME=%s%s; clear; " % (shq(env.get("PATH", "")), shq(BASE),
                                                      (" EASYCC_RUNTIME=%s" % shq(env["EASYCC_RUNTIME"])) if env.get("EASYCC_RUNTIME") else "")
    cmd = pre + "%s %s %s" % (shq(CLI), "claude" if what == "claude" else "shell", name)
    if FAKE:
        return {"ok": True, "message": "（演示）在终端里运行：easycc %s %s" % (what, name)}
    if IS_MAC:
        osa = 'tell application "Terminal" to do script "%s"\ntell application "Terminal" to activate' % cmd.replace("\\", "\\\\").replace('"', '\\"')
        subprocess.Popen(["osascript", "-e", osa])
        return {"ok": True, "message": "已在终端里打开"}
    for term in (["x-terminal-emulator", "-e"], ["gnome-terminal", "--"], ["konsole", "-e"], ["xterm", "-e"]):
        if shutil.which(term[0]):
            subprocess.Popen(term + ["bash", "-lc", cmd + "; exec bash"], env=cli_env())
            return {"ok": True, "message": "已在终端里打开"}
    return {"ok": False, "message": "没找到终端程序，请手动运行：easycc %s %s" % (what, name)}


def open_vscode(name):
    if FAKE:
        return {"ok": True, "message": "（演示）已用 VS Code 打开"}
    if IS_WSL:
        import cbox_vscode
        if "easycc-" + name not in running_names()[0]:
            return {"ok": False, "message": "请先启动环境"}
        port = read_env(os.path.join(inst_dir(name), "meta.env")).get("SSH_PORT")
        return cbox_vscode.windows_open(name, BASE, port)
    if IS_MAC and runtime() == "vm":
        import cbox_vscode
        editor = "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"
        if os.path.isfile(editor) and "easycc-" + name in running_names()[0]:
            try:
                cbox_vscode.prepare(name, editor)
            except (OSError, KeyError, ValueError, subprocess.SubprocessError):
                # The installed Remote-SSH extension can still perform its own setup.
                pass
    p = subprocess.run(["bash", CLI, "code", name], capture_output=True, text=True, env=cli_env(), timeout=30)
    return {"ok": p.returncode == 0, "message": "已用 VS Code / Cursor 打开" if p.returncode == 0 else (p.stderr or p.stdout).strip()[-200:]}


def system_info():
    rt = runtime()
    _, err = running_names()
    image = False
    if FAKE:
        image = True
    elif rt == "vm":
        image = None if err else _vm_image_status()
    elif rt and not err:
        try:
            image = subprocess.run([rt_bin(rt), "image", "inspect", "easycc:latest"], capture_output=True, timeout=10).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
    return {"wsl": IS_WSL, "setup": runtime_plan(rt, err), "runtime": "演示模式" if FAKE else rt, "runtimeSetting": settings().get("runtime", "auto"), "runtimeError": err, "image": image,
            "vmStopped": _vm_stopped_reason() if rt == "vm" and not FAKE else "",
            "arch": settings().get("arch", "amd64"), "host": platform.platform(), "machine": platform.machine(), "dataDir": BASE,
            "available": [r for r in ("container", "docker", "podman") if shutil.which(r) or FAKE] + (["vm"] if app_vm() else []), "fake": FAKE,
            "port": settings().get("port"), "imageURL": settings().get("imageURL", ""), "imageSHA256": settings().get("imageSHA256", ""),
            "hardwarePresets": HARDWARE_PRESETS,
            "elastic": settings().get("elastic", True) is not False, "autoSleep": sleep_minutes(),
            "checkHotfix": settings().get("checkHotfix") is True,
            "telemetry": settings().get("telemetry", True) is not False}


# ---------------- 存储位置与占用 ----------------
# 数据分两块：环境数据（BASE：各环境的主目录、虚拟机磁盘）和 Apple container 的数据（镜像、环境系统盘、构建缓存）。
# 「更改存储位置」把它们搬到用户选的文件夹，原来的路径换成指向新位置的符号链接：环境配置里记的路径都还有效，
# 搬回默认位置时再把真目录放回原处。同一块盘直接改名（瞬间完成）；跨盘逐个复制，保留稀疏文件（环境系统盘名义上 500 多 GB，
# 实际只占几 GB），复制完核对一遍再切换、删旧的。

SUP_DIR = os.path.expanduser("~/Library/Application Support/easyCC")
_store_cache = {"t": 0, "data": None}


def storage_items():
    """[(名称, 固定路径, 新位置里的子目录)]"""
    items = [("环境数据", BASE, "data")]
    if IS_MAC and (os.path.lexists(os.path.join(SUP_DIR, "container")) or (platform.machine() == "arm64" and mac_major() >= 26)):
        items.append(("镜像与系统盘", os.path.join(SUP_DIR, "container"), "container"))
    return items


def _alloc(path):
    """实际占用（按分配的块算，稀疏文件只算真写过的部分）"""
    total = 0
    if not os.path.isdir(path):
        try:
            return os.lstat(path).st_blocks * 512
        except OSError:
            return 0
    for root, dirs, files in os.walk(path):
        for n in files + [d for d in dirs if os.path.islink(os.path.join(root, d))]:
            try:
                total += os.lstat(os.path.join(root, n)).st_blocks * 512
            except OSError:
                pass
    return total


def _is_default(fixed):
    """数据就在固定路径上（它和它的上一级都不是符号链接）"""
    return not os.path.islink(fixed) and not os.path.islink(os.path.dirname(fixed))


def _storage_root():
    """当前存储位置：环境数据是符号链接就是它指向的上一级，否则 None（默认位置）"""
    if os.path.islink(BASE):
        return os.path.dirname(os.path.realpath(BASE))
    return None


def storage_info(force=False):
    if not force and _store_cache["data"] and time.time() - _store_cache["t"] < 30:
        return _store_cache["data"]
    items, parts = [], {"sys": 0, "home": 0, "img": 0, "cache": 0, "vm": 0, "other": 0}
    nenv = 0
    for label, fixed, sub in storage_items():
        real = os.path.realpath(fixed)
        ok = os.path.isdir(real)
        size = _alloc(real) if ok else 0
        try:
            free = shutil.disk_usage(real).free if ok else 0
        except OSError:
            free = 0
        items.append({"label": label, "path": fixed, "real": real, "default": _is_default(fixed),
                      "ok": ok, "bytes": size, "free": free})
        if not ok:
            continue
        if sub == "container":
            cdir = os.path.join(real, "containers")
            for n in (os.listdir(cdir) if os.path.isdir(cdir) else []):
                s = _alloc(os.path.join(cdir, n))
                if n.startswith("easycc-"):
                    parts["sys"] += s
                    nenv += 1
                elif n == "buildkit":
                    parts["cache"] += s
                else:
                    parts["other"] += s
            img = _alloc(os.path.join(real, "snapshots")) + _alloc(os.path.join(real, "content"))
            parts["img"] += img
            parts["other"] += max(0, size - img - _alloc(cdir))
        else:
            for n in os.listdir(real):
                p = os.path.join(real, n)
                if n == "vm":
                    parts["vm"] += _alloc(p)            # easyCC 虚拟机（macOS 12–25）的系统盘和数据盘：镜像、环境系统盘都在里面
                elif os.path.isfile(os.path.join(p, "meta.env")):
                    parts["home"] += _alloc(p)
                else:
                    parts["other"] += _alloc(p)
    root = _storage_root()
    vm_used = runtime() == "vm"
    data = {"root": root, "default": all(i["default"] for i in items), "items": items, "envs": nenv,
            "parts": [{"key": "sys", "label": "环境系统盘", "bytes": parts["sys"]},
                      {"key": "home", "label": "环境主目录", "bytes": parts["home"]},
                      {"key": "img", "label": "镜像", "bytes": parts["img"]},
                      {"key": "cache", "label": "构建缓存", "bytes": parts["cache"]},
                      {"key": "vm", "label": "虚拟机" + ("" if vm_used else "（没在用）"), "bytes": parts["vm"]},
                      {"key": "other", "label": "其他", "bytes": parts["other"]}],
            "movable": not IS_WSL, "busy": any(j["kind"] in ("storage-move", "storage-clean") and j["state"] in ("queued", "running")
                                               for j in list(_jobs.values()))}
    _store_cache.update(t=time.time(), data=data)
    return data


def _gb(n):
    return "%.1f GB" % (n / (1 << 30))


def _existing_parent(p):
    while p and not os.path.exists(p):
        p = os.path.dirname(p)
    return p or "/"


def storage_plan(target):
    """检查能不能搬，返回 (提示, 计划)；计划为 None 表示不能搬"""
    if IS_WSL:
        return "Windows 版暂不支持更改存储位置", None
    target = str(target or "").strip()
    if target:
        target = os.path.abspath(os.path.expanduser(host_path(target)))
        if os.path.basename(target).lower() != "easycc":
            target = os.path.join(target, "easyCC")
    plan, need, notes = [], 0, []
    for label, fixed, sub in storage_items():
        if os.path.islink(fixed) and not os.path.exists(fixed):
            return "「%s」现在的位置 %s 不可用（外置盘没接上？），接上后再操作" % (label, os.readlink(fixed)), None
        cur = os.path.realpath(fixed)
        dst = os.path.join(target, sub) if target else fixed
        if not os.path.isdir(cur):
            # 还没有数据（比如还没用过 Apple container）：直接在新位置建空目录
            plan.append({"label": label, "fixed": fixed, "cur": None, "dst": dst, "mode": "new", "bytes": 0})
            continue
        if (dst == fixed and _is_default(fixed)) or (dst != fixed and os.path.realpath(dst) == cur):
            continue
        ep = _existing_parent(dst) if dst != fixed else os.path.dirname(fixed)
        dreal = os.path.normpath(os.path.join(os.path.realpath(ep), os.path.relpath(dst, ep)))
        if dst != fixed and ((dreal + "/").startswith(cur + "/") or (cur + "/").startswith(dreal + "/")):
            return "新位置不能放在现在的数据目录里面：%s" % cur, None
        if dst != fixed and os.path.exists(dst) and os.listdir(dst):
            return "新位置里已经有东西：%s（换一个文件夹，或者先把它清空）" % dst, None
        parent = _existing_parent(os.path.dirname(dst))
        if not os.access(parent, os.W_OK):
            return "没有权限写入 %s" % parent, None
        same = os.stat(cur).st_dev == os.stat(parent).st_dev
        size = 0 if same else _alloc(cur)
        need += size
        plan.append({"label": label, "fixed": fixed, "cur": cur, "dst": dst, "mode": "rename" if same else "copy", "bytes": size})
        notes.append("%s：%s → %s（%s）" % (label, cur, dst, "同一块盘，直接移动" if same else "复制 " + _gb(size)))
    if not plan:
        return "数据已经在这个位置了", None
    if need:
        parent = _existing_parent(target or BASE)
        free = shutil.disk_usage(parent).free
        if need * 1.05 + 1e9 > free:
            return "新位置空间不够：需要约 %s，只剩 %s" % (_gb(need * 1.05 + 1e9), _gb(free)), None
        if not _sparse_ok(parent):
            return "新位置所在磁盘不支持稀疏文件（exFAT、FAT 格式？），环境系统盘会按名义大小占满整盘。请换到 APFS / Mac OS 扩展格式的磁盘，或先把它格式化", None
    return "\n".join(notes), {"target": target, "items": plan, "need": need}


def _sparse_ok(d):
    try:
        fd, p = tempfile.mkstemp(prefix=".easycc-sparse-", dir=d)
    except OSError:
        return False
    try:
        os.ftruncate(fd, 1 << 30)
        return os.fstat(fd).st_blocks * 512 < (64 << 20)
    except OSError:
        return False
    finally:
        os.close(fd)
        os.unlink(p)


_ZERO = bytes(8 << 20)


def _copy_file(s, d, st, prog):
    with open(s, "rb") as fi, open(d, "wb") as fo:
        fdi, fdo, size, pos = fi.fileno(), fo.fileno(), st.st_size, 0
        os.ftruncate(fdo, size)
        seek = hasattr(os, "SEEK_DATA")
        while pos < size:
            start, end = pos, size
            if seek:
                try:
                    start = os.lseek(fdi, pos, os.SEEK_DATA)
                    end = os.lseek(fdi, start, os.SEEK_HOLE)
                except OSError as exc:
                    if exc.errno == 6:          # ENXIO：后面全是空洞
                        break
                    seek, start, end = False, pos, size
            off = start
            while off < end:
                buf = os.pread(fdi, min(len(_ZERO), end - off), off)
                if not buf:
                    end = off
                    break
                if buf != _ZERO[:len(buf)]:      # 全零的块不写，留成空洞
                    os.pwrite(fdo, buf, off)
                off += len(buf)
                prog(len(buf))
            pos = max(end, pos + 1) if end <= pos else end
    os.utime(d, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.chmod(d, st.st_mode & 0o7777)


def _copy_tree(src, dst, prog, update=False):
    """复制目录：保留符号链接、权限、修改时间、稀疏文件；update=True 时只补复制有变化的文件（第二遍）"""
    count = 0
    for root, dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        droot = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(droot, exist_ok=True)
        for n in files + [x for x in dirs if os.path.islink(os.path.join(root, x))]:
            sp, dp = os.path.join(root, n), os.path.join(droot, n)
            st = os.lstat(sp)
            if update and os.path.lexists(dp):
                dt = os.lstat(dp)
                if (dt.st_mode & 0o170000) == (st.st_mode & 0o170000) and dt.st_size == st.st_size and dt.st_mtime_ns == st.st_mtime_ns:
                    continue
                if os.path.isdir(dp) and not os.path.islink(dp):
                    shutil.rmtree(dp)
                else:
                    os.unlink(dp)
            if os.path.islink(sp):
                os.symlink(os.readlink(sp), dp)
            elif os.path.isfile(sp):
                _copy_file(sp, dp, st, prog)
            else:
                continue                        # 套接字、管道：运行时才有，不用搬
            count += 1
    for root, dirs, files in os.walk(src, topdown=False):
        rel = os.path.relpath(root, src)
        droot = dst if rel == "." else os.path.join(dst, rel)
        try:
            st = os.stat(root)
            os.chmod(droot, st.st_mode & 0o7777)
            os.utime(droot, ns=(st.st_atime_ns, st.st_mtime_ns))
        except OSError:
            pass
    return count


def _tree_sum(path):
    n = size = 0
    for root, dirs, files in os.walk(path):
        for x in files + [d for d in dirs if os.path.islink(os.path.join(root, d))]:
            st = os.lstat(os.path.join(root, x))
            if os.path.islink(os.path.join(root, x)) or os.path.isfile(os.path.join(root, x)):
                n += 1
                size += 0 if os.path.islink(os.path.join(root, x)) else st.st_size
    return n, size


def _container_cli():
    return shutil.which("container") or os.path.join(APP_RES, "runtime", "container", "bin", "container")


def _stop_everything(job):
    """停掉运行中的环境和运行时，返回原来在运行的环境名"""
    names = sorted(n[len("easycc-"):] for n in running_names()[0] if n.startswith("easycc-"))
    for n in names:
        _emit(job, "▸ 停止环境 %s" % n)
        p = subprocess.run(["bash", CLI, "stop", n], capture_output=True, text=True, env=cli_env(), timeout=180)
        if p.returncode != 0:
            raise RuntimeError("停止 %s 失败：%s" % (n, (p.stderr or p.stdout).strip()[-200:]))
    rt = runtime()
    if rt == "vm" and vm_up():
        _emit(job, "▸ 关闭 easyCC 虚拟机")
        subprocess.run(["bash", CLI, "vm", "stop"], capture_output=True, env=cli_env(), timeout=120)
    if IS_MAC and os.path.exists(_container_cli()) and subprocess.run([_container_cli(), "system", "status"], capture_output=True, timeout=20).returncode == 0:
        _emit(job, "▸ 关闭容器运行时")
        subprocess.run([_container_cli(), "system", "stop"], capture_output=True, timeout=120)
    return names


def _start_runtime(job):
    launcher = os.path.join(APP_RES, "bin", "easycc-server")
    if IS_MAC and platform.machine() == "arm64" and mac_major() >= 26 and os.access(launcher, os.X_OK):
        _emit(job, "▸ 启动容器运行时")
        p = subprocess.run([launcher, "--runtime-only"], capture_output=True, text=True, timeout=180)
        if p.returncode != 0:
            _emit(job, (p.stderr or p.stdout).strip()[-300:])


def _relink(fixed, dst):
    """固定路径换成指向 dst 的符号链接（原来是链接就换掉；真目录调用前已经搬走）"""
    if os.path.islink(fixed):
        os.unlink(fixed)
    os.makedirs(os.path.dirname(fixed), exist_ok=True)
    os.symlink(dst, fixed)


def _storage_move(job):
    msg, plan = storage_plan(job["arg"])
    if not plan:
        _emit(job, msg)
        return 1
    for l in msg.splitlines():
        _emit(job, l)
    was_running = _stop_everything(job)
    try:
        # 用户自己把整个 ~/Library/Application Support/easyCC 链到别处的：先恢复成本机的真目录（日志留在本机），只让 container 指过去
        if IS_MAC and os.path.islink(SUP_DIR) and any(i["fixed"].startswith(SUP_DIR + "/") for i in plan["items"]):
            old = os.path.realpath(SUP_DIR)
            os.unlink(SUP_DIR)
            os.makedirs(SUP_DIR)
            for n in os.listdir(old):
                if n != "container":
                    shutil.move(os.path.join(old, n), os.path.join(SUP_DIR, n))
            if os.path.isdir(os.path.join(old, "container")):
                os.symlink(os.path.join(old, "container"), os.path.join(SUP_DIR, "container"))
        total = sum(i["bytes"] for i in plan["items"]) or 1
        done = [0, time.time()]

        def prog(n):
            done[0] += n
            if time.time() - done[1] > 2:
                done[1] = time.time()
                _emit(job, "  已复制 %s / 约 %s（%d%%）" % (_gb(done[0]), _gb(total), min(99, done[0] * 100 // total)))

        old_dirs = []
        for it in plan["items"]:
            fixed, cur, dst = it["fixed"], it["cur"], it["dst"]
            if it["mode"] == "new":
                os.makedirs(dst, exist_ok=True)
                if dst != fixed:
                    _relink(fixed, dst)
                continue
            _emit(job, "▸ %s：%s" % (it["label"], "移动" if it["mode"] == "rename" else "复制到新位置"))
            if it["mode"] == "rename":
                if dst == fixed:                 # 搬回默认位置：fixed 现在是链接
                    os.unlink(fixed)
                    os.rename(cur, fixed)
                else:
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    os.rename(cur, dst)
                    _relink(fixed, dst)
                continue
            tmp = dst + ".partial"
            if os.path.lexists(tmp):
                shutil.rmtree(tmp)
            os.makedirs(os.path.dirname(tmp), exist_ok=True)
            _copy_tree(cur, tmp, prog)
            _copy_tree(cur, tmp, prog, update=True)   # 复制期间有改动的补一遍
            a, b = _tree_sum(cur), _tree_sum(tmp)
            if a != b:
                shutil.rmtree(tmp, ignore_errors=True)
                raise RuntimeError("核对不一致（原 %d 个文件 %d 字节，新 %d 个文件 %d 字节），已放弃，数据还在原处" % (a[0], a[1], b[0], b[1]))
            _emit(job, "  核对通过：%d 个文件" % a[0])
            if dst == fixed:
                os.unlink(fixed)
                os.rename(tmp, fixed)
            else:
                os.rename(tmp, dst)
                if not os.path.islink(fixed):
                    os.rename(fixed, fixed + ".easycc-old")
                    cur = fixed + ".easycc-old"
                _relink(fixed, dst)
            old_dirs.append(cur)
        for d in old_dirs:
            _emit(job, "▸ 删除旧位置的数据 %s" % d)
            shutil.rmtree(d, ignore_errors=True)
        for it in plan["items"]:                # 旧位置留下的空「easyCC」文件夹也删掉
            par = os.path.dirname(it["cur"] or "")
            if os.path.basename(par).lower() == "easycc" and it["cur"] != it["fixed"]:
                try:
                    os.rmdir(par)
                except OSError:
                    pass
        _emit(job, "✓ 存储位置：%s" % (plan["target"] or "默认位置"))
        return 0
    except Exception as exc:  # noqa: BLE001
        _emit(job, "出错：%s" % exc)
        return 1
    finally:
        _store_cache["t"] = 0
        _start_runtime(job)
        for n in was_running:
            start_job("start", n)
        if was_running:
            _emit(job, "▸ 已重新启动原来在运行的环境：%s" % "、".join(was_running))


def _storage_clean(job):
    """清理构建缓存和没人用的旧镜像（环境、正在用的镜像都不动）"""
    before = storage_info(force=True)
    rt = runtime()
    if rt == "container":
        _emit(job, "▸ 删除构建缓存（构建用的 buildkit 容器，下次本机构建时自动重建）")
        subprocess.run([_container_cli(), "builder", "stop"], capture_output=True, timeout=120)
        p = subprocess.run([_container_cli(), "builder", "delete"], capture_output=True, text=True, timeout=300)
        if p.returncode != 0 and "not found" not in (p.stderr + p.stdout).lower():
            subprocess.run([_container_cli(), "rm", "-f", "buildkit"], capture_output=True, timeout=300)
        _emit(job, "▸ 删除旧版本的镜像")
        p = subprocess.run([_container_cli(), "image", "prune"], capture_output=True, text=True, timeout=600)
        _emit(job, (p.stdout + p.stderr).strip()[-300:])
    elif rt in ("docker", "podman", "vm"):
        if rt == "vm" and not vm_up():
            _emit(job, "easyCC 虚拟机没开，不用清理")
            return 0
        b = rt_bin(rt)
        _emit(job, "▸ 删除构建缓存")
        p = subprocess.run([b, "builder", "prune", "-af"], capture_output=True, text=True, timeout=600)
        _emit(job, (p.stdout + p.stderr).strip()[-200:])
        _emit(job, "▸ 删除旧版本的镜像")
        p = subprocess.run([b, "image", "prune", "-f"], capture_output=True, text=True, timeout=600)
        _emit(job, (p.stdout + p.stderr).strip()[-200:])
    cache = os.path.join(BASE, "_image.tar")
    if os.path.exists(cache):
        os.unlink(cache)
    after = storage_info(force=True)
    a, b = sum(i["bytes"] for i in before["items"]), sum(i["bytes"] for i in after["items"])
    _emit(job, "✓ 清理完成，释放 %s" % _gb(max(0, a - b)))
    return 0


# ---------------- Clash 订阅（手机用同一个代理出口） ----------------
# 按环境（或代理库里的代理）生成 Clash（mihomo）配置：所有流量走这个出口，域名交给代理那头解析（不漏 DNS）。
# 手机扫码导入订阅链接：链接在局域网里提供（本机的 Wi-Fi / 有线网卡 IP，不是虚拟机和本机之间的地址），
# 路径带随机令牌，只提供 /sub/<令牌>，别的一律 404；每个环境的链接固定不变（手机能定时更新），内容按当前代理现生成。

SUBS_FILE = os.path.join(BASE, "subs.json")
_sub_srv = {"server": None, "port": 0}
_VIRT_IF = re.compile(r"^(lo|bridge1\d\d|vmnet|vboxnet|docker|br-|veth|virbr|podman|cni|flannel|utun|tun|tap|wg|tailscale|zt|ipsec|ppp|awdl|llw|anpi|ap\d|gif|stf)")


def lan_ips(*, prefer_default=True):
    """本机在局域网里的 IPv4（排除回环、虚拟机/容器网桥、VPN 隧道、Clash 的假 IP 段）"""
    cands = []
    if IS_MAC or not shutil.which("ip"):
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=None if prefer_default else 4).stdout if shutil.which("ifconfig") else ""
        iface = ""
        for line in out.splitlines():
            m = re.match(r"^(\S+?):? ", line)
            if m and not line.startswith(("\t", " ")):
                iface = m.group(1)
            m = re.search(r"\binet (\d+\.\d+\.\d+\.\d+)", line)
            if m:
                cands.append((iface, m.group(1)))
    else:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=None if prefer_default else 4).stdout
        for line in out.splitlines():
            m = re.match(r"^\d+:\s+(\S+)\s+inet (\d+\.\d+\.\d+\.\d+)", line)
            if m:
                cands.append((m.group(1), m.group(2)))
    res = []
    for iface, ip in cands:
        if _VIRT_IF.match(iface) or ip.startswith(("127.", "169.254.", "198.18.", "198.19.")):
            continue
        a, b = (int(x) for x in ip.split(".")[:2])
        if not (a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168) or (a == 100 and 64 <= b <= 127)):
            continue                                   # 公网地址的网卡（少见）不拿来给手机用
        res.append({"iface": iface, "ip": ip})
    if not prefer_default:
        return res
    # 默认路由那块网卡排前面
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("223.5.5.5", 53))
        prim = s.getsockname()[0]
        s.close()
        res.sort(key=lambda r: r["ip"] != prim)
    except OSError:
        pass
    return res


_LAN_WIN_NEIGHBORS = r"""
$ErrorActionPreference = 'Stop'
$indices = @(Get-NetAdapter -Physical | Where-Object Status -eq 'Up' | ForEach-Object { $_.ifIndex })
Get-NetIPAddress -AddressFamily IPv4 | ForEach-Object {
    if ($indices -contains $_.InterfaceIndex) { "local $($_.InterfaceIndex) $($_.IPAddress)" }
}
Get-NetNeighbor -AddressFamily IPv4 | ForEach-Object {
    if ($indices -contains $_.InterfaceIndex -and $_.State -in @('Reachable','Stale','Delay','Probe','Permanent')) {
        "peer $($_.InterfaceIndex) $($_.IPAddress) $($_.LinkLayerAddress)"
    }
}
"""


def _bonjour_peers(addresses):
    """Ask for Bonjour advertisements on local links, without resolving device names."""
    if not addresses:
        return set()
    query_id = secrets.token_bytes(2)
    # Legacy unicast mDNS query. Answers echo our ID and go back to the ephemeral port.
    query = (query_id + b"\0\0\0\1" + bytes(6) +
             b"\x09_services\x07_dns-sd\x04_udp\x05local\0\x00\x0c\x00\x01")
    peers = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 0)
        sent = False
        for address in addresses:
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(address))
                sock.sendto(query, ("224.0.0.251", 5353))
                sent = True
            except OSError:
                continue
        deadline = time.monotonic() + 1.5
        while sent and len(peers) < 256:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            try:
                answer, (ip, port) = sock.recvfrom(2048)
            except TimeoutError:
                break
            if (port == 5353 and len(answer) >= 12 and answer[:2] == query_id
                    and answer[2] & 128 and answer[6:8] != b"\0\0" and _lan_ip(ip)):
                peers.add(ip)
    return peers


def lan_devices():
    """Offer local devices for manual selection, without changing access rules."""
    bonjour = set()
    try:
        if IS_WSL:
            cmd = [_LAN_PS, "-NoProfile", "-NonInteractive", "-Command", _LAN_WIN_NEIGHBORS]
        else:
            local = [(r["iface"].split("@")[0], r["ip"]) for r in lan_ips(prefer_default=False)
                     if not r["iface"].startswith("bridge")]
            cmd = ["/usr/sbin/arp", "-an"] if IS_MAC else ["ip", "-4", "neigh", "show"]
            try:
                bonjour = _bonjour_peers({ip for _, ip in local if _lan_ip(ip)})
            except OSError:
                pass
        try:
            output = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                                    timeout=6, check=True).stdout
        except (OSError, subprocess.SubprocessError):
            if not bonjour:
                raise
            output = ""
        if IS_WSL:
            local = re.findall(r"^local (\d+) ([\d.]+)\s*$", output, re.M)
            peers = re.findall(r"^peer (\d+) ([\d.]+) ([\da-fA-F-]+)\s*$", output, re.M)
        else:
            if IS_MAC:
                peers = [(nic, ip, mac) for ip, mac, nic in re.findall(
                    r"\(([\d.]+)\) at ([\da-fA-F:]+) on (\S+)", output)]
            else:
                peers = [(nic, ip, mac) for ip, nic, mac in re.findall(
                    r"^([\d.]+) dev (\S+) lladdr ([\da-fA-F:]+) (?:REACHABLE|STALE|DELAY|PROBE|PERMANENT)\b",
                    output, re.M)]
    except (OSError, subprocess.SubprocessError):
        return {"ok": False, "message": "无法读取本机设备列表，请手动输入 IP。"}
    interfaces = {nic for nic, ip in local if _lan_ip(ip)}
    own = {ip for _, ip in local}
    found = {ip: "" for ip in bonjour - own}
    for nic, ip, mac in peers:
        if nic not in interfaces or ip in own or not _lan_ip(ip):
            continue
        if not re.fullmatch(r"[\da-fA-F]{1,2}(?:[:-][\da-fA-F]{1,2}){5}", mac):
            continue
        octets = bytes(int(part, 16) for part in re.split("[:-]", mac))
        if octets[0] & 1 or not any(octets):
            continue
        found[ip] = octets.hex(":").upper()
    return {"ok": True, "devices": [{"ip": ip, "mac": found[ip]}
                                    for ip in sorted(found, key=ipaddress.IPv4Address)]}


# Session-only phone access. The public-facing socket belongs to the manager.
# The isolated Mihomo listener only accepts encrypted SS streams over loopback.
_phones = {}
_phone_lock = threading.Lock()
_PHONE_CIPHER = "aes-128-gcm"


def _phone_ips():
    return [r for r in lan_ips() if _lan_ip(r["ip"]) and not r["iface"].startswith("bridge")]


def _phone_route(name):
    conf = read_env(os.path.join(inst_dir(name), "conf/config.env"))
    path = os.path.join(inst_dir(name), "lan.json")
    # A damaged allowlist must not silently turn into unrestricted LAN access.
    policy = lan_policy(read_json(path, None) if os.path.exists(path) else {})
    return conf.get("PROXY_URL", ""), conf.get("RELAY_URL", ""), tuple(policy["ips"])


def _phone_hop(url, name):
    u = urlsplit(url)
    if (u.scheme not in ("http", "socks5", "socks5h") or not u.hostname or not u.port
            or u.path or u.query or u.fragment or u.hostname.endswith(cbox_clash.SUFFIX)):
        raise ValueError("无效代理")
    px = parse_proxy(url)
    hop = dict(name=name, type=px["type"], server=px["host"], port=px["port"])
    if px["user"]:
        hop.update(username=px["user"], password=px["pass"])
    return hop


def _phone_config(route, port, secret):
    exit_url, relay_url, _ = route
    landing = _phone_hop(exit_url, "ECC_EXIT")
    hops = []
    dns = {}
    if relay_url:
        host = urlsplit(relay_url).hostname or ""
        if host.endswith(cbox_clash.SUFFIX):
            node = cbox_clash.nodes().get(cbox_clash.PREFIX + host[:-len(cbox_clash.SUFFIX)])
            if not node:
                raise ValueError(cbox_clash.MISSING)
            dns = cbox_clash.config(node, 1, "", "").get("dns", {})
            first = dict(node, name="ECC_RELAY")
        else:
            first = _phone_hop(relay_url, "ECC_RELAY")
        hops.append(first)
        landing["dialer-proxy"] = first["name"]
    hops.append(landing)
    cfg = {"mode": "rule", "log-level": "silent", "allow-lan": False, "ipv6": False,
           "listeners": [{"name": "phone", "type": "shadowsocks", "listen": "127.0.0.1",
                          "port": port, "cipher": _PHONE_CIPHER, "password": secret, "udp": False}],
           "proxies": hops, "rules": ["NETWORK,UDP,REJECT", "MATCH,ECC_EXIT"]}
    if dns:
        cfg["dns"] = dns
    return cfg


def _phone_gate(name):
    if (active_job(name) or {}).get("kind") in ("stop", "sleep", "restart", "rm"):
        return False
    gate = env_admin(name, "/api/gate", timeout=2)
    return gate.get("open") is True and not gate.get("paused")


class PhoneShare:
    def __init__(self, name, ip, route):
        self.name, self.ip, self.route = name, ip, route
        self.secret = secrets.token_urlsafe(24)
        self.clients = set()
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.port = 0
        self.message = "正在检查环境网络"

    def status(self):
        active = bool(self.port and not self.stop.is_set())
        uri = ""
        if active:
            auth = base64.urlsafe_b64encode((_PHONE_CIPHER + ":" + self.secret).encode()).decode().rstrip("=")
            uri = "ss://%s@%s:%d#%s" % (auth, self.ip, self.port, quote("easyCC-" + self.name))
        return {"active": active, "ip": self.ip, "port": self.port, "uri": uri,
                "clients": len(self.clients), "message": self.message}

    def accept(self, r, w):
        peer = w.get_extra_info("peername")
        if (not peer or not _lan_ip(peer[0]) or (self.route[2] and peer[0] not in self.route[2])
                or self.stop.is_set() or not self.port or len(self.clients) >= 128):
            w.close()
            return
        task = asyncio.create_task(self.pipe(r, w))
        self.clients.add(task)
        task.add_done_callback(self.clients.discard)

    async def pipe(self, r, w):
        upstream = None
        try:
            reader, upstream = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", self.inner), 2)
            await asyncio.gather(_lan_pipe(r, upstream), _lan_pipe(reader, w))
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            if upstream:
                upstream.close()
            w.close()

    async def healthy(self):
        return (not self.stop.is_set() and not updates.RELOADING and self.route == _phone_route(self.name)
                and await asyncio.to_thread(_phone_gate, self.name))

    async def serve(self, proc, path):
        for _ in range(60):
            if proc.returncode is not None or self.stop.is_set():
                return
            try:
                _, w = await asyncio.open_connection("127.0.0.1", self.inner)
                w.close()
                break
            except OSError:
                await asyncio.sleep(.08)
        else:
            return
        os.unlink(path)
        if not await self.healthy():
            return
        server = await asyncio.start_server(self.accept, self.ip, 0, family=socket.AF_INET)
        try:
            self.port = server.sockets[0].getsockname()[1]
            self.message = "共享中"
            self.ready.set()
            network_check = time.monotonic() + 5
            while proc.returncode is None and not self.stop.is_set() and not updates.RELOADING:
                if await asyncio.to_thread(self.stop.wait, 1) or not await self.healthy():
                    break
                if time.monotonic() >= network_check:
                    if not any(n["ip"] == self.ip for n in await asyncio.to_thread(_phone_ips)):
                        break
                    network_check = time.monotonic() + 5
            self.message = "共享已停止，重新开启后请重新扫码"
        finally:
            # wait_closed() may wait for every accepted connection. Revoke those first.
            self.port = 0
            server.close()
            clients = list(self.clients)
            for task in clients:
                task.cancel()
            await asyncio.gather(*clients, return_exceptions=True)

    async def run(self):
        if not await self.healthy():
            return
        self.message = "无法启动手机共享，请检查所选中转和本机 Mihomo"
        with socket.socket() as tmp:
            tmp.bind(("127.0.0.1", 0))
            self.inner = tmp.getsockname()[1]
        cfg = await asyncio.to_thread(_phone_config, self.route, self.inner, self.secret)
        with tempfile.TemporaryDirectory(prefix="easycc-phone-") as d:
            path = os.path.join(d, "config.yaml")
            write_json(path, cfg)
            proc = await asyncio.create_subprocess_exec(cbox_clash.core(), "-d", d, "-f", path, cwd=d,
                       env={"HOME": d, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                await self.serve(proc, path)
            finally:
                if proc.returncode is None:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), 2)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()

    def worker(self):
        try:
            asyncio.run(self.run())
        except Exception as exc:
            # Avoid logging endpoint details or credentials from subprocess errors.
            self.message = "手机共享已关闭，请检查环境联网状态和中转配置（%s）" % type(exc).__name__
        finally:
            if self.message in ("共享中", "正在检查环境网络"):
                self.message = "环境未联网或已暂停，手机共享已关闭"
            self.stop.set()
            self.ready.set()
            self.secret = ""
            self.route = ("", "", ())


def _stop_phone(name):
    share = _phones.get(name)
    if share:
        share.stop.set()


def phone_action(name, body):
    if not NAME_RE.fullmatch(name) or name not in env_names() or IS_WSL:
        return {"ok": False, "message": "当前环境不支持手机共享"}
    action = body.get("action", "status")
    if action == "stop":
        _stop_phone(name)
    try:
        ips = _phone_ips()
        route = _phone_route(name)
    except (ValueError, OSError, subprocess.SubprocessError):
        return {"ok": False, "message": "请检查局域网地址和设备白名单"}
    with _phone_lock:
        share = _phones.get(name)
        if action == "start":
            ip = body.get("ip")
            if not any(r["ip"] == ip for r in ips):
                return {"ok": False, "message": "请选择电脑当前使用的局域网地址"}
            if not route[0] or route[0] == "offline":
                return {"ok": False, "message": "请先绑定代理并启动环境"}
            if not cbox_clash.core():
                return {"ok": False, "message": "请先安装 Clash Verge Rev 或 Mihomo"}
            if not share or share.stop.is_set():
                share = _phones[name] = PhoneShare(name, ip, route)
                share.thread = threading.Thread(target=share.worker, daemon=True, name="easycc-phone")
                share.thread.start()
    if share and action == "start" and not share.ready.wait(15):
        share.stop.set()
        return {"ok": False, "message": "启动共享超时，请重试"}
    if share and action == "stop":
        share.thread.join(4)
    status = share.status() if share else {"active": False, "message": "共享已关闭"}
    return dict(status, ok=True, ips=ips, allowed=route[2], chained=bool(route[1]))


def _host_gateway_ips():
    """虚拟机 / 容器眼里的「本机」地址（环境的代理填了它，其实就是这台电脑上的代理）"""
    ips = {"host.internal", "host.docker.internal", "host.containers.internal", "127.0.0.1", "localhost"}
    out = subprocess.run(["ifconfig"] if IS_MAC else ["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True).stdout \
        if (IS_MAC or shutil.which("ip")) else ""
    for m in re.finditer(r"^(\S+?):?\s.*?(?:\n\s.*?)*?inet (\d+\.\d+\.\d+\.\d+)" if IS_MAC else r"^\d+:\s+(\S+)\s+inet (\d+\.\d+\.\d+\.\d+)", out, re.M):
        if re.match(r"^(bridge1\d\d|vmnet|docker|br-|virbr|podman|cni)", m.group(1)):
            ips.add(m.group(2))
    if IS_MAC:
        ips.add("192.168.64.1")            # Apple container / Virtualization 的默认网关
    return ips


def _yq(v):
    return json.dumps(str(v), ensure_ascii=False)     # JSON 字符串就是合法的 YAML 字符串


def _clash_proxy_lines(name, p, dialer=""):
    t = "http" if p["type"] == "http" else "socks5"
    L = ["  - name: %s" % _yq(name), "    type: %s" % t, "    server: %s" % _yq(p["host"]), "    port: %d" % int(p["port"])]
    if p.get("user"):
        L += ["    username: %s" % _yq(p["user"]), "    password: %s" % _yq(p.get("pass", ""))]
    if t == "socks5":
        L.append("    udp: true")
    if dialer:
        L.append("    dialer-proxy: %s" % _yq(dialer))
    return L


def clash_source(kind, ident):
    """(标题, 出口代理, 中转代理或 None, 出口说明)"""
    if kind == "env":
        if not NAME_RE.match(ident or "") or not os.path.isfile(os.path.join(inst_dir(ident), "meta.env")):
            return None
        conf = read_env(os.path.join(inst_dir(ident), "conf", "config.env"))
        prof = read_json(os.path.join(inst_dir(ident), "profile.json"), {})
        if not conf.get("PROXY_URL") or conf.get("PROXY_URL") == "offline":
            return None
        ex = prof.get("exit") or {}
        relay = parse_proxy(conf["RELAY_URL"]) if conf.get("RELAY_URL") else None
        if relay and relay["host"].endswith(cbox_clash.SUFFIX):
            return None
        return ident, parse_proxy(conf["PROXY_URL"]), relay, ex
    for p in proxies():
        if p.get("id") == ident:
            if p.get("relayId", "").startswith(cbox_clash.PREFIX):
                return None
            return (p.get("name") or "%s:%s" % (p["host"], p["port"])), dict(p), None, (p.get("check") or {})
    return None


def clash_config(kind, ident, lan_ip=""):
    src = clash_source(kind, ident)
    if not src:
        return None, []
    title, px, relay, ex = src
    warn, gw = [], _host_gateway_ips()
    for p in [px] + ([relay] if relay else []):
        if p["host"] in gw:
            if lan_ip:
                warn.append("代理地址 %s 是虚拟机看到的本机地址，已换成本机的局域网地址 %s；这个代理要监听局域网，手机才连得上" % (p["host"], lan_ip))
                p["host"] = lan_ip
            else:
                warn.append("代理地址 %s 是本机地址，手机连不上" % p["host"])
        elif re.match(r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)", p["host"]):
            warn.append("代理地址 %s 是内网地址，手机要在同一个网络里才连得上" % p["host"])
    name = "easyCC · %s" % title
    where = " · ".join(x for x in (ex.get("ip", ""), ex.get("city", ""), ex.get("country", "") or ex.get("cc", "")) if x)
    L = ["# easyCC 生成：%s 的出口%s" % (title, "（%s）" % where if where else ""),
         "# 所有流量走这个出口，和 easyCC 环境用的是同一个出口 IP；域名交给代理那头解析，不漏 DNS",
         "# 生成时间 %s" % time.strftime("%Y-%m-%d %H:%M"),
         "mixed-port: 7890", "allow-lan: false", "mode: rule", "log-level: warning", "ipv6: false", "unified-delay: true",
         "dns:", "  enable: true", "  ipv6: false", "  enhanced-mode: fake-ip", "  fake-ip-range: 198.18.0.1/16",
         "  nameserver: [\"https://1.1.1.1/dns-query\", \"https://8.8.8.8/dns-query\"]",
         "  proxy-server-nameserver: [\"223.5.5.5\", \"119.29.29.29\"]",
         "proxies:"]
    if relay:
        L += _clash_proxy_lines("中转 · %s" % title, relay)
        warn.append("这个出口经中转代理连接（链式代理，用 dialer-proxy），需要 Clash Meta（mihomo）内核的客户端：Clash Verge Rev、Mihomo Party、FlClash、Stash 等")
    L += _clash_proxy_lines(name, px, ("中转 · %s" % title) if relay else "")
    L += ["proxy-groups:", "  - name: easyCC", "    type: select", "    proxies: [%s]" % _yq(name),
          "rules:",
          "  - IP-CIDR,127.0.0.0/8,DIRECT,no-resolve", "  - IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
          "  - IP-CIDR,172.16.0.0/12,DIRECT,no-resolve", "  - IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
          "  - IP-CIDR,169.254.0.0/16,DIRECT,no-resolve",
          "  - MATCH,easyCC"]
    return "\n".join(L) + "\n", warn


def _subs():
    return read_json(SUBS_FILE, {})


def sub_token(kind, ident, reset=False):
    subs = _subs()
    key = "%s:%s" % (kind, ident)
    tok = next((t for t, v in subs.items() if v.get("key") == key), None)
    if reset and tok:
        subs.pop(tok)
        tok = None
    if not tok:
        tok = secrets.token_urlsafe(18)
        subs[tok] = {"key": key, "createdAt": int(time.time())}
        write_json(SUBS_FILE, subs)
    return tok


class _SubHandler(BaseHTTPRequestHandler):
    server_version = "easycc"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        m = re.fullmatch(r"/sub/([A-Za-z0-9_-]{20,40})(?:\.yaml)?", urlsplit(self.path).path)
        v = _subs().get(m.group(1)) if m else None
        body, title = None, ""
        if v:
            kind, ident = v["key"].split(":", 1)
            body, _ = clash_config(kind, ident, self.server.server_address[0] if self.server.server_address[0] != "0.0.0.0" else
                                   (self.headers.get("Host", "").split(":")[0]))
            src = clash_source(kind, ident)
            title = src[0] if src else ""
        if not body:
            self.send_response(404)
            self.end_headers()
            return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/yaml; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        # 客户端里显示的订阅名；每 12 小时自动更新一次
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''%s" % quote("easyCC-%s.yaml" % title))
        self.send_header("profile-update-interval", "12")
        self.end_headers()
        self.wfile.write(data)


def sub_server_port():
    """局域网订阅服务：只提供 /sub/<令牌>。有订阅链接时才开（启动时、生成链接时）"""
    if _sub_srv["server"]:
        return _sub_srv["port"]
    want = int(settings().get("subPort") or 17790)
    for port in [want] + list(range(17791, 17810)):
        try:
            srv = ThreadingHTTPServer(("0.0.0.0", port), _SubHandler)
        except OSError:
            continue
        _sub_srv.update(server=srv, port=port)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        if port != settings().get("subPort"):
            save_settings({"subPort": port})
        return port
    return 0


def clash_share(kind, ident, lan_ip="", reset=False):
    ips = lan_ips()
    ip = lan_ip if lan_ip and any(i["ip"] == lan_ip for i in ips) else (ips[0]["ip"] if ips else "")
    text, warn = clash_config(kind, ident, ip)
    if not text:
        if kind == "env" and NAME_RE.fullmatch(ident):
            conf = read_env(os.path.join(inst_dir(ident), "conf/config.env"))
            if parse_proxy(conf.get("RELAY_URL", ""))["host"].endswith(cbox_clash.SUFFIX):
                return {"ok": False, "phone": not IS_WSL, "message": "此环境使用独立中转，无法直接导出 Clash 订阅"}
        if kind == "proxy" and any(p["id"] == ident and p.get("relayId", "").startswith(cbox_clash.PREFIX) for p in proxies()):
            return {"ok": False, "message": "独立中转仅限本机，不能通过手机订阅分享"}
        return {"ok": False, "message": "没找到这个代理" if kind == "proxy" else "这个环境没有设置代理"}
    tok = sub_token(kind, ident, reset)
    port = sub_server_port() if ip else 0
    url = "http://%s:%d/sub/%s.yaml" % (ip, port, tok) if ip and port else ""
    if not ip:
        warn.append("没找到这台电脑的局域网地址（没连 Wi-Fi / 网线？），只能保存文件再传到手机")
    title = clash_source(kind, ident)[0]
    return {"ok": True, "yaml": text, "url": url, "ips": ips, "ip": ip, "warn": warn, "title": title,
            "filename": re.sub(r"[^\w.-]+", "_", "easyCC-%s.yaml" % title)}


def clash_save(kind, ident, lan_ip=""):
    r = clash_share(kind, ident, lan_ip)
    if not r.get("ok"):
        return r
    d = os.path.expanduser("~/Downloads")
    if IS_WSL:
        d = host_path(subprocess.run(["wslpath", "-u", "%USERPROFILE%"], capture_output=True, text=True).stdout.strip() or d)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, r["filename"])
    with open(path, "w", encoding="utf-8") as f:
        f.write(r["yaml"])
    if IS_MAC:
        subprocess.Popen(["open", "-R", path])
    return {"ok": True, "message": "已保存到 %s" % short_path(path), "path": path}


# ---------------- HTTP ----------------

def token():
    return settings()["token"]


REDIRECT_PAGE = ('<!doctype html><meta charset="utf-8"><title>easyCC</title>'
                 '<body style="background:#0a0d16"><script>location.replace(%s)</script>'
                 '<noscript><meta http-equiv="refresh" content="0;url=%s"></noscript>')


class Handler(BaseHTTPRequestHandler):
    server_version = "cbox-manager"

    def log_message(self, fmt, *args):
        pass

    def authed(self):
        c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        v = c["cbox_mgr"].value if "cbox_mgr" in c else ""
        return bool(v) and hmac.compare_digest(v, token())

    def send(self, code, body, ctype="application/json; charset=utf-8", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        if u.path == "/login":
            k = (q.get("k") or [""])[0]
            if k and hmac.compare_digest(k, token()):
                # Lax：书签从别的网站跳过来（顶层 GET）时也带上登录；所有写操作都要自定义请求头，跨站发不了
                nxt = (q.get("next") or ["/"])[0]
                if not re.match(r"^/(open\?|$|#)", nxt):
                    nxt = "/"
                # 200 页面里设 Cookie 再跳转：WebKit（App 窗口、Safari）不保留 303 跳转响应里设的 Cookie
                return self.send(200, REDIRECT_PAGE % (json.dumps(nxt), json.dumps(nxt)), "text/html; charset=utf-8",
                                 headers={"Set-Cookie": "cbox_mgr=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=31536000" % k})
            return self.send(403, "请从 easycc ui 打开客户端", "text/plain; charset=utf-8")
        if not self.authed():
            return self.send(403, "请从 easycc ui 打开客户端", "text/plain; charset=utf-8")
        if u.path == "/qrcode.js":
            return self.send(200, updates.asset("web/qrcode.js"), "text/javascript; charset=utf-8")
        if u.path in ("/", "/open"):
            return self.send(200, updates.asset("web/index.html"), "text/html; charset=utf-8")
        if u.path.startswith("/download/"):
            cleanup_transfers()
            item = _downloads.pop(u.path.rsplit("/", 1)[1], None)
            if not item or not os.path.exists(item[0]):
                return self.send(404, "下载链接已失效，请重新导出", "text/plain; charset=utf-8")
            path, fname, _ = item
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(os.path.getsize(path)))
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''%s" % quote(fname))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with open(path, "rb") as f:
                shutil.copyfileobj(f, self.wfile)
            os.remove(path)
            return
        if u.path == "/api/envs":
            return self.send(200, list_envs())
        if re.fullmatch("/api/proxies/trace/[0-9a-f]{32}", u.path):
            return self.send(200, {"lines": cbox_clash.trace_lines(u.path.rsplit("/", 1)[1])})
        if u.path == "/api/proxies/clash-core":
            return self.send(200, cbox_clash.component_status())
        if u.path == "/api/proxies/clash-nodes":
            return self.send(200, cbox_clash.options())
        if u.path == "/api/proxies":
            return self.send(200, {"proxies": [proxy_public(p) for p in proxies()]})
        if u.path == "/api/jobs":
            return self.send(200, {"jobs": jobs_payload()})
        if u.path.startswith("/api/jobs/"):
            j = job_detail(u.path.rsplit("/", 1)[1])
            return self.send(200 if j else 404, j or {"error": "没有这个任务"})
        if u.path == "/api/cloud":
            return self.send(200, cloud_info())
        if u.path == "/api/cloud/envs":
            return self.send(200, cloud_envs())
        if u.path == "/api/cloud/plans":
            return self.send(200, cloud_call(cloud().plans))
        if u.path == "/api/updates":
            return self.send(200, updates.status())
        if u.path == "/api/runtime":
            return self.send(200, runtime_intro())
        if u.path == "/api/system":
            return self.send(200, system_info())
        m = re.match(r"^/api/envs/([A-Za-z0-9_-]+)/kiteline$", u.path)
        if m and m.group(1) in env_names():
            return self.send(200, kiteline_info(m.group(1), "renew=1" in (u.query or "")))
        m = re.match(r"^/api/envs/([A-Za-z0-9_-]+)/ports$", u.path)
        if m and m.group(1) in env_names():
            return self.send(200, ports_info(m.group(1)))
        self.send(404, {"error": "not found"})

    def update_client(self, action, body):
        if not updates.LOCK.acquire(blocking=False):
            return self.send(200, {"ok": False, "message": "已有更新任务正在进行"})
        try:
            result = updates.prepare(action, body.get("revision"))
            if action == "check":
                return self.send(200, result)
            with _jobs_lock:
                if (_writing != 1 or updates.RELOADING or
                        any(j["state"] in ("queued", "running") for j in _jobs.values())):
                    raise updates.UpdateError("有任务正在运行，请在完成后重试")
                updates.save(result)
                updates.RELOADING = True
            try:
                self.send(200, {"ok": True, "reloading": True, "session": updates.SESSION})
            finally:
                self.server.shutdown()
        except updates.UpdateError as exc:
            return self.send(200, {"ok": False, "message": str(exc)})
        except Exception:
            return self.send(200, {"ok": False, "message": "无法下载或验证更新，请检查网络和磁盘空间"})
        finally:
            updates.LOCK.release()

    def do_POST(self):
        global _writing
        with _jobs_lock:
            if updates.RELOADING:
                return self.send(503, {"ok": False, "message": "正在切换版本"})
            _writing += 1
        try:
            self.post_request()
        finally:
            with _jobs_lock:
                _writing -= 1

    def post_request(self):
        if not self.authed() or self.headers.get("X-CBox") != "1":
            return self.send(403, {"error": "未授权"})
        n = int(self.headers.get("Content-Length") or 0)
        if urlsplit(self.path).path == "/api/import/inspect":
            cleanup_transfers()
            try:
                path = cbox_transfer.spool_upload(self.rfile, n)
            except ValueError as exc:
                return self.send(200, {"ok": False, "message": str(exc)})
            return self.send(200, import_inspect(path))
        try:
            b = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except ValueError:
            b = {}
        path = urlsplit(self.path).path
        if path in ("/api/updates/check", "/api/updates/apply", "/api/updates/rollback"):
            if not isinstance(b, dict):
                return self.send(400, {"ok": False})
            return self.update_client(path.rsplit("/", 1)[1], b)
        m = re.match(r"^/api/envs/([A-Za-z0-9_-]+)/([a-z-]+)$", path)
        if path == "/api/envs":
            return self.send(200, create_env(b))
        if path == "/api/envs/batch":
            names = [x for x in b.get("names", []) if x in env_names()]
            action = b.get("action")
            if action not in ("start", "stop", "restart", "rm"):
                return self.send(200, {"ok": False, "message": "未知操作"})
            for x in names:
                start_job(action, x)
            return self.send(200, {"ok": True, "message": "已加入任务队列：%d 个环境" % len(names)})
        if m:
            name, act = m.groups()
            if name not in env_names():
                return self.send(200, {"ok": False, "message": "环境不存在"})
            if act in ("start", "stop", "restart", "rm"):
                return self.send(200, {"ok": True, "job": start_job(act, name)})
            if act == "edit":
                return self.send(200, edit_env(name, b))
            if act == "clone":
                return self.send(200, clone_env(name, b))
            if act == "terminal":
                return self.send(200, open_terminal(name, b.get("what", "shell")))
            if act == "prepare-browser":
                return self.send(200, prepare_browser(name))
            if act == "prepare-desktop":
                return self.send(200, prepare_dev_desktop(name))
            if act == "native-desktop":
                return self.send(200, screen_sharing(name))
            if act == "vscode":
                return self.send(200, open_vscode(name))
            if act == "check":
                conf = read_env(os.path.join(inst_dir(name), "conf", "config.env"))
                if conf.get("PROXY_URL") == "offline":
                    return self.send(200, {"ok": False, "error": "网卡处于离线模式"})
                px = parse_proxy(conf["PROXY_URL"])
                if conf.get("RELAY_URL"):
                    px["relay"] = parse_proxy(conf["RELAY_URL"])
                r = check_proxy(px)
                if r.get("ok"):
                    save_profile(name, {"exit": {"ip": r["ip"], "country": r["country"], "location": ", ".join(x for x in (r["city"], r["countryName"]) if x),
                                                 "timezone": r["timezone"], "at": r["at"]}})
                return self.send(200, r)
            if act == "open-url":
                url = str(b.get("url", "")).strip()
                if not re.match(r"^https?://\S+$", url):
                    return self.send(200, {"ok": False, "message": "只能打开 http:// 或 https:// 开头的链接"})
                return self.send(200, {"ok": True, "job": start_job("open-url", name, url)})
            if act == "persona-reset":
                return self.send(200, persona_reset(name))
            if act == "ports":
                if b.get("action"):
                    return self.send(200, ports_change(name, b))
                return self.send(200, ports_info(name))
            if act == "export":
                return self.send(200, export_env_api(name, b))
            if act == "cloud-push":
                if not cloud().logged_in():
                    return self.send(200, {"ok": False, "message": "先登录 easyCC 账号"})
                return self.send(200, {"ok": True, "job": start_job("cloud-push", name, "force" if b.get("force") else "")})
            if act == "opened":
                save_profile(name, {"lastOpened": int(time.time())})
                return self.send(200, {"ok": True})
        if path == "/api/cloud/code":
            return self.send(200, cloud_call(cloud().send_code, str(b.get("email", "")).strip()))
        if path == "/api/cloud/login":
            r = cloud_call(cloud().login, str(b.get("email", "")).strip(), str(b.get("code", "")).strip())
            if r.get("ok"):
                r.pop("token", None)
                threading.Thread(target=cloud_report, daemon=True).start()
            return self.send(200, r)
        if path == "/api/cloud/logout":
            cloud().logout()
            return self.send(200, {"ok": True})
        if path == "/api/cloud/me":
            return self.send(200, cloud_call(cloud().me))
        if path == "/api/cloud/url":
            u2 = str(b.get("url", "")).strip().rstrip("/")
            if u2 and not re.match(r"^https?://[A-Za-z0-9.\-]+(:\d+)?$", u2):
                return self.send(200, {"ok": False, "message": "地址格式不对，例如 https://easycc.betac.cn"})
            cloud().save(url=u2)
            return self.send(200, {"ok": True, "message": "已保存"})
        if path == "/api/cloud/report":
            return self.send(200, cloud_report())
        if path == "/api/cloud/redeem":
            return self.send(200, cloud_call(cloud().redeem, str(b.get("code", ""))[:64]))
        m = re.match(r"^/api/cloud/envs/([A-Za-z0-9_-]+)/(fetch|delete)$", path)
        if m:
            if m.group(2) == "fetch":
                return self.send(200, cloud_fetch(m.group(1)))
            return self.send(200, cloud_call(cloud().delete, m.group(1)))
        if path == "/api/import/commit":
            return self.send(200, import_commit(b))
        if path == "/api/proxies":
            with _write_lock:
                result = add_proxies(b.get("text", ""), b.get("name", ""), b.get("group", ""))
            return self.send(200, result)
        if path == "/api/proxies/check":
            return self.send(200, check_proxies(b.get("ids") or []))
        if path == "/api/proxies/windows-relay":
            return self.send(200, cbox_clash.switch_native(b.get("enabled")))
        if path == "/api/proxies/clash-core":
            return self.send(200, cbox_clash.install_component())
        if path == "/api/proxies/import":
            return self.send(200, import_proxies(b))
        if path == "/api/proxies/test":
            return self.send(200, test_route(b))
        if path == "/api/proxies/delete":
            ids = set(b.get("ids") or [])
            with _write_lock:
                lst = proxies()
                if any(p.get("relayId") in ids and p["id"] not in ids for p in lst):
                    return self.send(200, {"ok": False, "message": "请先解除其他节点对该中转的引用"})
                save_proxies([p for p in lst if p["id"] not in ids])
            return self.send(200, {"ok": True, "message": "已删除 %d 个代理" % len(ids)})
        if path in ("/api/proxies/relay-latency", "/api/proxies/relay-latency/stop"):
            return self.send(200, relay_latency(b, stop=path.endswith("/stop")))
        if path == "/api/proxies/test-relay":
            return self.send(200, cbox_clash.traced(b.get("traceId"), lambda: test_relay(b.get("relayId"), b.get("nodeDoh")),
                             "%s / %s" % (VERSION, updates.ACTIVE), standalone=True))
        if path == "/api/proxies/test-edit":
            return self.send(200, cbox_clash.traced(b.get("traceId"), lambda: test_proxy_edit(b),
                             "%s / %s" % (VERSION, updates.ACTIVE)))
        if path == "/api/proxies/update":
            return self.send(200, update_proxy(b))
        if path == "/api/windows/browsers":
            name = b.get("env", "")
            if name and name not in env_names():
                return self.send(400, {})
            return self.send(200, windows_browsers(name))
        if path == "/api/phone":
            return self.send(200, phone_action(str(b.get("env") or ""), b))
        if path == "/api/lan/devices":
            return self.send(200, lan_devices())
        if path == "/api/pick-folder":
            return self.send(200, pick_folder(b.get("start", ""), str(b.get("title") or "选择项目目录")[:40]))
        cancel = re.fullmatch(r"/api/jobs/([0-9a-f]{10})/cancel", path)
        if cancel:
            return self.send(200, cancel_job(cancel.group(1)))
        if path == "/api/build":
            return self.send(200, {"ok": True, "job": start_job("build", arg="rebuild" if b.get("rebuild") is True else "")})
        if path == "/api/image/pull":
            if not settings().get("imageURL"):
                return self.send(200, {"ok": False, "message": "还没有设置镜像下载地址"})
            return self.send(200, {"ok": True, "job": start_job("image-pull")})
        if path in ("/api/clash", "/api/clash/save"):
            kind = "proxy" if b.get("proxy") else "env"
            ident = str(b.get("proxy") or b.get("env") or "")
            if path == "/api/clash/save":
                return self.send(200, clash_save(kind, ident, str(b.get("ip") or "")))
            return self.send(200, clash_share(kind, ident, str(b.get("ip") or ""), bool(b.get("reset"))))
        if path == "/api/storage":
            return self.send(200, storage_info(force=bool(b.get("refresh"))))
        if path == "/api/storage/check":
            msg, plan = storage_plan(b.get("target", ""))
            names = sorted(n[len("easycc-"):] for n in running_names()[0] if n.startswith("easycc-"))
            return self.send(200, {"ok": bool(plan), "message": msg, "target": plan and plan["target"], "need": plan and plan["need"], "running": names})
        if path == "/api/storage/move":
            msg, plan = storage_plan(b.get("target", ""))
            if not plan:
                return self.send(200, {"ok": False, "message": msg})
            return self.send(200, {"ok": True, "job": start_job("storage-move", "", b.get("target", ""))})
        if path == "/api/storage/clean":
            return self.send(200, {"ok": True, "job": start_job("storage-clean")})
        if path == "/api/runtime/setup":
            action = b.get("action") if isinstance(b, dict) else None
            if action not in ("check", "vm", "wsl", "install", "docker"):
                return self.send(400, {"ok": False, "message": "无效操作"})
            return self.send(200, {"ok": True, "job": start_job("runtime-setup", arg=action)})
        if path == "/api/settings":
            up = {}
            if b.get("runtime") in ("auto", "docker", "podman", "container", "vm"):
                if runtime_intro()["job"]:
                    return self.send(200, {"ok": False, "message": "请等待运行时准备完成"})
                up["runtime"] = b["runtime"]
            if b.get("arch") in ("amd64", "arm64"):
                up["arch"] = b["arch"]
            if isinstance(b.get("elastic"), bool):
                up["elastic"] = b["elastic"]
            if b.get("autoSleep") in (0, 15, 30, 60, 120):
                up["autoSleep"] = b["autoSleep"]
            if isinstance(b.get("checkHotfix"), bool):
                up["checkHotfix"] = b["checkHotfix"]
            if isinstance(b.get("telemetry"), bool):
                up["telemetry"] = b["telemetry"]
            if "imageURL" in b:
                u = str(b["imageURL"]).strip()
                if u and not re.match(r"^https?://\S+$", u):
                    return self.send(200, {"ok": False, "message": "镜像地址要以 http:// 或 https:// 开头"})
                up["imageURL"] = u
            if "imageSHA256" in b:
                h = str(b["imageSHA256"]).strip().lower()
                if h and not re.fullmatch(r"[0-9a-f]{64}", h):
                    return self.send(200, {"ok": False, "message": "SHA-256 应该是 64 位十六进制"})
                up["imageSHA256"] = h
            save_settings(up)
            _state_cache["t"] = 0
            return self.send(200, {"ok": True, "message": "已保存"})
        self.send(404, {"error": "not found"})


def free_port(start):
    for p in range(start, start + 50):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise SystemExit("找不到空闲端口")


def main():
    if os.path.islink(BASE) and not os.path.exists(BASE):
        sys.exit("easyCC 的存储位置不可用：%s（外置盘没接上？接上后重新打开）" % os.readlink(BASE))
    os.makedirs(BASE, exist_ok=True)
    os.chmod(BASE, 0o700)
    saved = settings().get("port") or 17680
    inherited = os.environ.pop("EASYCC_RELOAD_SOCKET", "")
    if inherited:
        listener = socket.socket(fileno=int(inherited))
        listener.set_inheritable(False)
        port = listener.getsockname()[1]
    else:
        port = int(os.environ.get("CBOX_MANAGER_PORT") or 0) or free_port(saved)
    if not os.environ.get("CBOX_MANAGER_PORT") and port != settings().get("port"):
        save_settings({"port": port})
    url = "http://127.0.0.1:%d/login?k=%s" % (port, token())
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler, bind_and_activate=not inherited)
    if inherited:
        server.socket.close()
        server.socket = listener
    with open(os.path.join(BASE, "manager.url"), "w") as f:
        f.write(url)
    os.chmod(os.path.join(BASE, "manager.url"), 0o600)
    print("easycc 客户端：%s" % url, flush=True)
    if not FAKE or os.environ.get("EASYCC_CLOUD_URL"):
        threading.Thread(target=_cloud_loop, daemon=True).start()
    if _subs():
        threading.Thread(target=sub_server_port, daemon=True).start()   # 手机上的订阅要能随时更新
    if not FAKE:
        threading.Thread(target=lambda: asyncio.run(_lan_loop()), daemon=True, name="easycc-lan").start()
    threading.Thread(target=_kl_loop, daemon=True).start()
    threading.Thread(target=_elastic_loop, daemon=True).start()
    if "--no-open" not in sys.argv:
        threading.Thread(target=open_window, args=(url,), daemon=True).start()
    server.serve_forever()
    for share in list(_phones.values()):
        share.stop.set()
        share.thread.join(4)
    if updates.RELOADING:
        server.socket.set_inheritable(True)
        os.environ["EASYCC_RELOAD_SOCKET"] = str(server.socket.fileno())
        updates.reload_manager()


def open_window(url):
    """尽量以「应用窗口」打开（没有地址栏、标签页，像独立客户端），否则用默认浏览器"""
    time.sleep(0.3)
    candidates = []
    if IS_MAC:
        for app in ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium", "Arc"):
            if os.path.isdir("/Applications/%s.app" % app) or os.path.isdir(os.path.expanduser("~/Applications/%s.app" % app)):
                candidates.append(["open", "-na", app, "--args", "--app=" + url, "--window-size=1440,900",
                                   "--user-data-dir=" + os.path.join(BASE, ".ui-profile")])
    else:
        for b in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge", "brave-browser"):
            if shutil.which(b):
                candidates.append([b, "--app=" + url, "--window-size=1440,900", "--user-data-dir=" + os.path.join(BASE, ".ui-profile")])
    for c in candidates:
        try:
            subprocess.Popen(c, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            continue
    webbrowser.open(url)


if __name__ == "__main__":
    main()
