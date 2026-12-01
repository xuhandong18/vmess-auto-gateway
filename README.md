# VMess 订阅自动切换网关

将一个 VMess 入口转发到订阅组中的可用节点，定时检查连接，并在当前节点失效或延迟超过阈值时自动切换。

```text
手机 / VMess 客户端
  → Xray VMess :10086
  → Mihomo SOCKS 127.0.0.1:10809
  → 订阅组中的一个节点
  → 目标网站
```

项目使用三个现成镜像：Xray 负责 VMess 接入，Mihomo 负责订阅与出站，Python 巡检器负责阈值判断。镜像版本固定在 `compose.yaml` 中，无需自行构建。

访问 `10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16` 中的 IPv4 局域网地址时，Xray 从网关所在网络直接连接目标；其他流量默认交给订阅组。因此外部客户端可经同一个 VMess 入口访问网关所在局域网的服务。
`lan-direct` 的 Freedom 出站同时通过 `finalRules` 显式允许这些网段，避免命中 Xray 服务端默认的私网拦截。回环和链路本地地址不在该允许范围内。

## 自动切换规则

- 每 **60 秒**检查当前节点，验证地址默认是 `https://www.gstatic.com/generate_204`，要求返回 HTTP 204。
- 当前节点正常且延迟 **≤ 500 ms** 时继续使用，即使其他节点更快也不切换，以减少出口 IP 变化。
- 当前节点失效或延迟 **> 500 ms** 时，并发检测组内节点，选择可用节点中延迟最低的一个；恰好 500 ms 时不切换。
- 如果所有可用节点都超过 500 ms，仍选择其中最快的一个；全部失效时选择 `REJECT` 暂停转发，下一轮重试。
- 巡检启动或重启时，优先保留当前健康节点；尚未选中节点时才全组检测。
- 单节点检测超时 **5 秒**，最多 **8 个并发**；订阅每 **3600 秒**更新。
- 延迟采用建立连接后再次请求网站的 RTT，不包含手机客户端到网关的耗时，也不代表带宽。
- 切换影响新连接，已经建立的连接不会自动迁移。不同订阅节点可能具有不同的出口 IP。

## 环境要求

- Docker Engine / Docker Desktop，支持 Docker Compose 与 Linux 容器。
- 主机安装 Python **3.12 或以上**，初始化及测试仅使用标准库。
- 一个 Mihomo 支持的订阅：Clash YAML、URI 列表或通用 Base64 订阅，实际可用协议以核心解析结果为准。
- 如果需要从公网连接，路由器应具备可入站公网地址，并将入口 TCP 端口转发到 Docker 主机。

## 初始化和启动

在项目目录运行，将示例中的地址替换成手机客户端实际连接的域名或 IP：

```powershell
python -B setup.py init --server home.example.com --port 10086
```

根据提示隐藏输入订阅链接。脚本生成随机 UUID 和控制密钥，保存到本机 `data/`，并生成 `.env`。已有配置时初始化会拒绝覆盖。

如果订阅链接需要经过主机上的 HTTP 代理下载，可以指定独立的下载入口：

```powershell
python -B setup.py init --server home.example.com --port 10086 --subscription-proxy http://host.docker.internal:10808
```

该代理只用于下载订阅。定时更新需要它可用；客户端流量仍由订阅组转发。`host.docker.internal` 适用于 Docker Desktop，其他环境请填写容器可达的代理地址。

可选参数 `--filter '香港|日本'` 按节点名称筛选组内成员。项目不导入订阅文件中的自定义路由和策略组。

```powershell
docker compose pull
docker compose run --rm --no-deps mihomo -t -d /var/lib/mihomo -f /config/config.json
docker compose up -d
docker compose logs --tail 30 watcher
```

独立检查 Xray 配置时，可使用下文的临时容器命令，不必启动代理服务。

## 手机和端口转发

将 `data/phone-vmess.txt` 中的完整 `vmess://` 链接导入客户端。手动填写时使用 VMess、TCP、alterId 0、加密 auto、TLS 关闭，UUID 读取 `data/xray.json`。

公网转发示例：

| 项目 | 示例 |
| --- | --- |
| 协议 | TCP |
| 公网端口 | 10086 |
| 内网地址 | Docker 主机的固定局域网 IP |
| 内网端口 | 10086 |

如果公网端口不同，可以单独重新导出链接，保留原 UUID：

```powershell
python -B setup.py link --server home.example.com --external-port 23456
```

