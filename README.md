# easyCC

给 AI 编程 Agent 用的独立环境。在你的电脑上开出互相隔离的小环境，每个环境有自己的网络出口、浏览器、时区和语言；Claude Code、Codex、Gemini CLI 等装进去就能用，代码仍然留在你自己的硬盘上。

**[官网与各平台下载](https://easycc.betac.cn/#download)** · [Windows x64 直连下载（0.10.6 预览版）](https://easycc.betac.cn/releases/easycc-windows-x64-0.10.6.zip) · [GitHub 0.10.6 预览版](https://github.com/hon6/easycc/releases/tag/v0.10.6)

![easyCC 客户端的环境列表](site/img/envs.webp)

开源、免费，不用注册账号。支持 macOS（Apple 芯片和 Intel）、Windows（预览）和 Linux。

## 它做什么

- **隔离网卡**。工作环境只接入 TAP 网卡。宿主网关通过选定的 SOCKS5 或 HTTP CONNECT 节点出网，连接失败不回退直连。工作环境没有 Clash 服务、代理监听端口或节点凭据。DNS 通过选定链路访问 1.1.1.1 的 HTTPS DNS 服务。单跳 SOCKS5 可选 UDP，需要同地址中继。
- **联网检查**。防火墙默认封锁普通应用的外网。出口地区、DNS、时区和语言等检查通过后才放行。网卡离线时没有默认路由，桌面和本地文件仍然可用。网络诊断仍能观察到出口地址、时延和协议差异。
- **地区一致**：Ubuntu 24.04，时区、浏览器语言按出口 IP 自动匹配；每个环境有自己的网卡地址、主机名、字体组合和分辨率。
- **家用桌面**。新建时可选离线桌面，提供任务栏、文件夹、浏览器、文本编辑器和计算器。点击项目目录下的显示器图标打开，Mac 支持双向文本剪贴板和可选的系统屏幕共享。
- **管理后台**。查看网络和出口检查结果、暂停或恢复外网、切换项目目录以及管理浏览器和 Agent。代理设置在宿主机客户端修改。
- **SSH**：VS Code / Cursor Remote-SSH 直接连。
- **Kiteline**：amd64 镜像自带（无界面模式），后台显示配对二维码和 6 位验证码。

## 客户端热更新

从 0.10.5 开始，在「设置 → 客户端热更新」点「检查更新」可以查看当前安装版对应的补丁。勾选「启动时检查」后，客户端启动时会向官网查询可用补丁。默认关闭，安装需要手动确认。0.10.4 及更早版本需要先完整安装一次。

- 支持管理界面和 Python 管理服务。安装时保留本机监听端口、登录状态、虚拟机和网关进程。页面会刷新，未提交的表单、内存中的任务历史和临时测试结果可能丢失。正在运行或排队的任务会阻止切换版本。
- 安装前检查签名、适用版本、清单有效期、SHA-256 和文件列表，并在独立进程试载入管理服务。重启时再次验证已安装补丁。如果补丁损坏或载入失败，自动尝试上一版本。可用时也可选「回退上一版」。回退不会还原用户数据。
- 原生外壳、更新器、公钥、第三方依赖、命令行、端口转发、虚拟机和网关仍随完整安装包升级。Linux 系统需要 OpenSSL 命令行工具。补丁按安装版分别存放在 `~/.local/state/easycc/updates/`，Windows 版位于 easyCC 自己的 WSL 发行版内。

维护者可以参阅[签名和发布热更新](tools/HOTFIX.md)。

## 客户端（环境管理器）

代理库支持添加、编辑、检测、1 MiB HTTPS 下载测速、本机 Clash 端口和订阅导入。支持普通 HTTP CONNECT、SOCKS5、Clash YAML 或 Base64 列表。订阅地址仅在本机使用一次。其他协议可以先在本机 Clash 中选好，再把其监听端口作为中转。请检查外部代理的分流规则。首跳配置为域名时需要宿主机解析该节点地址。

在「代理库」中点击「导入订阅」，选择本地文件或粘贴 HTTPS 地址，大小上限为 2 MiB。导入时会跳过重复节点和不支持的协议。也可点击「使用本机 Clash」添加正在监听的端口。

在使用 Clash Verge Rev 的 Windows 和 Mac 上，进入「代理库 → 编辑落地代理 → 上游中转」，可以选择「Clash 独立节点」。easyCC 只读取本机生效配置中直接列出的节点，每个使用它的环境分别运行一个临时的本机中转。电脑上的 Clash 选择、规则和 TUN 设置保持原样。节点删除或配置变化后需重新选择并测试，独立中转的凭据不会出现在手机订阅里。选择「本机 Clash」端口则会跟随电脑的线路。

Windows 版从当前用户的 AppData 读取 Clash Verge Rev 生效配置，也支持从 profiles.yaml 定位当前订阅文件。独立中转组件只安装在 easyCC 的 WSL 管理端。0.10.6 安装第 1 号补丁或 0.10.5 安装第 2 号补丁后，在「上游中转」首次点击「安装独立中转组件」（约 24 MB），选择节点并测试连接。订阅变更后可点击「刷新节点」。

### 用小火箭连接电脑共享的线路

在装有 Mihomo 或 Clash Verge Rev 的 Mac 或 Linux 电脑上启动环境。打开环境的「更多 → 手机共享（小火箭）」，选择手机能访问的局域网地址，点「开启共享」。在同一局域网内用 Shadowrocket 扫码，选中 easyCC 节点，把「全局路由」设为「代理」并连接。共享只支持 TCP，手机端的 DNS、UDP 和未被 VPN 接管的系统流量仍由手机控制。

电脑用独立的 Mihomo 进程按环境配置连接中转和落地，动态出口可能变化。二维码只包含电脑的局域网地址、端口和本次共享的 Shadowsocks 密钥。不要转发二维码。填写了「网络」中的 IP 白名单时，仅列表内的设备能连接。未填写时，局域网内持有码的设备均能使用。手机共享开关独立于端口映射，无需打开其他局域网权限。

共享期间请保持环境和管理服务运行。关闭弹窗后共享继续，可从环境列表点「手机共享中」停止。环境停机、联网检查关闭、线路或局域网设置变更、管理服务重启时，共享停止。重新开启后请重新扫码。

Windows 0.10.5 补丁 7 和 0.10.6 补丁 6 起，独立中转会从 Clash Verge 生效配置和当前订阅读取匹配节点域名的 `proxy-server-nameserver-policy` 和 `nameserver-policy`。日志显示匹配的解析器数量，隐藏专属路径。订阅若为某个 DoH 地址指定 `#skip-cert-verify=true`，该解析器会跳过证书校验，无法核验其身份。HTTPS 连通性测试仍会校验证书。「改用阿里加密 DNS」会覆盖该节点的订阅规则。更新后重启已运行的关联环境使新规则生效。

编辑落地代理时，可在「上游中转」中指定一个节点。环境和库内检测都会按两跳顺序连接。单跳 SOCKS5 可勾选「支持 UDP」，新绑定的网卡会默认启用该选项。HTTP 和链式代理仅支持 TCP。

点击「测试连接」，通过后 5 分钟内可保存。修改配置后需要重新测试。若勾选 UDP，客户端还会通过 SOCKS5 中继向 1.1.1.1 发送 example.com 的 DNS 测试请求。下载测速与连通性分开显示。修改连接信息会重启正在使用的关联环境，请先保存工作。

新建浏览器或家用桌面环境无需选择项目。可以用下列方法打开链接。
- 客户端里点「打开链接」，或者每行的链接按钮；
- 命令行 `./easycc open <环境> <链接>`；
- 「设置」里把「发送到 easyCC」拖到电脑浏览器的书签栏，看到链接点一下就能选环境打开。

```bash
./easycc ui                          # 打开客户端（以应用窗口打开，没有地址栏）
./manager/macos/make-app.sh              # 生成「easyCC.app」到 ~/Applications，可拖到程序坞
```

客户端和 `easycc` 命令共用 `~/.easycc` 里的数据，两边可以混着用。客户端需要 python3（Mac 上装好 Xcode 命令行工具即可）。

## 用 easycc 命令

```bash
./tools/build-gateway.sh             # 从源码运行前需要 Go 1.26.3 或更高版本
./easycc build                       # Mac 内置虚拟机和 WSL 载入校验过的 amd64 底包
./easycc create us1 --dir ~/code/myapp --proxy 'socks5://user:pass@1.2.3.4:1080'
                                         # 项目根目录默认是 ~/code（--root 可指定），后台里可以切换其下的任意项目
./easycc start us1                   # 联网检查未通过时只开放本地服务
./easycc admin us1                   # 管理后台
./easycc claude us1                  # 在容器里跑 claude（tmux 里，可由 Kiteline 接管）
./easycc code us1                    # VS Code Remote-SSH 打开 /workspace
./easycc project us1                 # 换项目：Mac 上弹出访达选择窗口；根目录外的会改挂载并重启
```

Mac 使用内置的隔离虚拟机，Windows 使用 WSL2。Linux 需要支持 /dev/net/tun 的 Docker 或 Podman。工作环境的网络隔离不覆盖宿主机的安装、更新、测速或用户单独运行的外部代理。
宿主机在 ~/.easycc/<实例>/conf/config.env 保存节点配置，guest/ 仅包含获准共享的设置。home/ 保存用户数据。包含登录信息或密码的导出文件需要妥善保管。

## Docker Compose（Linux x86_64）

```bash
./tools/build-gateway.sh linux amd64
cp .env.example .env    # 填写 PROXY_URL，项目目录应与 .env 隔离
DOCKER_CONFIG=$(mktemp -d) docker compose up -d --build
docker compose logs     # 里面有管理后台令牌、VNC 密码
```

工作容器不挂载 .env。单独的网关服务负责联网和本机管理端口。修改 .env 后重新创建两项服务。管理地址为 http://127.0.0.1:7681/ 。

## 访问环境里的开发服务（localhost）

每个环境的浏览器访问 `localhost` 就是这个环境自己的：Claude Code 在环境里跑 `npm run dev` 监听 3000，在这个环境的浏览器里打开 `http://localhost:3000` 即可。电脑本身的 localhost 不受影响。

可选（默认关）：环境设置「高级」里打开「也把环境里的端口转到电脑的 localhost」（或配置里 `FORWARD_LOCALHOST=1`），环境里的端口会自动转到电脑上（被占用时顺延），`easycc ports <环境>` 查看。

## 项目目录

容器挂载的是**项目根目录**（`/projects`），`/workspace` 指向当前项目。根目录下的项目可以在管理后台或用 `easycc project` 随时切换，不用重启。容器能看到根目录下的所有文件，所以根目录不要设成主目录：不写 `--root` 时，如果项目的上一级是主目录，就只挂项目本身。

## 注意

- 容器必须带 `--cap-add NET_ADMIN`，否则防火墙装不上，容器会拒绝启动。
- Kiteline 官方 Linux 版只有 x86_64。在 Apple 芯片 Mac 上，amd64 镜像经 Rosetta 运行，会比原生慢一些。
- 容器不在局域网里，手机要经 Kiteline 远程连接（中继）连进来。
- 机房 IP 更容易被风控，长期使用建议用住宅 IP（管理后台的环境检查会标出来）。

## 各平台安装包

| 平台 | 运行时 | 打包 |
| --- | --- | --- |
| macOS 13 及以上（Apple 芯片） | 内置 Alpine 虚拟机和 Rosetta | `manager/macos/build-app.sh` |
| macOS 12 及以上（Intel） | 内置 x86_64 虚拟机 | `APP_ARCH=x86_64 manager/macos/build-app.sh` |
| Linux | 系统里的 Docker 或 Podman | `tools/build-linux.sh` → `easycc-linux-*.tar.gz`，解压后 `./install.sh` |
| Windows（预览） | Windows 自带的 WSL2 + easyCC 自己的发行版 | `tools/build-windows.sh` → `easycc-windows-x64-*.zip` |

- 虚拟机系统：`tools/build-vm-image.sh arm64|amd64`（在 Linux 上做，不需要 root）。虚拟机程序 `vm/host/easycc-vm.swift`，虚拟机里的启动脚本和 vsock 代理在 `vm/guest/`。命令：`easycc vm start|stop|status`。
- Mac 和 Windows 从官网载入经 SHA-256 校验的底包。Linux 从 image/Dockerfile 构建。先执行 tools/build-gateway.sh，打包时指定目标系统和架构。

## 环境里的 AI agent

环境默认不预装 agent。环境后台「Agent」页一键安装 Claude Code、Codex、Gemini CLI、Cursor、Copilot、opencode、Qwen Code、Kimi，安装过程实时显示。
npm 程序包由电脑本机从国内镜像下载、放进环境的 npm 缓存再安装（环境自己的流量照样全走代理）。清单在 `image/rootfs/usr/local/lib/cbox/agents.py`。

**agent 知道自己在哪**：环境说明（`image/rootfs/usr/local/share/easycc/agent-guide.md`）每次启动由 `cbox-agentenv` 装进 Claude Code 的系统级 `/etc/claude-code/CLAUDE.md`，以及 Codex / Gemini / Qwen / opencode 的全局说明文件（只替换带标记的一段）。核心意思：这里只是 agent 的轻量运行环境（内存小、项目从电脑挂载），读写代码、git 在这里做；装依赖、构建、测试、开发服务器到电脑上做（`ssh host`，技能 `easycc-host`）；外网被关时如实告诉用户，不要绕过。`easycc-env` 输出实时现状（资源、项目在电脑上的路径、能否连电脑、外网状态），Claude Code 每个会话开始时由钩子（`/etc/claude-code/managed-settings.json`）自动带上。

### 环境内的模拟 GPS

在「编辑环境 → 网络」打开「模拟 GPS · 跟随出口城市」。默认关闭。修改时会重启环境，请先保存工作。启动后支持 GPSD JSON 的应用可在环境内连接 `127.0.0.1:2947`。此端口不自动转发。服务提供只读的 WATCH、POLL、VERSION 和设备信息，坐标标为城市级模拟数据。没有硬件卫星数据、NMEA 串流或 GeoClue 接口。

有应用订阅时约每 30 秒经当前网卡请求一次 IPinfo，订阅者共享结果。网络检查关闭、暂停或出口变化时，下一次读取会核对状态。无法验证时返回无定位状态（mode 1），不带经纬度。实际链路中断到发现故障可能有延迟。应用可以识别模拟来源。此开关不更改浏览器权限，也无法决定第三方服务判断的地区。

### 在 Claude Code 中按需查询模拟位置

如需在 Claude Code 中使用 `/easycc-location`，在目标环境内以普通用户执行一次以下命令。技能保存在该环境的用户目录里，也可通过终端命令 `easycc-location` 调用。

```sh
mkdir -p ~/.claude/skills ~/.local/bin
cp -Rn /usr/local/share/easycc/skills/easycc-location ~/.claude/skills/
chmod u+x ~/.claude/skills/easycc-location/scripts/easycc-location
ln -s ~/.claude/skills/easycc-location/scripts/easycc-location ~/.local/bin/easycc-location
```

每次查询会通过环境网卡向 IPinfo 发起一次 HTTPS 请求。只有最近 10 分钟内的联网检查通过，且查询前后的出口都与 IPinfo 看到的地址一致，才返回城市级近似坐标。查询结果会标明模拟来源，在 Claude Code 中调用时会进入会话。此功能不修改系统 GPS、浏览器权限或服务端的地区判断。

## 资源伸缩与休眠

- **按负载伸缩**（Docker、Podman、easyCC 虚拟机）：CPU 持续用满、内存接近上限时自动加配额，最多到设置值的 2 倍，闲下来收回。只调配额，环境里看到的核数不变。
- **空闲休眠**（所有运行时）：没有 SSH / 桌面 / 后台连接、没有 agent 在跑、CPU 也闲着，超过设定时间（默认 30 分钟）就停下环境，内存全部还给电脑，数据都在。
- **自动唤醒**：点启动、打开链接、SSH 或 VS Code 连接时唤醒（`~/.easycc/ssh_config` 里的 `Match … exec` 调 `easycc wake`）。
- Apple 的虚拟化框架不会把客户机释放的内存还给 macOS，所以 Mac 上省内存靠休眠，不靠内存气球。

## 数据与隐私

- 环境数据都在本机的 `~/.easycc/`，项目目录是从电脑挂进环境的，代码不会上传到任何地方。
- 客户端默认每 10 分钟发一次匿名使用统计：随机设备号、系统版本、CPU 和内存大小、客户端版本、环境数量和用量、出口国家、装了哪些 agent。不发环境名、备注、项目、代理地址、出口 IP 和任何登录数据。「设置 → 隐私」里可以关掉；实现在 `manager/cbox_manager.py` 的 `telemetry_report`。

## 目录

| 目录 | 内容 |
| --- | --- |
| `easycc` | 命令行（bash）：建环境、启动、停止、SSH、端口转发等 |
| `manager/` | 客户端：本机管理服务（Python 标准库）+ 网页界面；`macos/` 是原生外壳，`linux/` 是 Linux 的启动器 |
| `image/` | 环境镜像：Dockerfile 和镜像里的脚本（防火墙、联网检查、环境后台、agent 安装） |
| `vm/` | Mac 虚拟机、启动脚本和跨平台网关 |
| `tools/` | 打包和构建工具 |
| `site/` | 官网 |

## 参与

问题和建议请提 [Issue](https://github.com/hon6/easycc/issues)，也欢迎直接发 Pull Request。

## 许可

[MIT](LICENSE)
