## easyCC 0.10.7 预览版

**请下载完整安装包升级**。本版更新了虚拟机、命令行和环境启动脚本，客户端热更新无法覆盖这些改动。升级前请保存工作，停止运行中的环境并退出客户端。Mac 用户还需停止旧版内置虚拟机，使用命令行时可运行 `easycc vm stop`。无需迁移项目文件。

### 主要变化

- 新建或编辑环境时，在「硬件」中选择入门、普通或办公电脑。三档固定 CPU、内存和分辨率，跳过自动扩容。旧环境沿用自定义配置。重启后应用。
- 项目盘直接读写原目录。Mac 使用独立的 VirtioFS 设备。Windows WSL2 和 Linux 先检查设备号，同盘时分别尝试 DrvFS 和 bindfs。无法独立挂载时默认记录原因并直接使用原目录。需要强制独立时可在数据目录的 `settings.env` 设置 `EASYCC_PROJECT_DRIVE=required`。不会对电脑硬盘分区。
- Claude Code 的会话提示精简为低配主机用途、项目共享和操作权限。完整信息仍可通过 `easycc-env` 查询。
- 支持按环境设置局域网访问白名单和方向，增加手机共享、代理中转检测和独立浏览器窗口。修复 Mac 虚拟机状态误判、Windows 启动时 Docker 尚未就绪及编辑器连接问题。

### 验证范围

133 项自动化测试通过。Apple 芯片 Mac 已验证两个挂载设备、双向文件读写、资源配额和会话提示脚本。两版 DMG 已校验并验证本地签名，未经 Apple 公证。Intel 版在 Rosetta 下检查管理程序。Windows x64 包复用 0.10.6 的 WSL 系统底包，已检查 ZIP 完整性和底包中管理模块的载入。Linux x86_64 已检查安装包和管理模块，单用户 bindfs 已验证双向读写。Intel Mac、Windows WSL2 和原生 Linux 容器尚未完成端到端真机验证。

[官网与各平台下载](https://easycc.betac.cn/#download) · [安装包 SHA-256](https://easycc.betac.cn/releases/SHA256SUMS-0.10.7.txt)
