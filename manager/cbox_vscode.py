"""Install the matching Microsoft server over local SSH when remote download is forced."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading

_ssh_lock = threading.Lock()


def prepare(name, editor):
    settings = Path.home() / "Library/Application Support/Code/User/settings.json"
    if not settings.is_file() or not re.search(r'^\s*"remote\.SSH\.localServerDownload"\s*:\s*"off"', settings.read_text(), re.M):
        return
    product = Path(editor).resolve().parents[1] / "product.json"
    if not product.is_file():
        return
    data = json.loads(product.read_text())
    commit = data.get("commit", "")
    if data.get("applicationName") != "code" or not re.fullmatch("[a-f0-9]{40}", commit):
        return
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "easycc-" + name]
    arch = subprocess.check_output(ssh + ["uname -m"], timeout=15, text=True).strip()
    platform = {"x86_64": "x64", "aarch64": "arm64"}[arch]
    server = ".vscode-server/cli/servers/Stable-" + commit + "/server"
    cli = ".vscode-server/code-" + commit
    for artifact, path, executable in [("cli-alpine-", cli, cli), ("server-linux-", server, server + "/bin/code-server")]:
        if subprocess.run(ssh + ["test -x " + executable], timeout=15).returncode == 0:
            continue
        with tempfile.TemporaryDirectory() as folder:
            headers = Path(folder) / "headers"
            archive = Path(folder) / "server.tar.gz"
            url = "https://update.code.visualstudio.com/commit:%s/%s%s/stable" % (commit, artifact, platform)
            subprocess.run(["/usr/bin/curl", "-q", "--proto", "=https", "-fsSL", "--max-time", "180", "-D", str(headers),
                            "-o", str(archive), url], check=True)
            digest = re.search(r"^x-sha256: *([0-9a-f]{64})", headers.read_text(), re.I | re.M)
            with archive.open("rb") as f:
                if not digest or hashlib.file_digest(f, "sha256").hexdigest() != digest[1]:
                    raise ValueError("VS Code 下载校验失败")
                f.seek(0)
                # Unpack inside the guest, never follow links in the guest's home on macOS.
                command = """set -eu
