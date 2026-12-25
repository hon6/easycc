## easyCC 0.10.6 预览版

首次使用时，easyCC 会检查运行时、引导安装或启动服务，并验证连接。界面显示当前步骤、耗时和详细日志。可以转到后台，在环境管理页查看进度，遇到问题可重试。完成后可以直接新建第一个环境。已有环境的用户可以从「设置 → 容器运行时 → 运行时引导」进入。

已有 0.10.5 的用户也可以在「设置 → 客户端热更新」安装第 1 号补丁，获取管理界面内的运行时引导。补丁不含 Windows 原生启动器。

### 安装与升级

请先保存工作并备份重要数据。**Windows 用户请下载完整 ZIP**，解压后双击「安装 easyCC.cmd」。WSL 导入进度需要新版启动器。

- Windows x64 支持 Windows 10 和 11。启动器显示 WSL 2 检查、首次导入、启动服务和打开管理界面的进度。缺少 WSL 2 时可能需要管理员授权和重启。内置 Docker 未连接时可以尝试启动服务。
- macOS 支持 Apple 芯片和 Intel。引导可以启动内置虚拟机。预览版使用本地签名，未经 Apple 公证。
- Linux x86_64 需要 Docker 或 Podman 和 /dev/net/tun。支持图形授权时可按提示安装 Podman，其他情况可复制对应系统的命令，在终端安装后自动检测。

### 验证范围

35 项自动化测试通过。已检查两个 Mac 磁盘镜像和签名、首次启动检测、Linux 安装包内的引导界面、Windows 安装包完整性、PowerShell 语法和模拟 WSL 首次导入及再次启动。Intel 版通过 Rosetta 验证，未在 Intel Mac 或 Windows 真机上完成端到端验证。

[官网与各平台下载](https://easycc.betac.cn/#download) · [Windows x64 直连下载](https://easycc.betac.cn/releases/easycc-windows-x64-0.10.6.zip)
