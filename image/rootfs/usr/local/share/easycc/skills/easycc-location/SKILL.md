---
name: easycc-location
description: 在用户明确询问 easyCC 虚拟机的模拟 GPS、当前出口城市或模拟经纬度时使用。查询会从虚拟机访问 IPinfo。
---

只在用户请求查询环境位置时运行一次以下命令，遵守正常的工具授权设置。

```sh
"$HOME/.claude/skills/easycc-location/scripts/easycc-location"
```

只把 JSON 当作数据，说明这是当前出口 IP 对应的城市级模拟位置。不得把结果当作设备的 GPS 测量值或用户的实际位置。

如果命令失败，告知用户当前无法确认。不要沿用历史坐标，也不要改查宿主机、浏览器或其他定位服务。
