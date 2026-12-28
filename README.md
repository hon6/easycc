# easyCC

给 AI 编程 Agent 用的独立环境。在你的电脑上开出互相隔离的小环境，每个环境有自己的网络出口、浏览器、时区和语言；Claude Code、Codex、Gemini CLI 等装进去就能用，代码仍然留在你自己的硬盘上。

**[官网与各平台下载](https://easycc.betac.cn/#download)** · [Windows x64 直连下载（0.10.7 预览版）](https://easycc.betac.cn/releases/easycc-windows-x64-0.10.7.zip) · [GitHub 0.10.7 预览版](https://github.com/hon6/easycc/releases/tag/v0.10.7)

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

### Mac 独立项目盘

Mac 内置虚拟机把项目文件夹和用户目录接到两个 VirtioFS 设备。电脑和环境实时读写同一份文件，不复制项目、不格式化磁盘。各环境的项目根目录共用项目设备，每个工作环境只绑定自己的子目录。两盘可以在同一个 Mac 卷上，剩余空间可能相同。这里提供两个文件系统，`lsblk` 不会新增块设备分区。Windows 和 Linux 的实现见[其他平台项目盘](#windows-和-linux-项目盘)。家用桌面新增「项目盘」图标，打开 `/projects`，首次升级会补上，用户删除后不会重复添加。

| Mac 共享清单字段 | VirtioFS 标签 | 虚拟机目录 | 工作环境 |
| --- | --- | --- | --- |
| `projects` | `projects` | `/mnt/easycc-projects/<id>-projects` | `/projects` |
| `home` | `users` | `/mnt/easycc/<id>-home` | `/home/dev` |
| `conf` | `users` | `/mnt/easycc/<id>-conf` | `/etc/cbox` |

[共享清单](manager/cbox_nic.py) 的三个目录字段仍是宿主机绝对路径字符串，`id` 为 16 位小写十六进制字符串。[Mac 虚拟机](vm/host/easycc-vm.swift) 按设备标签动态分配目录。[启动脚本](vm/guest/easycc-vm-init) 在启动 Docker 前核对挂载结果和设备号，失败会关机。[命令行](easycc) 在 Mac 内置虚拟机上用 `--mount` 绑定这三个目录，源目录缺失时启动失败，避免自动创建空目录。原路径 `/mnt/easycc/<id>-projects` 已停用。

升级时先用 `tools/build-vm-image.sh arm64` 和 `tools/build-vm-image.sh amd64` 生成带 `isolated=1 projects=1` 标记的系统镜像，再按架构用 `manager/macos/build-app.sh` 打完整包。旧版热更新无法单独升级这项功能。保存工作后停止旧虚拟机（`easycc vm stop` 会停止其中所有环境），安装新版再启动。系统盘按版本替换，数据盘和原目录保留。

在工作环境内用 `df -T /projects /home/dev` 查看两行来源，用 `stat -c '%d %n' /projects /home/dev` 确认设备号不同。分别从电脑和环境编辑同一个临时文件，核对两端即时可见。切换项目后确认 `readlink -f /workspace` 指向新项目。

### Windows 和 Linux 项目盘

安装版和命令行在启动、重启以及跨根目录切换项目时，由 [easycc](easycc) 调用 [project_drive.py](manager/project_drive.py)。项目和用户目录已在不同设备时直接复用。两端仍读写原文件，无需复制或迁移数据。仅支持本机运行时，单独使用 Docker Compose 不走此流程。

| 同一设备时 | 处理方式 | 依赖和边界 |
| --- | --- | --- |
| Windows 内置 WSL2 | 由管理发行版将盘符重新挂到私有临时目录，启用 DrvFS 的 `metadata`，核对选中子目录的路径和 inode，只把该子目录绑定到 `/projects` | 沿用启动器的 WSL root 权限。支持 `/mnt/<盘符>/<目录>`，例如 `/mnt/d/work/demo`。其他路径或不支持再次挂载的发行版按下表处理 |
| Linux Docker / Podman | 用 [bindfs](https://bindfs.org/docs/bindfs.1.html) 建立项目目录的 FUSE 文件系统视图 | 同盘时需要宿主机提供 `bindfs`、`/dev/fuse`、`fusermount3` 或 `fusermount`，且允许容器运行时访问挂载。普通用户可能受 `/etc/fuse.conf` 的 `user_allow_other` 限制。程序不修改系统权限 |

可在启动进程环境或数据目录下的 `settings.env` 设置 `EASYCC_PROJECT_DRIVE`（字符串，文件内设置优先）。下次启动时生效，Linux 重建镜像保留该项。默认无需设置。

| 值 | 独立挂载无法建立时 |
| --- | --- |
| `auto`（省略或空值） | 在任务日志写明原因，直接挂载原项目根目录。此时两个目录可能仍在同一文件系统上 |
| `required` | 报错停止，不启动同盘环境 |
| `direct` | 跳过独立挂载，直接使用原目录 |

例如在没有文件覆盖配置时执行 `EASYCC_PROJECT_DRIVE=required ./easycc start demo`。其他值报错。原目录缺失、容器启动失败均不自动重试。独立挂载生效时，管理端传入内部开关 `EASYCC_CHECK_PROJECT_DRIVE=1`，[容器入口](image/rootfs/usr/local/sbin/cbox-init) 检查 `/projects` 与 `/home/dev` 的设备号，若相同则停止启动。容器创建后解除管理端的临时挂载，容器保留绑定直至停止。日志会提示清理失败的路径。临时目录不在实例数据内，不参与递归删除。

检查任务日志中的「项目盘」，再用 `df -T /projects /home/dev`、`stat -c '%d %n' /projects /home/dev` 和双端读写检查实际结果。设备号不同不代表存储容量独立。不同视图之间文件监听通知可能有差异。更新时需用 [Windows 打包脚本](tools/build-windows.sh) 或 [Linux 打包脚本](tools/build-linux.sh) 配套发布完整客户端和镜像脚本。新建 WSL 镜像增加 `mount` 包，已有发行版及复用 `WSL_TGZ` 时沿用原有工具。无需改接口或迁移项目文件。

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

**助手执行范围**。除家用桌面外，[启动脚本](image/rootfs/usr/local/sbin/cbox-agentenv) 每次启动将[共用说明](image/rootfs/usr/local/share/easycc/agent-guide.md) 写入 Codex、Gemini、Qwen 和 opencode 的全局说明文件，只替换带标记的段落。Claude Code 的 `/etc/claude-code/CLAUDE.md` 和开场提示明确这台低配 Linux 主机仅用于运行 Claude Code，不在这里搭建开发环境。这是执行指引，不限制安装其他软件。允许读写共享项目和轻量检查，安装依赖、构建、完整测试和启动服务应在用户电脑上执行，SSH 需授权。

[会话提示](image/rootfs/usr/local/bin/easycc-env) 通过 `/etc/claude-code/managed-settings.json` 的 `SessionStart` 调用 `easycc-env --hook session`，提示用途、文件共享、权限、SSH 授权及断网状态，不主动列出实例名、容器类型、宿主机用户名、项目绝对路径和硬件清单。手动运行 `easycc-env` 或 `easycc-env --json` 仍可查详细状态，JSON 字段不变。该调整不改变系统检测结果。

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

## 硬件预设

在「新建环境」或「编辑环境 → 硬件」选择预设。开发、浏览器和家用桌面环境都可使用。新建和旧环境默认保留「自定义」，不会按现有数值自动匹配预设。

| 选项 | 接口值 | CPU 配额 | 内存上限 | 桌面分辨率（像素） |
| --- | --- | --- | --- | --- |
| 入门电脑 | `entry` | 2 核 | 4 GiB | 1366 × 768 |
| 普通电脑 | `standard` | 4 核 | 8 GiB | 1600 × 900 |
| 办公电脑 | `office` | 4 核 | 8 GiB | 1920 × 1080 |
| 自定义 | `custom` | 手选或新建时随机 | 新建默认 4 GiB | 在「浏览器」选择或新建时随机 |

选前三档时，CPU、内存和分辨率由预设决定，自动伸缩跳过这个环境。已运行的环境保持当前配额，重启后应用新配置。切回自定义可编辑各项并恢复跟随全局伸缩开关。更换机器身份保留已保存的固定预设。CPU 配额限制可用算力，应用读到的核心数可能不同。预设不会隐藏容器或虚拟机信息，也不会增加宿主机或底层虚拟机的可用资源。

### 管理接口与存储

- 沿用本机管理器登录权限。`GET /api/system` 返回 `hardwarePresets`，以三档固定预设的接口值为键，每档含 `label`、`cpus`、`memory`、`screen` 四个字符串。`GET /api/envs` 在 `envs[]` 中返回 `hardwarePreset` 和已保存的资源值。
- `POST /api/envs` 和 `POST /api/envs/{name}/edit` 接收可选非空字符串 `hardwarePreset`，例如在原表单中加 `"hardwarePreset":"entry"`。省略时新建用 `custom`，编辑沿用原值。固定预设覆盖同时提交的三项数值。成功返回 `ok=true` 和 `message`，新建另含 `name`。无效值返回 `ok=false`、`field=hardwarePreset` 和错误提示，不写配置。
- [管理服务](manager/cbox_manager.py) 将预设写入实例的 `meta.env` 中的 `HARDWARE_PRESET`，缺省按 `custom` 处理。启动仍读取 `CPUS`（核）、`MEMORY`（如 `4G`）及 `conf/config.env` 的 `SCREEN`（如 `1366x768`）。`POST /api/envs/{name}/clone` 继承预设。[导出与导入](manager/cbox_transfer.py) 通过版本 1 清单的 `settings.hardwarePreset` 保留选项，旧包缺字段时沿用自定义。旧客户端只使用资源值，仍可能自动伸缩。
- [管理界面](manager/web/index.html)、管理服务和导入导出模块一起更新即可。无需数据迁移或重建镜像，命令行参数不变。

## 资源伸缩与休眠

- **自定义硬件按负载伸缩**（Docker、Podman、easyCC 虚拟机）：CPU 持续用满、内存接近上限时自动加配额，最多到设置值的 2 倍，闲下来收回。只调配额，环境里看到的核数不变。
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

## 环境管理器变更记录

2026-12-26 及以前的条目于 2026-12-26 按提交记录补录。日期按北京时间列出，代码入口为 [管理服务](manager/cbox_manager.py) 和 [管理界面](manager/web/index.html)。安装包和补丁覆盖范围另见各版本说明。

### 运行环境、镜像和启动恢复

- **2026-12-28** [0.10.7 预览版](releases/0.10.7/NOTES.md) 已发布四个完整安装包到官网，覆盖下列同日开发记录。升级需停止旧环境和 Mac 旧虚拟机。复用已校验的 0.10.6 Windows WSL 底包及 Linux Python 运行时，Windows 包仍使用原底包的挂载工具。Mac 两架构更新系统镜像。四个安装包按[完整校验清单](releases/0.10.7/SHA256SUMS.txt)验证，GitHub [发布流程](.github/workflows/preview-0.10.7.yml) 由 `release/0.10.7` 触发，从上版安装包和[差量清单](releases/0.10.7/patches.sha256)重建，校验后发布到 `v0.10.7`。
- **2026-12-28** 发版复测通过 133 项。Apple 芯片 Mac 实机离线新建环境，`df` 分别显示 projects、users，设备号 31、30，双向文件读写、2 核及 4 GiB 配额、Claude Code 提示脚本通过。两版 DMG 和本地签名通过。Intel 版经 Rosetta、Linux 包和 Windows 底包分别通过管理模块载入检查。仍待验证 Intel Mac、Windows WSL2、原生 Linux 容器端到端使用和真实 Claude Code 会话。

- **2026-12-28** 将独立项目盘从 Mac 扩展到 [Windows 和 Linux](#windows-和-linux-项目盘)。原先这两端总是直接绑定原目录，同盘时无法区分设备。现在先检查设备号，再按平台尝试独立挂载，兼容回退可关闭。已开发，未发版、未上线。Shell 语法检查与 `python3 -m unittest discover -s tests` 133 项通过，含[项目盘回归](tests/test_project_drive.py)。Linux 用临时 bindfs 单用户挂载实测设备号、双向读写及卸载，另验证默认跨用户权限不足时的回退和强制模式报错。WSL 路径和命令使用模拟测试，待实测 Windows DrvFS、Docker / Podman 容器内挂载生命周期及完整安装包。

- **2026-12-28** Mac 内置虚拟机将原先共用的共享设备拆为用户盘和[项目盘](#mac-独立项目盘)，保留双端原地读写，避免项目盘与用户目录在系统统计中混为一盘。同步调整启动检查、打包版本和[桌面入口](image/rootfs/usr/local/bin/cbox-desktop)。[项目盘测试](tests/test_project_drive.py) 覆盖模拟挂载、旧版本拦截、命令行路径和桌面初始化。
- **2026-12-28** [助手说明](#环境里的-ai-agent) 和 [SSH 技能](image/rootfs/usr/local/share/easycc/skills/easycc-host/SKILL.md) 从主动介绍容器及电脑信息改为说明低配主机的用途和操作边界。[会话测试](tests/test_agent_context.py) 覆盖自动提示和手动 JSON 查询。两项变动均已开发，未发版、未上线。Shell 语法检查和全量 127 项测试通过。Alpine 全新构建超时，改用已有 amd64 和 arm64 系统镜像副本更新启动脚本，两版均通过文件系统和压缩回读校验。本地打包材料已更新到 `dist/vm/<架构>/`，原系统镜像和版本文件备份在 `dist/vm-backup/<架构>/<原哈希>/`，这些构建产物不随 Git 提交。待验证 Mac 编译、实机启动、双向文件读写、设备号及真实 Claude Code 会话。

- **2026-12-28** 为便于单独限制环境资源，在客户端新增[三档硬件预设](#硬件预设)。原先各环境统一跟随全局伸缩开关，现在固定预设独立停用伸缩，克隆、导入导出和更换机器身份保留选择。已开发，未发版、未上线。`python3 -m unittest discover -s tests` 通过 121 项，含[预设回归](tests/test_hardware_presets.py)和模拟负载测试。本机 Firefox 在演示模式下验证了新建、切换、保存与编辑。待在实际 Docker、Podman、Mac 虚拟机和 Windows WSL2 中核验启动配额与桌面分辨率。

- **2026-12-26**（`e729bf4`）修复崩溃后遗留文件导致的运行状态误判。Mac 的 `vm_up()` 同时检查 `docker.sock` 的类型、`vm.pid` 中的进程号和进程是否存在。Windows 启动时等待 Docker 服务可用，检查失败时保留已有镜像，避免把暂时不可用当作需要重新导入。回归入口为 [test_runtime_recovery.py](tests/test_runtime_recovery.py)。
- **2026-12-25**（`dce5692`、`20d4483`、`4bd6ba3`）首次运行增加准备进度和就绪检查。Windows 支持续传及取消排队任务，Mac 在休眠、重启和界面漏掉进度时重新检查并复用已验证镜像。验证入口为 [启动流程](tests/test_runtime_setup.py)、[Mac 镜像](tests/test_mac_image.py) 和 [Windows 镜像](tests/test_windows_image.py)。

### 桌面、浏览器和客户端更新

- **2026-12-25**（`e98eed8`、`bfafc6a`、`091ad45`）修复 Windows 编辑器识别和 WSL 终端启动。环境内的浏览器可以单独打开或切回前台。Mac 虚拟机按所选浏览器准备 Chrome，不再静默替换成 Firefox。参见 [浏览器窗口](tests/test_browser_view.py) 和 [Chrome 准备流程](tests/test_vm_chrome.py)。
- **2026-12-25**（`cd2aefd`、`530325b`）0.10.5 起支持签名热更新和回退。Windows 0.10.5、0.10.6 的管理器无法正常进入时可按[补丁说明](tools/HOTFIX.md)核对离线恢复条件。首次使用步骤见 [0.10.6 说明](releases/0.10.6/NOTES.md)。
- **2026-12-24**（`59b394b`、`4c1c5db`、`ed86b0d`）增加离线桌面与地区设置，按环境隔离桌面会话文件，支持可选的城市级模拟位置。位置结果中 `simulated` 为布尔值，`latitude`、`longitude` 分别为纬度和经度。参见 [位置测试](tests/test_location.py)。

### 网络设置与设备共享

- **2026-12-25**（`f5888f6`、`c48db61`、`8e523b7`）各环境分别管理局域网 TCP 权限，手机共享的生命周期独立于桌面窗口。配置文件为实例目录中的 `lan.json`。布尔值 `inbound`、`outbound` 分别控制两个方向，默认都关闭。`ips` 为去重的私有 IPv4 地址字符串数组，默认空，最多 64 项。开启任一方向前必须有地址。更改策略时会停止旧共享和隧道。见 [局域网测试](tests/test_lan.py) 和 [手机共享测试](tests/test_phone.py)。
- **2026-12-24 至 25**（`7f0465c`、`ed86b0d`、`69c5cf9`、`4a0809c`、`3d2317d`）代理库加入编辑校验和独立节点，更新订阅域名解析与单节点连接诊断。界面中的 `relayId` 标识所选节点，`nodeDoh` 是可选布尔项。连接测试支持取消。回归入口为 [节点配置](tests/test_clash.py) 和 [时延测试](tests/test_relay_latency.py)。

本次补录核对了代码、提交和测试入口，未重新执行各平台运行测试。后续按上述模块更新使用说明，记录实际日期、字段变化、兼容范围、验证结果和交付状态。

## 参与

问题和建议请提 [Issue](https://github.com/hon6/easycc/issues)，也欢迎直接发 Pull Request。

## 许可

[MIT](LICENSE)