Docker 主机端口在 `.env` 的 `VMESS_PORT` 中设置。修改后执行 `docker compose up -d`，并同步路由器、防火墙和手机链接。首次验收公网连接时可使用手机蜂窝网络，避免受路由器 NAT 回环能力影响。

从外部访问家中局域网时，客户端须把目标家庭网段发送到这个 VMess 节点；若客户端启用了“绕过局域网”，应为家庭网段增加更优先的代理规则。日志中的 `socks -> proxy` 表示请求被发往家中入口，局域网直连分流发生在网关端。回环地址不包含在上述局域网直连规则中。

Windows 防火墙脚本要求显式填写本机地址和网卡名称，以管理员身份运行：

```powershell
.\enable-firewall.ps1 -LocalAddress 192.168.1.100 -InterfaceAlias '以太网' -Port 10086 -WhatIf
.\enable-firewall.ps1 -LocalAddress 192.168.1.100 -InterfaceAlias '以太网' -Port 10086
```

脚本核对实际网卡和网络配置文件，仅放行指定网卡、地址及 TCP 端口，结果保存到本机 `data/firewall-result.json`。示例地址必须替换成自己的地址。

## 配置文件

初始化后以下文件只保存在本机，已被 `.gitignore` 排除：

| 文件 | 用途 |
| --- | --- |
| `data/config.json` | Mihomo 订阅与出站配置，含私密订阅链接 |
| `data/xray.json` | VMess 接入配置，含客户端 UUID |
| `data/settings.json` | 控制密钥、切换阈值、巡检频率及验证网址 |
| `data/phone-vmess.txt` | 客户端导入链接 |
| `.env` | Docker 主机映射端口 |

修改阈值等巡检设置后执行 `docker compose restart watcher`；修改 VMess 接入后执行 `docker compose restart vmess`；修改 Mihomo 配置后执行 `docker compose restart mihomo vmess watcher`。

## 日常管理

```powershell
docker compose ps
docker compose logs --tail 50 watcher
docker compose exec -T watcher python -B /app/gateway.py --status
docker compose stop
docker compose up -d
```

三个服务均设置 `restart: always`。Windows 上还应在 Docker Desktop 设置中开启登录后自动启动；容器恢复依赖 Docker Engine 已运行。

三个容器共享网络命名空间。Compose 将主机入口映射列在 Mihomo 服务下，实际监听 VMess 10086 的进程是 Xray。内部 SOCKS `127.0.0.1:10809` 和认证控制接口 `127.0.0.1:9090` 都没有映射到宿主机。

## 验证和故障排查

```powershell
python -B -m unittest -v test_gateway
docker compose config --quiet
python -B smoke_test.py
```

单元及本机 HTTP 测试不需要真实订阅。`smoke_test.py` 需要已初始化并启动的网关和可用节点，会验证完整代理链路及错误 UUID 拒绝行为，并清理临时客户端容器。

额外验证网关所在局域网的服务，可使用自己的局域网地址：

```powershell
python -B smoke_test.py --lan-url http://192.168.1.100:8787/
```

此测试明确通过临时代理发送请求，不受 `NO_PROXY` 或主机局域网绕过设置影响，避免把直连成功误判成 VMess 转发成功。

Windows PowerShell 下可单独检查 Xray 配置：

```powershell
docker run --rm --mount "type=bind,source=$((Resolve-Path .\data).Path),target=/config,readonly" ghcr.io/xtls/xray-core:26.6.1 run -test -c /config/xray.json
```

Docker Desktop 配置了 HTTP/HTTPS 代理时，如果 Reality 节点认证失败，应检查 Desktop 代理是否按 TLS SNI 接管了节点连接，并按实际订阅填写节点域名、地址和握手域名的排除项。项目不会替用户修改 Desktop 全局代理。

Xray 入站开启 HTTP/TLS 域名识别，用于处理浏览器传入的目标 IP，以及部分节点对 IPv6 目标连接的兼容问题。设计与历史测量说明见 [PERFORMANCE.md](PERFORMANCE.md)。

## 上游项目

- [Mihomo](https://github.com/MetaCubeX/mihomo)
- [Xray-core](https://github.com/XTLS/Xray-core)
- [Mihomo 代理集合格式](https://wiki.metacubex.one/config/proxy-providers/content/)
- [Mihomo API](https://wiki.metacubex.one/api/)
- [统一延迟说明](https://wiki.metacubex.one/config/general/#统一延迟)
