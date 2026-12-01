"""临时 VMess 客户端经宿主机公开端口验证完整链路，退出时移除测试容器。"""
import json
import subprocess
import time
import urllib.request
import uuid
from pathlib import Path
from setup import configured_uuid

ROOT = Path(__file__).resolve().parent


def docker(*args):
    result = subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8")
    if result.returncode:
        raise RuntimeError("Docker 操作失败：" + args[0])
    return result.stdout.strip()


def main():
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
            proxy = "http://127.0.0.1:" + port
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({"https": proxy}))
            status = None
            for attempt in range(3 if valid else 1):
                try:
                    request = urllib.request.Request(settings["test_url"], method="HEAD")
                    with opener.open(request, timeout=12) as response:
                        status = response.status
                    break
                except Exception:
                    if valid and attempt < 2:
                        time.sleep(1)
            if valid and status != settings["expected_status"]:
                raise RuntimeError("完整 VMess 转发链路验证失败")
            if not valid and status is not None:
                raise RuntimeError("错误 UUID 未被拒绝")
            print("完整 VMess 链路 HTTP " + str(status) if valid else "错误 UUID：已拒绝", flush=True)
        finally:
            docker("rm", "-f", container_id)


if __name__ == "__main__":
    main()
