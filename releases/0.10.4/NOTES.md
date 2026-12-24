## easyCC 0.10.4 预览版

### 模拟 GPS

在「编辑环境 → 网络」打开「模拟 GPS · 跟随出口城市」。开关按环境保存，默认关闭，修改会重启环境。先保存工作再切换。

- 支持 GPSD JSON 的应用可以连接环境内的 `127.0.0.1:2947`。服务只在本地监听，端口不自动转发。
- 有应用查询时，服务通过当前网卡向 IPinfo 查询出口城市。持续订阅时约每 30 秒刷新一次。暂停、联网检查关闭或验证失败时，返回无定位状态。链路中断到检测出故障可能有延迟。
- 坐标为城市级估计，明确标注为模拟数据。未提供硬件 GPS、NMEA 或 GeoClue 接口。浏览器定位权限保持原样。Claude Code 可按 README 安装可选的 `/easycc-location` 技能，服务端仍独立判断地区。

### 独立中转

在装有 Clash Verge Rev 和 Mihomo 的 Mac 上，可以在代理库编辑落地代理，选择本地配置里的独立节点作为上游。各环境分别在宿主机运行中转，不切换电脑上的 Clash 线路。节点发生变化后需重新选择并测试。

### 安装与验证

提供 Apple 芯片和 Intel 两个 Mac 安装包、Windows x64 压缩包及 Linux x86_64 安装包。Mac 使用本地签名，未经 Apple 公证。Windows 需要 WSL2，Linux 需要 Docker 或 Podman 以及 /dev/net/tun。升级前请备份环境并保存工作。

本版通过 22 项自动化测试。已在 Apple 芯片 Mac 安装并用 gpspipe 读取模拟坐标，另用隔离环境验证离线状态。已检查 Intel 版签名及 Rosetta 下的管理模块、Windows 包的 WSL 用户空间和 Linux 安装与管理接口。未在 Intel Mac 实机或 Windows 桌面完成端到端测试。

[官网与下载](https://easycc.betac.cn/#download)
