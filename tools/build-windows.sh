#!/bin/bash
# 打包 easyCC Windows 版（预览）：Windows 自带的 WSL2 + easyCC 自己的小发行版（Alpine + Docker + Python），不需要 Docker Desktop。
#   tools/build-windows.sh [输出目录]
# 产出 easycc-windows-x64-<版本>.zip：解压后双击「安装 easyCC.cmd」。
# 架构：客户端服务、easycc 命令行、端口转发都跑在 WSL 发行版里（Linux 代码原样复用），WSL2 把端口自动转到 Windows 的 localhost；
#       Windows 这边只有启动器：导入发行版、启动服务、用 Edge 的应用窗口打开界面。
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-$HERE/dist}"
VERSION="$(cat "$HERE/VERSION")"
ALPINE="${ALPINE:-3.22}"; MIRROR="${ALPINE_MIRROR:-https://dl-cdn.alpinelinux.org/alpine}"
WORK="${WORK:-${TMPDIR:-/tmp}/easycc-win-build}"
rm -rf "$WORK"; mkdir -p "$WORK" "$OUT"; cd "$WORK"
NAME="easycc-windows-x64-$VERSION"
P="$WORK/$NAME"; mkdir -p "$P/app"
say() { echo "==> $*"; }

say "WSL 发行版：Alpine $ALPINE + Docker + Python"
if [ -n "${WSL_TGZ:-}" ]; then
  cp "$WSL_TGZ" "$P/easycc-wsl.tar.gz"
else
REL="$(curl -fsSL "$MIRROR/v$ALPINE/releases/x86_64/latest-releases.yaml" | awk '/file: alpine-minirootfs/{print $2; exit}')"
curl -fsSL -o mini.tgz "$MIRROR/v$ALPINE/releases/x86_64/$REL"
APKS="$(curl -fsSL "$MIRROR/v$ALPINE/main/$(uname -m)/" | grep -o 'apk-tools-static-[^"]*\.apk' | head -1)"
curl -fsSL -o apks.apk "$MIRROR/v$ALPINE/main/$(uname -m)/$APKS"; tar -xzf apks.apk sbin/apk.static 2>/dev/null
mkdir root; tar -xzf mini.tgz -C root 2>/dev/null || true
./sbin/apk.static --arch x86_64 --root root --keys-dir etc/apk/keys -X "$MIRROR/v$ALPINE/main" -X "$MIRROR/v$ALPINE/community" \
  --no-scripts --no-cache --update-cache add docker containerd runc mount iptables ip6tables bash python3 openssl openssh-keygen coreutils procps \
  iproute2 ca-certificates tzdata 2>&1 | grep -vE "^\(|errors updating directory permissions" || true
