"""本机初始化与手机链接导出，不向第三方订阅转换站发送凭据。"""
import argparse
import base64
import getpass
import json
import os
import secrets
import urllib.parse
import uuid
from pathlib import Path

from gateway import GROUP

ROOT = Path(__file__).resolve().parent
LAN_IPV4_CIDRS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")


def make_config(subscription, secret, node_filter, subscription_proxy=None):
    provider = {
        "type": "http", "url": subscription,
        "proxy": "DIRECT",
        "path": "./providers/subscription.yaml", "interval": 3600,
        "header": {"User-Agent": ["v2rayN"]},
        "health-check": {"enable": False},
    }
    if node_filter:
        provider["filter"] = node_filter
    config = {
        "mode": "rule", "log-level": "warning", "ipv6": False,
        # https://wiki.metacubex.one/config/general/#统一延迟
        "unified-delay": True,
        "allow-lan": True, "external-controller": "127.0.0.1:9090", "secret": secret,
        "profile": {"store-selected": True},
        "listeners": [{"name": "internal-socks", "type": "socks", "listen": "127.0.0.1",
                       "port": 10809, "udp": True, "proxy": GROUP}],
        "proxy-providers": {"subscription": provider},
        "proxy-groups": [{"name": GROUP, "type": "select", "proxies": ["REJECT"],
                          "use": ["subscription"]}],
        "rules": ["MATCH," + GROUP],
    }
    if subscription_proxy:
        address = urllib.parse.urlsplit(subscription_proxy)
        if address.scheme != "http" or not address.hostname or not address.port:
            raise ValueError("订阅下载代理应为 http://主机:端口")
        proxy = {"name": "订阅下载入口", "type": "http", "server": address.hostname,
                 "port": address.port}
        if address.username:
            proxy["username"] = urllib.parse.unquote(address.username)
            proxy["password"] = urllib.parse.unquote(address.password or "")
        config["proxies"] = [proxy]
        provider["proxy"] = proxy["name"]
    return config


def make_xray_config(user_id):
    return {
        "log": {"loglevel": "warning"},
        "inbounds": [{"tag": "phone-vmess", "listen": "0.0.0.0", "port": 10086,
                      "protocol": "vmess", "settings": {"clients": [{"id": user_id, "alterId": 0}]},
                      "streamSettings": {"network": "tcp", "security": "none"},
                      "sniffing": {"enabled": True, "destOverride": ["http", "tls"]}}],
        "outbounds": [{"tag": "subscription-group", "protocol": "socks",
                       "settings": {"servers": [{"address": "127.0.0.1", "port": 10809}]}},
                      {"tag": "lan-direct", "protocol": "freedom", "settings": {
                          "finalRules": [{"action": "allow", "network": "tcp,udp",
                                          "ip": list(LAN_IPV4_CIDRS)}]}}],
        # 私有局域网目标从网关直接连接；未匹配的公网流量仍默认走第一个出站。
        "routing": {"domainStrategy": "AsIs", "rules": [
            {"type": "field", "inboundTag": ["phone-vmess"],
             "ip": list(LAN_IPV4_CIDRS),
             "outboundTag": "lan-direct"},
        ]},
    }


def configured_uuid(data):
    xray = data / "xray.json"
    if xray.exists():
        config = json.loads(xray.read_text(encoding="utf-8"))
        return config["inbounds"][0]["settings"]["clients"][0]["id"]
    # 支持从原先由 Mihomo 直接提供 VMess 的本机配置导出链接。
    config = json.loads((data / "config.json").read_text(encoding="utf-8"))
    return config["listeners"][0]["users"][0]["uuid"]


def vmess_link(server, port, user_id):
    value = {"v": "2", "ps": "家中自动切换代理", "add": server, "port": str(port),
             "id": user_id, "aid": "0", "scy": "auto", "net": "tcp",
             "type": "none", "host": "", "path": "", "tls": ""}
    return "vmess://" + base64.b64encode(json.dumps(value, ensure_ascii=False).encode()).decode()


def save_private(path, value):
    path.write_text(value, encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)


def main():
    parser = argparse.ArgumentParser(description="生成 Docker 代理配置和手机 VMess 链接")
    parser.add_argument("action", choices=["init", "link"])
    parser.add_argument("--server", required=True, help="手机连接的 IP 或域名，不含协议及端口")
    parser.add_argument("--port", type=int, default=10086, help="Docker 主机端口")
    parser.add_argument("--external-port", type=int, help="路由器公网端口，默认等于主机端口")
    parser.add_argument("--subscription", help="可省略，随后隐藏输入，避免记录到命令历史")
    parser.add_argument("--filter", default="", help="仅保留名称匹配正则表达式的节点")
    parser.add_argument("--subscription-proxy", help="仅用于订阅下载的 HTTP 代理，例如 http://host.docker.internal:10808")
    args = parser.parse_args()
    if not args.server.strip() or any(char in args.server for char in "/\\?#@ \r\n"):
        parser.error("server 只能填写 IP 或域名")
    if not 1 <= args.port <= 65535 or (args.external_port is not None and
                                      not 1 <= args.external_port <= 65535):
        parser.error("端口必须介于 1 和 65535")
    data = ROOT / "data"
    if args.action == "init":
        if (data / "config.json").exists():
            parser.error("已有配置，初始化不会覆盖；修改链接请使用 link")
        subscription = args.subscription or getpass.getpass("请输入订阅链接（隐藏输入）：")
        url = urllib.parse.urlsplit(subscription.strip())
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            parser.error("订阅需要使用有效的 HTTPS 链接")
        data.mkdir(mode=0o700, exist_ok=True)
        user_id = str(uuid.uuid4())
        secret = secrets.token_urlsafe(32)
        config = make_config(subscription.strip(), secret, args.filter, args.subscription_proxy)
        settings = {"secret": secret, "threshold_ms": 500, "check_interval": 60,
                    "timeout_ms": 5000, "expected_status": 204,
                    "test_url": "https://www.gstatic.com/generate_204"}
        save_private(data / "config.json", json.dumps(config, ensure_ascii=False, indent=2))
        save_private(data / "xray.json", json.dumps(make_xray_config(user_id), ensure_ascii=False, indent=2))
        save_private(data / "settings.json", json.dumps(settings, ensure_ascii=False, indent=2))
        save_private(ROOT / ".env", "VMESS_PORT=" + str(args.port) + "\n")
    else:
        user_id = configured_uuid(data)
    link = vmess_link(args.server, args.external_port or args.port, user_id)
    save_private(data / "phone-vmess.txt", link + "\n")
    print("已生成 data/phone-vmess.txt，可在手机中导入；配置与密钥保存在 data/。")


if __name__ == "__main__":
    main()
