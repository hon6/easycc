#!/bin/bash
# 打包「easyCC.app」：用户装好就能用，不需要另装 Docker / Python / Chrome。
# 在 Mac 上运行（需要 Xcode 命令行工具里的 swiftc，只有打包的机器需要）。
#
#   manager/macos/build-app.sh [输出目录]          默认输出到 dist/
#   APP_ARCH=x86_64 manager/macos/build-app.sh ...   Intel 版（没有 Apple container，只用自带虚拟机；材料用 x86_64 的）
#
# 需要的材料（默认在 ~/.claude-box-dev/dl，可用环境变量指定）：
#   需要独立 Python、Docker CLI 和带隔离网卡支持的系统盘。
set -euo pipefail
HERE="$(cd "$(dirname "$0")/../.." && pwd)"
DL="${DL:-$HOME/.claude-box-dev/dl}"
APP_ARCH="${APP_ARCH:-arm64}"                    # arm64（Apple 芯片）/ x86_64（Intel）
case "$APP_ARCH" in arm64) VMARCH=arm64 ;; x86_64) VMARCH=amd64 ;; *) echo "APP_ARCH 只能是 arm64 或 x86_64" >&2; exit 2 ;; esac
if [ "$APP_ARCH" = arm64 ]; then PYTHON_TGZ="${PYTHON_TGZ:-$DL/python.tar.gz}"; else PYTHON_TGZ="${PYTHON_TGZ:-$DL/python-x86_64.tar.gz}"; fi
OUT="${1:-$HERE/dist}"
APP="$OUT/easyCC.app"
VERSION="${VERSION:-$(cat "$HERE/VERSION" 2>/dev/null || echo 0.1.0)}"

[ -f "$PYTHON_TGZ" ] || { echo "缺少 Python" >&2; exit 1; }
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
echo "==> 准备 $APP"
rm -rf "$APP"
R="$APP/Contents/Resources"
mkdir -p "$APP/Contents/MacOS" "$R/bin" "$R/runtime/kernel" "$R/runtime/images" "$R/app"

echo "==> 原生外壳"
swiftc -O -target "$APP_ARCH-apple-macos12.0" -o "$APP/Contents/MacOS/EasyCC" "$HERE/manager/macos/EasyCC.swift" -framework Cocoa -framework WebKit

tar -xzf "$PYTHON_TGZ" -C "$R"          # 解出来是 python/
rm -rf "$R/python/lib/python3."*/test "$R/python/lib/python3."*/idlelib "$R/python/lib/python3."*/tkinter "$R/python/lib/python3."*/turtledemo
"$R/python/bin/python3" -c 'import ssl, json, http.server, tarfile; print("   Python", __import__("sys").version.split()[0], "可用")'