cat > root/etc/wsl.conf <<'EOF'
[boot]
command = /sbin/easycc-wsl-boot
[interop]
appendWindowsPath = false
[automount]
options = "metadata"
[user]
default = root
EOF
cat > root/sbin/easycc-wsl-boot <<'EOF'
#!/bin/sh
# 发行版启动时（root）：起 Docker
mkdir -p /var/log /etc/docker
[ -f /etc/docker/daemon.json ] || echo '{"log-driver":"json-file","log-opts":{"max-size":"10m","max-file":"2"},"dns":["223.5.5.5","119.29.29.29","8.8.8.8"]}' > /etc/docker/daemon.json
pgrep -x dockerd >/dev/null || (dockerd --host unix:///var/run/docker.sock >> /var/log/dockerd.log 2>&1 &)
EOF
chmod 755 root/sbin/easycc-wsl-boot
echo "nameserver 223.5.5.5" > root/etc/resolv.conf
rm -rf root/usr/share/man root/usr/share/doc
# 发行版里的文件属主统一成 root（在普通用户下做的）
tar --numeric-owner --owner=0 --group=0 -C root -czf "$P/easycc-wsl.tar.gz" .
fi
mkdir -p "$P/bin"
cp "$HERE/dist/bin/linux-amd64" "$P/bin/easycc-gateway"
say "发行版 $(du -h "$P/easycc-wsl.tar.gz" | cut -f1)"

say "easyCC 程序（在 WSL 里运行）"
cp "$HERE/easycc" "$HERE/VERSION" "$P/app/"
cp -R "$HERE/manager" "$P/app/manager"; rm -rf "$P/app/manager/macos" "$P/app/manager/linux" "$P/app/manager/__pycache__"
cp -R "$HERE/image" "$P/app/image"; rm -rf "$P/app/image/vendor"/*   # 不带任何大文件：系统、软件 都在构建时从国内镜像站下载
find "$P/app" -type d -name __pycache__ -prune -exec rm -rf {} +
cp "$HERE/THIRD_PARTY_NOTICES" "$P/app/"
mkdir -p "$P/app/tools"; cp "$HERE/tools/oci-fetch.py" "$HERE/tools/oci-to-docker.py" "$HERE/tools/base-image.py" "$P/app/tools/"


# Standalone WSL relay only. Keep both the binary and corresponding source out of app/image.
say "独立中转组件"
MH_VER=1.19.36
MH_CACHE="${MIHOMO_CACHE:-$HOME/.cache/easycc-build/mihomo-$MH_VER}"
mkdir -p "$MH_CACHE" "$P/third-party/mihomo"
fetch_checked() {
  local file="$1" digest="$2" url="$3"
  if [ ! -f "$file" ]; then
    curl -fsSL --retry 3 --max-time 300 --proto '=https' --proto-redir '=https' -o "$file.tmp" "$url"
    echo "$digest  $file.tmp" | sha256sum -c -
    mv "$file.tmp" "$file"
  fi
  echo "$digest  $file" | sha256sum -c -
}
fetch_checked "$MH_CACHE/core.gz" fd5dffb1d8b3a9428fc63b42dc31c7620165cb46a76e0fe313eb1d41ef4d0f69 \
  "https://github.com/MetaCubeX/mihomo/releases/download/v$MH_VER/mihomo-linux-amd64-compatible-v$MH_VER.gz"
fetch_checked "$MH_CACHE/source.tar.gz" 5aa7833cb1aa17b39131f6423da2c87180d7a7e18a556634b3339b809b00122a \
  "https://codeload.github.com/MetaCubeX/mihomo/tar.gz/refs/tags/v$MH_VER"
gzip -dc "$MH_CACHE/core.gz" > "$P/bin/easycc-mihomo"
chmod 755 "$P/bin/easycc-mihomo"
cp "$MH_CACHE/source.tar.gz" "$P/third-party/mihomo/mihomo-$MH_VER.tar.gz"
tar xOzf "$MH_CACHE/source.tar.gz" "mihomo-$MH_VER/LICENSE" > "$P/third-party/mihomo/LICENSE"
echo "Mihomo v$MH_VER (unmodified), MetaCubeX contributors. Source and license in third-party/mihomo. https://github.com/MetaCubeX/mihomo/releases/tag/v$MH_VER" >> "$P/app/THIRD_PARTY_NOTICES"

say "Windows 启动器"
cp "$HERE/tools/easyCC.ps1" "$P/easyCC.ps1"
cat > "$P/easyCC.cmd" <<'EOF'
@echo off
start "" powershell -NoProfile -STA -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0easyCC.ps1"
EOF
cat > "$P/安装 easyCC.cmd" <<'EOF'
@echo off
chcp 65001 >nul
set DEST=%LOCALAPPDATA%\easyCC\app
echo 正在安装到 %DEST% ...
robocopy "%~dp0." "%DEST%" /E /NFL /NDL /NJH /NJS /R:2 /W:1
if errorlevel 8 (
  echo 安装失败，请检查磁盘空间和文件夹权限。
  pause
  exit /b 1
)
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Programs')+'\easyCC.lnk');$s.TargetPath='%DEST%\easyCC.cmd';$s.WorkingDirectory='%DEST%';$s.WindowStyle=7;$s.Save();$d=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\easyCC.lnk');$d.TargetPath='%DEST%\easyCC.cmd';$d.WorkingDirectory='%DEST%';$d.WindowStyle=7;$d.Save()"
echo 已安装：开始菜单和桌面都有 easyCC。
start "" "%DEST%\easyCC.cmd"
EOF
sed -i 's/$/\r/' "$P/easyCC.cmd" "$P/安装 easyCC.cmd"
# Windows PowerShell 5.1 读 UTF-8 脚本要带 BOM，否则中文乱码
printf '\xef\xbb\xbf' | cat - "$P/easyCC.ps1" > "$P/easyCC.ps1.tmp" && mv "$P/easyCC.ps1.tmp" "$P/easyCC.ps1"

say "打包"
(cd "$WORK" && rm -f "$OUT/$NAME.zip" && python3 -c "
import os, sys, zipfile
z = zipfile.ZipFile(sys.argv[1], 'w', zipfile.ZIP_DEFLATED)
for d, _, fs in os.walk(sys.argv[2]):
    for f in fs:
        p = os.path.join(d, f); z.write(p, os.path.relpath(p, os.path.dirname(sys.argv[2])))
z.close()" "$OUT/$NAME.zip" "$NAME")
ls -la "$OUT/$NAME.zip"
