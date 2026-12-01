# 测速含义与接入兼容性

当前默认阈值为 500 ms。每 60 秒检查当前节点，正常且不超过阈值时保留；失效或超过阈值才重新选优。巡检启动或重启也优先保留健康当前节点。

## 首次请求和网站 RTT

一次新的 HTTPS 请求可能包含入口连接、出口 TCP、Reality、目标站 TLS 握手及 HTTP 响应。项目使用 `unified-delay: true` 测量连接建立后的再次请求，以网站 RTT 判断是否达到切换条件，并验证 HTTP 204 及对应 URL 的健康状态。

2026-10-27 的三轮历史对照如下，节点名称已匿名：

| 节点 | 首次完整 HTTPS 耗时中位数 | 同一连接后续请求中位数 | 核心统一延迟中位数 |
| --- | ---: | ---: | ---: |
| A | 668 ms | 160.5 ms | 159 ms |
| B | 670 ms | 155 ms | 160 ms |
| C | 664 ms | 94 ms | 99 ms |
| D | 1048 ms | 190.5 ms | 188 ms |
| E | 698 ms | 160.5 ms | 161 ms |

这些测量不包含手机客户端到网关的网络耗时。不能把首次请求与复用请求的差值全部描述为转发提速；首次握手仍然需要时间，实际值依节点和网络变化。

## 为什么采用原生 Xray VMess 入口

在固定版本组合的历史测试中，Xray 客户端不开 Mux 时，原 Mihomo VMess 接入可以完成第一次 GET，第二次请求则被关闭。采用同一已选出口、只更换接入实现的隔离对照：

| 轮次 | Mihomo VMess 第二次请求 | Xray VMess → Mihomo SOCKS 第二次请求 |
| --- | --- | ---: |
| 1 | 连接关闭 | 163 ms |
| 2 | 连接关闭 | 169 ms |
| 3 | 连接关闭 | 174 ms |

项目因此使用原生 Xray 接入 VMess，再经内部 SOCKS 转交 Mihomo 管理的订阅组。上述数据针对当时的版本和环境，不表示上游其他版本必然存在相同行为。

## 浏览器目标地址

测试还复现了以 IPv6 地址连接网站时的 TLS EOF：域名和 IPv4 路径正常，原始 IPv6 目标路径失败。开启 HTTP/TLS 域名识别后，同一个目标请求能够完整读取 HTTP 200 首页。

最终域名识别由 Xray 入站负责，Mihomo 处理内部 SOCKS 出站。浏览器连接网关时使用 IPv4，并不代表它访问的目标网站也使用 IPv4。健康检查网址可通，也不能代替实际浏览器访问验证。

## 验证范围

仓库测试覆盖 400 ms 保留、恰好 500 ms 保留、501 ms 触发选优、节点失效与恢复、全部失效暂停、组成员变化、控制接口错误、VMess 参数与 UUID 导出等情况。

历史真实环境还验证过完整 VMess 链路、错误 UUID 拒绝、UDP DNS A/AAAA 查询，以及网站域名、IPv4、IPv6 目标请求。真实订阅、UUID、节点地址、原始日志和本机报告不包含在仓库中。

## 上游依据

- [Mihomo 统一延迟](https://wiki.metacubex.one/config/general/#统一延迟)
- [固定版本 URLTest 实现](https://github.com/MetaCubeX/mihomo/blob/v1.19.33/adapter/adapter.go)
- [v2rayNG 底层测量实现](https://github.com/2dust/AndroidLibXrayLite/blob/main/libv2ray_utils.go)
- [Xray 入站配置](https://xtls.github.io/config/inbounds/vmess.html)
