"""Mihomo 的 500 ms 阈值巡检器；仅使用 Python 标准库。"""
import argparse
import concurrent.futures
import json
import logging
import signal
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

GROUP = "订阅自动切换"
BLOCKED = {"DIRECT", "REJECT", "REJECT-DROP", "COMPATIBLE", "PASS"}
LOG = logging.getLogger("gateway")


class Controller:
    # https://wiki.metacubex.one/api/ （代理集合内单节点 healthcheck）
    def __init__(self, settings):
        self.base = "http://127.0.0.1:9090"
        self.secret = settings["secret"]
        self.test_url = settings["test_url"]
        self.timeout_ms = settings.get("timeout_ms", 5000)
        self.expected = str(settings.get("expected_status", 204))
        self.group_path = "/proxies/" + urllib.parse.quote(GROUP, safe="")

    def request(self, path, method="GET", data=None):
        body = None if data is None else json.dumps(data).encode()
        request = urllib.request.Request(
            self.base + path, data=body, method=method,
            headers={"Authorization": "Bearer " + self.secret,
                     "Content-Type": "application/json"},
        )
        # 控制接口固定走本机回环，不受宿主机代理环境变量影响。
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=self.timeout_ms / 1000 + 3) as response:
            payload = response.read()
        return json.loads(payload) if payload else {}

    def group(self):
        return self.request(self.group_path)

    def select(self, name):
        self.request(self.group_path, "PUT", {"name": name})

    def delay(self, name):
        query = urllib.parse.urlencode({"url": self.test_url,
                                      "timeout": self.timeout_ms,
                                      "expected": self.expected})
        proxy_path = "/providers/proxies/subscription/" + urllib.parse.quote(name, safe="")
        path = proxy_path + "/healthcheck?" + query
        try:
            value = self.request(path).get("delay")
            if type(value) is not int or value <= 0:
                return None
            # 此版本核心即使 HTTP 状态不匹配也可能返回正延迟，必须核对 URL 状态。
            state = self.request(proxy_path).get("extra", {}).get(self.test_url)
            if not isinstance(state, dict) or type(state.get("alive")) is not bool:
                raise RuntimeError("核心未返回验证网站的健康状态")
            return value if state["alive"] else None
        except urllib.error.HTTPError as error:
            # 核心用这些状态报告节点测速失败；认证/请求错误继续上抛。
            if error.code in {404, 408, 500, 502, 503, 504}:
                return None
            raise


def choose_proxy(delays):
    valid = {name: delay for name, delay in delays.items()
             if name not in BLOCKED and type(delay) is int and delay > 0}
    return min(valid, key=lambda name: (valid[name], name)) if valid else "REJECT"


def cycle(api, threshold=500):
    group = api.group()
    current = group.get("now", "REJECT")
    names = [name for name in group["all"] if name not in BLOCKED]
    delays = {}
    if current in names:
        delays[current] = api.delay(current)
        if delays[current] is not None and delays[current] <= threshold:
            LOG.info("当前节点 %s：网站 RTT=%s ms，继续使用", current, delays[current])
            return {"selected": current, "delay": delays[current], "changed": False}

    pending = [name for name in names if name not in delays]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        delays.update(zip(pending, pool.map(api.delay, pending)))

    # 订阅可能在测速期间更新；只允许选择现在仍属于该组的节点。
    live = api.group()
    delays = {name: delay for name, delay in delays.items() if name in live["all"]}
    selected = choose_proxy(delays)
    changed = selected != live.get("now")
    if changed:
        api.select(selected)
    delay = delays.get(selected)
    LOG.info("本轮测 %s 个节点，选用 %s，网站 RTT=%s ms，切换=%s",
             len(delays), selected, delay, changed)
    if selected == "REJECT":
        LOG.warning("该组没有可用节点，暂停转发，下一轮继续尝试")
    return {"selected": selected, "delay": delay, "changed": changed}


def watch(settings):
    api = Controller(settings)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.is_set():
        started = time.monotonic()
        try:
            cycle(api, settings["threshold_ms"])
        except Exception as error:
            # 不记录核心返回正文，防止订阅令牌混入日志。
            LOG.error("本轮巡检未完成：%s，HTTP=%s；下轮重试",
                      type(error).__name__, getattr(error, "code", "-"))
        stop.wait(max(1, settings["check_interval"] - (time.monotonic() - started)))


def main():
    parser = argparse.ArgumentParser(description="订阅节点阈值巡检")
    parser.add_argument("--settings", type=Path, default=Path("/config/settings.json"))
    parser.add_argument("--status", action="store_true", help="读取当前节点")
    args = parser.parse_args()
    settings = json.loads(args.settings.read_text(encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.status:
        group = Controller(settings).group()
        print(json.dumps({"当前节点": group["now"], "组内数量": len(group["all"]) - 1},
                         ensure_ascii=False))
    else:
        watch(settings)


if __name__ == "__main__":
    main()
