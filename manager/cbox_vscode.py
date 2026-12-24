"""Install the matching Microsoft server over local SSH when remote download is forced."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile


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
