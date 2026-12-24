## easyCC 0.10.1 预览版

- 修复 Mac 重启后文件管理器可能无法启动的问题，桌面会话文件保存在环境的临时目录。
- 新建环境可选「家用桌面」，默认离线。点击项目目录下的显示器图标打开桌面。Mac 支持 ⌘C / ⌘V 双向文本剪贴板，另可在更多菜单打开「Mac 屏幕共享」。
- 工作环境不再运行 Clash / mihomo。虚拟网卡只通过工作环境外的专用网关连接所选节点。任一跳不可用时没有直连备用出口。离线模式不启动外网网关。
- 代理库支持编辑、批量检测、1 MiB HTTPS 下载测速、两跳中转，以及本机 Clash、配置文件和 HTTPS 订阅导入。原生导入支持普通 SOCKS5 和 HTTP CONNECT，其他协议可交给本机 Clash。请确认外部代理本身的分流策略。
- 系统语言和时区按出口地区设置，部分应用可能缺少对应的语言包。网络时延、出口 IP 和协议差异仍可能被识别。
- 工作环境使用的 DNS 需要代理可访问 1.1.1.1 的 HTTPS DNS 服务。单跳 SOCKS5 可选 UDP 转发，需要支持同地址中继。HTTP 和链式连接仅支持 TCP。

## 安装说明

Mac 包使用本地签名，未通过 Apple 公证，系统可能阻止打开。Apple 芯片需要 macOS 13 或更高版本和 Rosetta，Intel 需要 macOS 12 或更高版本。Windows 需要 WSL2，Linux 需要 Docker 或 Podman 和 /dev/net/tun。Mac 和 Windows 首次下载约 803 MiB 的 amd64 环境底包，客户端会验证 SHA-256。

本次测试覆盖 Apple 芯片 Mac、Intel 版在 Rosetta 下的启动、Linux 安装与管理服务和 WSL 用户空间。未在 Intel 实机和 Windows 桌面上完成端到端验证。升级前请保存工作、停止旧容器并备份环境。旧版 Apple container 不再用于运行工作环境。

[官网与安装说明](https://easycc.betac.cn/#download)