echo "==> easycc 和客户端"
cp "$HERE/easycc" "$HERE/VERSION" "$R/app/"
cp -R "$HERE/manager" "$R/app/manager"
rm -rf "$R/app/manager/macos" "$R/app/manager/__pycache__"
cp -R "$HERE/image" "$R/app/image"
rm -rf "$R/app/image/vendor"/*   # 不带任何大文件：系统、软件 都在构建时从国内镜像站下载
find "$R/app" -type d -name __pycache__ -prune -exec rm -rf {} +
cp "$HERE/THIRD_PARTY_NOTICES" "$R/app/"
mkdir -p "$R/app/tools" && cp "$HERE/tools/oci-fetch.py" "$HERE/tools/oci-to-docker.py" "$HERE/tools/base-image.py" "$R/app/tools/"

# macOS 用的虚拟机运行时（Alpine + Docker）：tools/build-vm-image.sh 做好放在 VM_SRC；docker 命令行静态包 DOCKER_TGZ
VM_SRC="${VM_SRC:-$HERE/dist/vm/$VMARCH}"; DOCKER_TGZ="${DOCKER_TGZ:-$DL/docker-$VMARCH.tgz}"
if [ -f "$VM_SRC/rootfs.img.gz" ] && [ -f "$DOCKER_TGZ" ]; then
  echo "==> easyCC 虚拟机（macOS）"
  mkdir -p "$R/vm" "$R/bin"
  cp "$VM_SRC/kernel" "$VM_SRC/initramfs.gz" "$VM_SRC/rootfs.img.gz" "$VM_SRC/VERSION" "$R/vm/"
  grep -q '^isolated=1 ' "$R/vm/VERSION" || { echo "需要隔离版虚拟机系统"; exit 1; }
  swiftc -O -target "$APP_ARCH-apple-macos12.0" -o "$R/vm/easycc-vm" "$HERE/vm/host/easycc-vm.swift" -framework Virtualization
  cp "$HERE/dist/bin/darwin-$VMARCH" "$R/bin/easycc-gateway"
  codesign -f -s - "$R/bin/easycc-gateway"
  codesign -f -s - --entitlements "$HERE/vm/host/easycc-vm.entitlements" "$R/vm/easycc-vm"
  tar -xzf "$DOCKER_TGZ" -C "$work" docker/docker && cp "$work/docker/docker" "$R/bin/docker"
else
  echo "缺少虚拟机材料" >&2; exit 1
fi

echo "==> 启动器"
cat > "$R/bin/easycc-server" <<'LAUNCH'
#!/bin/bash
# 由 EasyCC 原生外壳调用：拉起 App 自带的容器运行时，再启动管理服务（第一行输出客户端地址）
#   easycc-server --runtime-only   只拉起容器运行时（客户端更改存储位置后用）
R="$(cd "$(dirname "$0")/.." && pwd)"
SUP="$HOME/Library/Application Support/easyCC"
# 存储位置在外置盘、盘没接上：提示接上后重试（不能在这时建空目录，否则数据「消失」）
while :; do
  miss=""
  for d in "$HOME/.easycc" "$SUP" "$SUP/container"; do [ -L "$d" ] && [ ! -e "$d" ] && miss="$(readlink "$d")" && break; done
  [ -z "$miss" ] && break
  [ "${1:-}" = --runtime-only ] && { echo "存储位置不可用：$miss" >&2; exit 1; }
  b="$(osascript -e "button returned of (display dialog \"easyCC 的存储位置不可用：\n$miss\n\n外置盘没接上？接上后点「重试」。\" buttons {\"退出\", \"重试\"} default button \"重试\" with icon caution with title \"easyCC\")" 2>/dev/null)"
  [ "$b" = 重试 ] || exit 1
done
mkdir -p "$SUP/container" "$SUP/logs" "$HOME/.easycc"
exec 2>>"$SUP/logs/launcher.log"
echo "---- $(date '+%F %T') 启动 ${1:-}" >&2
export LANG="${LANG:-en_US.UTF-8}"
export PATH="$R/bin:$R/python/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export EASYCC_PYTHON="$R/python/bin/python3"
[ "${1:-}" = --runtime-only ] && exit 0
# 编译缓存（__pycache__）放到应用程序支持目录：往 App 包里写文件会让签名失效
exec "$R/python/bin/python3" -I -X pycache_prefix="$SUP/pycache" "$R/app/manager/cbox_manager.py" "$@"
LAUNCH
chmod +x "$R/bin/easycc-server"

echo "==> 图标"
if command -v qlmanage >/dev/null && command -v iconutil >/dev/null; then
  cp "$HERE/manager/macos/icon.svg" "$work/icon.svg"
  if qlmanage -t -s 1024 -o "$work" "$work/icon.svg" >/dev/null 2>&1 && [ -f "$work/icon.svg.png" ]; then
    mkdir -p "$work/AppIcon.iconset"
    for s in 16 32 128 256 512; do
      sips -z $s $s "$work/icon.svg.png" --out "$work/AppIcon.iconset/icon_${s}x${s}.png" >/dev/null
      sips -z $((s*2)) $((s*2)) "$work/icon.svg.png" --out "$work/AppIcon.iconset/icon_${s}x${s}@2x.png" >/dev/null
    done
    iconutil -c icns "$work/AppIcon.iconset" -o "$R/AppIcon.icns" || true
  fi
fi

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>easyCC</string>
  <key>CFBundleDisplayName</key><string>easyCC</string>
  <key>CFBundleIdentifier</key><string>cn.betac.easycc</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>EasyCC</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>LSArchitecturePriority</key><array><string>$APP_ARCH</string></array>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST

echo "==> 签名"
codesign --force -s - "$APP"
xattr -cr "$APP" 2>/dev/null || true
codesign --verify "$APP"
du -sh "$APP"
echo "已生成：$APP"