umask 077
mkdir -p .vscode-server
d=$(mktemp -d .vscode-server/tmp.XXXXXX)
trap 'rm -rf "$d"' EXIT
"""
                if path == cli:
                    command += 'tar xzf - -C "$d" code; test -x "$d/code"; mv -T "$d/code" ' + cli
                else:
                    command += ('mkdir -p ' + server + '; tar xzf - -C "$d" --strip-components=1; '
                                'test -x "$d/bin/code-server"; rmdir ' + server + '; mv -T "$d" ' + server)
                subprocess.run(ssh + [command], stdin=f, timeout=150, check=True)

# Windows VS Code runs its SSH client on Windows, not in the manager distro.
# Only constant PowerShell source is passed as a command. The validated alias
# arrives separately on stdin and never contains a workstation path.
_WINDOWS_EDITOR = r"""
$ErrorActionPreference = 'Stop'
$alias = [Console]::ReadLine()
if ($alias -notmatch '^easycc-[A-Za-z0-9_-]+$') { exit 2 }
$apps = @(
    @{exe='Code.exe'; dir='Microsoft VS Code'; cli='code.cmd'; ext='ms-vscode-remote.remote-ssh'; home='.vscode'; tag='code'},
    @{exe='Cursor.exe'; dir='cursor'; cli='cursor.cmd'; ext='anysphere.remote-ssh'; home='.cursor'; tag='cursor'}
)
foreach ($app in $apps) {
    $exe = $app.exe
    $paths = @()
    foreach ($base in @("$env:LOCALAPPDATA\Programs",$env:ProgramFiles,${env:ProgramFiles(x86)})) {
        if ($base) { $paths += Join-Path $base ($app.dir+'\'+$exe) }
    }
    foreach ($key in @('HKCU:', 'HKLM:')) {
        $reg = Get-Item -LiteralPath "$key\Software\Microsoft\Windows\CurrentVersion\App Paths\$exe" -ErrorAction SilentlyContinue
        if ($reg) { $paths += ([string]$reg.GetValue('')).Trim('"') }
    }
    $cli = Get-Command $app.cli -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cli) { $paths += Join-Path (Split-Path (Split-Path $cli.Source)) $exe }
    $paths += @(Get-Process -Name ([IO.Path]::GetFileNameWithoutExtension($exe)) -ErrorAction SilentlyContinue | ForEach-Object { $_.Path })
    foreach ($path in $paths) {
        if (!$path -or !(Test-Path -LiteralPath $path -PathType Leaf)) {continue}
        $folder = Join-Path $env:USERPROFILE ($app.home+'\extensions')
        $installed = Get-ChildItem -LiteralPath $folder -Directory -Filter ($app.ext+'-*') -ErrorAction SilentlyContinue | Select-Object -First 1
        if (!$installed -and (Test-Path -LiteralPath (Join-Path (Split-Path $path) 'data\extensions'))) {
            $installed = Get-ChildItem -LiteralPath (Join-Path (Split-Path $path) 'data\extensions') -Directory -Filter ($app.ext+'-*') | Select-Object -First 1
        }
        if (!$installed) {
            Start-Process -FilePath $path -ArgumentList @('--open-url',($app.tag.Replace('code','vscode')+':extension/'+$app.ext))
            Write-Output ($app.tag+'-extension')
            exit 0
        }
        if (!(Get-Command ssh.exe -CommandType Application -ErrorAction SilentlyContinue)) {
            Write-Output 'ssh'
            exit 0
        }
        Write-Output ('ready-'+$app.tag)
        if ([Console]::ReadLine() -ne 'open') {exit 0}
        Start-Process -FilePath $path -ArgumentList @('--folder-uri',('vscode-remote://ssh-remote+'+$alias+'/workspace'))
        Write-Output $app.tag
        exit 0
    }
}
Write-Output 'missing'
"""


def _windows_ssh(base, alias, port):
    # Keep Windows paths out of the Linux SSH configuration and vice versa.
    base = Path(base)
    if (base.name != ".easycc" or not base.is_absolute() or not (base / "id_ed25519").is_file()
            or not re.fullmatch(r"easycc-[A-Za-z0-9_-]+", alias) or not 0 < int(port) < 65536):
        raise ValueError("invalid environment")
    folder = base.parent / ".ssh"
    folder.mkdir(mode=0o700, exist_ok=True)
    config, managed = folder / "config", base / "ssh_config_windows"
    if any(p.is_symlink() for p in (folder, config, managed)):
        raise ValueError("SSH symlink")
    include = b"Include ~/.easycc/ssh_config_windows"
    raw = config.read_bytes() if config.exists() else b""
    raw.decode("utf-8")
    if b"\0" in raw or raw.startswith(b"\xef\xbb\xbf"):
        raise ValueError("unsupported SSH config encoding")
    if re.search(rb"(?im)^\s*Host\s+[^\r\n]*\b" + re.escape(alias.encode()) + rb"(?=\s|$)", raw):
        raise ValueError("alias already configured")
    previous = managed.read_bytes() if managed.exists() else b""
    begin = "# easyCC " + alias
    end = "# end " + alias
    entry = (f"{begin}\nHost {alias}\n  HostName 127.0.0.1\n  User dev\n  Port {int(port)}\n"
             f"  IdentityFile ~/.easycc/id_ed25519\n  IdentitiesOnly yes\n  HostKeyAlias {alias}\n"
             f"  UserKnownHostsFile ~/.easycc/known_hosts_windows\n  StrictHostKeyChecking accept-new\n"
             f"Host *\n{end}\n")
    body = re.sub("(?ms)^" + re.escape(begin) + "\\n.*?^" + re.escape(end) + "\\n",
                  "", previous.decode("utf-8"))
    def write(path, data):
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            f.write(data)
        try:
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)
    if entry.encode() not in previous:
        write(managed, (entry + body).encode())
    if include not in raw.splitlines():
        if raw and not (folder / "config.easycc-backup").exists():
            with (folder / "config.easycc-backup").open("xb") as backup:
                backup.write(raw)
        if (config.read_bytes() if config.exists() else b"") != raw:
            raise ValueError("SSH config changed")
        write(config, include + b"\r\n" + raw)


def windows_open(name, base, port):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        return {"ok": False, "message": "环境名称无效"}
    alias = "easycc-" + name
    command = ["/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
               "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_EDITOR]
    try:
        # Discovery and launch are separate so missing editors never change SSH files.
        def run(open_editor):
            p = subprocess.run(command, input=(alias + "\n" + ("open\n" if open_editor else "")).encode(),
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, cwd="/mnt/c")
            if p.returncode or not p.stdout.strip():
                return ""
            return p.stdout.decode("ascii", "replace").strip().splitlines()[-1]
        status = run(False)
        if status in ("ready-code", "ready-cursor"):
            with _ssh_lock:
                _windows_ssh(base, alias, port)
            status = run(True)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return {"ok": False, "message": "无法准备 Windows SSH 配置，请检查密钥、配置文件和同名主机"}
    messages = {"code": "已请求 Windows VS Code 连接环境", "cursor": "已请求 Windows Cursor 连接环境",
                "code-extension": "请在 VS Code 安装 Remote - SSH 扩展后重试",
                "cursor-extension": "请在 Cursor 安装 Remote SSH 扩展后重试",
                "ssh": "请先启用 Windows 可选功能中的 OpenSSH 客户端",
                "missing": "Windows 未找到 VS Code 或 Cursor，请先打开编辑器后重试"}
    return {"ok": status in ("code", "cursor"), "message": messages.get(status, "Windows 编辑器启动失败，请检查 PowerShell 和安装路径")}
