"""临时 VMess 客户端经宿主机公开端口验证完整链路，退出时移除测试容器。"""
import argparse
import http.client
import json
import subprocess
import time
import urllib.parse
import uuid
from pathlib import Path
from setup import configured_uuid

ROOT = Path(__file__).resolve().parent


def docker(*args):
    result = subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8")
    if result.returncode:
        raise RuntimeError("Docker 操作失败：" + args[0])
    return result.stdout.strip()


def probe_through_proxy(url, proxy_port, method="HEAD"):
    target = urllib.parse.urlsplit(url)
    # 明确连接临时代理，避免 NO_PROXY 或系统的局域网绕过设置导致测试假通过。
    if target.scheme == "https":
        connection = http.client.HTTPSConnection("127.0.0.1", int(proxy_port), timeout=12)
        connection.set_tunnel(target.hostname, target.port or 443)
        path = urllib.parse.urlunsplit(("", "", target.path or "/", target.query, ""))
    else:
        connection = http.client.HTTPConnection("127.0.0.1", int(proxy_port), timeout=12)
        path = url
    try:
        connection.request(method, path, headers={"Host": target.netloc})
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description="验证 VMess 外网转发与可选的局域网访问")
    parser.add_argument("--lan-url", help="额外验证网关侧局域网 HTTP/HTTPS 地址")
    args = parser.parse_args()
    if args.lan_url:
        target = urllib.parse.urlsplit(args.lan_url)
        if target.scheme not in {"http", "https"} or not target.hostname or target.username or target.password:
            parser.error("lan-url 需要有效且不含凭据的 HTTP/HTTPS 地址")
    user_id = configured_uuid(ROOT / "data")
    host_port = int((ROOT / ".env").read_text().strip().split("=", 1)[1])
    work = ROOT / ".tmp"
    work.mkdir(exist_ok=True)
    settings = json.loads((ROOT / "data/settings.json").read_text(encoding="utf-8"))
    for valid in (True, False):
        client = {
            "mixed-port": 1080, "allow-lan": True, "log-level": "error",
            "proxies": [{"name": "home", "type": "vmess", "server": "host.docker.internal",
                         "port": host_port, "uuid": user_id if valid else str(uuid.uuid4()),
                         "alterId": 0, "cipher": "auto", "tls": False}],
            "rules": ["MATCH,home"],
        }
        path = work / "smoke-client.private.json"
        path.write_text(json.dumps(client), encoding="utf-8")
        name = "vmess-gateway-smoke-" + uuid.uuid4().hex[:10]
        container_id = docker("run", "-d", "--rm", "--name", name,
                              "-p", "127.0.0.1::1080",
                              "--mount", "type=bind,source=" + str(path) + ",target=/config.json,readonly",
                              "metacubex/mihomo:v1.19.33", "-f", "/config.json")
        try:
            binding = json.loads(docker("inspect", "--format", '{{json .NetworkSettings.Ports}}', container_id))
            port = binding["1080/tcp"][0]["HostPort"]
            status = None
            for attempt in range(3 if valid else 1):
                try:
                    status = probe_through_proxy(settings["test_url"], port)
                    break
                except Exception:
                    if valid and attempt < 2:
                        time.sleep(1)
            if valid and status != settings["expected_status"]:
                raise RuntimeError("完整 VMess 转发链路验证失败")
            if not valid and status is not None:
                raise RuntimeError("错误 UUID 未被拒绝")
            print("完整 VMess 链路 HTTP " + str(status) if valid else "错误 UUID：已拒绝", flush=True)
            if valid and args.lan_url:
                lan_status = probe_through_proxy(args.lan_url, port, method="GET")
                if not 200 <= lan_status < 300:
                    raise RuntimeError("VMess 局域网访问验证失败，HTTP " + str(lan_status))
                print("VMess 局域网目标 HTTP " + str(lan_status), flush=True)
        finally:
            docker("rm", "-f", container_id)


if __name__ == "__main__":
    main()
