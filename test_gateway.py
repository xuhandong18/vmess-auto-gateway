import json
import unittest
from unittest.mock import patch

from gateway import Controller, choose_proxy, cycle
from setup import configured_uuid, make_config, make_xray_config, vmess_link


class FakeController:
    def __init__(self, current="A", delays=None):
        self.current = current
        self.delays = delays or {"A": 180, "B": 80}
        self.calls = []
        self.selected = []
        self.members = ["REJECT", *self.delays]

    def group(self):
        return {"now": self.current, "all": self.members}

    def delay(self, name):
        self.calls.append(name)
        return self.delays[name]

    def select(self, name):
        self.selected.append(name)
        self.current = name


class SwitchingTests(unittest.TestCase):
    def test_default_threshold_keeps_400ms_node_to_preserve_exit_ip(self):
        api = FakeController(delays={"A": 400, "B": 80})
        result = cycle(api)
        self.assertEqual(result["selected"], "A")
        self.assertEqual(api.calls, ["A"])
        self.assertEqual(api.selected, [])

    def test_healthy_current_is_kept_without_testing_whole_group(self):
        api = FakeController()
        cycle(api, threshold=300)
        self.assertEqual(api.calls, ["A"])
        self.assertEqual(api.selected, [])

    def test_exactly_500_is_kept(self):
        api = FakeController(delays={"A": 500, "B": 20})
        cycle(api)
        self.assertEqual(api.calls, ["A"])
        self.assertEqual(api.selected, [])

    def test_above_300_selects_lowest_valid_delay(self):
        api = FakeController(delays={"A": 301, "B": 180, "C": 60, "D": None})
        cycle(api, threshold=300)
        self.assertEqual(set(api.calls), {"A", "B", "C", "D"})
        self.assertEqual(api.selected, ["C"])

    def test_dead_current_triggers_scan(self):
        api = FakeController(delays={"A": None, "B": 110})
        cycle(api, threshold=300)
        self.assertEqual(api.selected, ["B"])

    def test_all_above_300_still_selects_fastest_working_node(self):
        api = FakeController(delays={"A": 900, "B": 450})
        cycle(api, threshold=300)
        self.assertEqual(api.selected, ["B"])

    def test_all_dead_fails_closed_then_recovers(self):
        api = FakeController(delays={"A": None, "B": None})
        cycle(api, threshold=300)
        self.assertEqual(api.selected, ["REJECT"])
        api.delays["B"] = 90
        cycle(api, threshold=300)
        self.assertEqual(api.selected, ["REJECT", "B"])

    def test_healthy_cached_current_is_retained_after_watcher_restart(self):
        api = FakeController()
        cycle(api)
        self.assertEqual(api.calls, ["A"])
        self.assertEqual(api.selected, [])

    def test_unselected_group_scans_for_fastest_working_node(self):
        api = FakeController(current="REJECT")
        cycle(api)
        self.assertEqual(api.selected, ["B"])

    def test_default_threshold_switches_only_above_500(self):
        api = FakeController(delays={"A": 501, "B": 80})
        cycle(api)
        self.assertEqual(api.selected, ["B"])

    def test_removed_node_cannot_be_selected_after_scan(self):
        api = FakeController(delays={"A": 600, "B": 20})
        original = api.delay

        def probe(name):
            if name == "B":
                api.members = ["REJECT", "A"]
            return original(name)

        api.delay = probe
        cycle(api, threshold=300)
        self.assertNotIn("B", api.selected)

    def test_invalid_delays_and_direct_are_never_candidates(self):
        self.assertEqual(choose_proxy({"A": None, "B": 0, "C": -1}), "REJECT")
        self.assertEqual(choose_proxy({"A": 100, "DIRECT": 1, "REJECT": 1}), "A")

    def test_control_api_failure_does_not_change_selection(self):
        api = FakeController(delays={"A": 500, "B": 20})
        api.delay = lambda name: (_ for _ in ()).throw(PermissionError("401"))
        with self.assertRaises(PermissionError):
            cycle(api, threshold=300)
        self.assertEqual(api.selected, [])


class ConfigurationTests(unittest.TestCase):
    def test_lan_smoke_request_cannot_be_bypassed_by_no_proxy(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        from smoke_test import probe_through_proxy
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, self.headers.get("Host")))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            url = "http://192.168.1.100:8787/"
            with patch.dict("os.environ", {"NO_PROXY": "*", "no_proxy": "*"}):
                self.assertEqual(probe_through_proxy(url, server.server_port, method="GET"), 200)
            self.assertEqual(requests, [(url, "192.168.1.100:8787")])
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    def test_private_lan_targets_are_dialed_from_the_gateway(self):
        from ipaddress import ip_address, ip_network
        config = make_xray_config("id")
        rules = config.get("routing", {}).get("rules", [])
        outbounds = {item["tag"]: item for item in config["outbounds"]}
        for address in ["10.0.0.1", "10.255.255.254", "172.16.0.1", "172.31.255.254", "192.168.1.100"]:
            with self.subTest(address=address):
                matched = [rule for rule in rules
                           if "phone-vmess" in rule.get("inboundTag", [])
                           and any(ip_address(address) in ip_network(cidr) for cidr in rule.get("ip", []))]
                self.assertTrue(matched)
                self.assertEqual(outbounds[matched[0]["outboundTag"]]["protocol"], "freedom")

    def test_public_targets_still_use_the_subscription_group(self):
        from ipaddress import ip_address, ip_network
        config = make_xray_config("id")
        self.assertEqual(config["outbounds"][0]["tag"], "subscription-group")
        self.assertEqual(config["outbounds"][0]["protocol"], "socks")
        for address in ["8.8.8.8", "1.1.1.1", "9.255.255.255", "11.0.0.1", "172.15.255.255", "172.32.0.1", "192.169.0.1"]:
            with self.subTest(address=address):
                self.assertFalse(any(ip_address(address) in ip_network(cidr)
                                     for rule in config.get("routing", {}).get("rules", [])
                                     for cidr in rule.get("ip", [])))

    def test_lan_routes_do_not_expose_gateway_loopback(self):
        from ipaddress import ip_address, ip_network
        config = make_xray_config("id")
        self.assertFalse(any(ip_address("127.0.0.1") in ip_network(cidr)
                             for rule in config.get("routing", {}).get("rules", [])
                             for cidr in rule.get("ip", [])))

    def test_lan_freedom_explicitly_allows_only_private_lan_targets(self):
        from ipaddress import ip_address, ip_network
        config = make_xray_config("id")
        outbound = next(item for item in config["outbounds"] if item["tag"] == "lan-direct")
        allowed = [rule for rule in outbound["settings"].get("finalRules", [])
                   if rule.get("action") == "allow"]
        self.assertTrue(allowed)
        for address in ["10.0.0.1", "172.16.0.1", "192.168.1.100"]:
            with self.subTest(address=address):
                self.assertTrue(any(ip_address(address) in ip_network(cidr)
                                    for rule in allowed for cidr in rule.get("ip", [])))
        for address in ["127.0.0.1", "169.254.169.254", "8.8.8.8"]:
            with self.subTest(address=address):
                self.assertFalse(any(ip_address(address) in ip_network(cidr)
                                     for rule in allowed for cidr in rule.get("ip", [])))

    def test_browser_ip_destinations_are_recovered_from_http_and_tls(self):
        config = make_xray_config("id")
        sniffing = config["inbounds"][0]["sniffing"]
        self.assertIs(sniffing["enabled"], True)
        self.assertEqual(set(sniffing["destOverride"]), {"http", "tls"})
        self.assertFalse(sniffing.get("routeOnly", False))

    def test_vmess_frontend_preserves_credentials_and_forwards_to_local_group(self):
        config = make_xray_config("phone-id")
        inbound = config["inbounds"][0]
        self.assertEqual(inbound["protocol"], "vmess")
        self.assertEqual(inbound["port"], 10086)
        self.assertEqual(inbound["settings"]["clients"], [{"id": "phone-id", "alterId": 0}])
        self.assertEqual(config["outbounds"][0]["protocol"], "socks")
        self.assertEqual(config["outbounds"][0]["settings"]["servers"],
                         [{"address": "127.0.0.1", "port": 10809}])

    def test_link_export_uses_migrated_frontend_uuid_and_supports_legacy_config(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        temp_root = Path(__file__).resolve().parent / ".tmp"
        temp_root.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=temp_root) as directory:
            data = Path(directory)
            self.assertTrue(data.resolve().is_relative_to(temp_root.resolve()))
            (data / "config.json").write_text(json.dumps({"listeners": [{"users": [{"uuid": "old-id"}]}]}))
            self.assertEqual(configured_uuid(data), "old-id")
            (data / "xray.json").write_text(json.dumps(make_xray_config("new-id")))
            self.assertEqual(configured_uuid(data), "new-id")

    def test_threshold_uses_website_rtt_after_handshake(self):
        config = make_config("https://example.com/sub", "secret", "")
        self.assertIs(config.get("unified-delay"), True)

    def test_positive_core_delay_with_failed_url_validation_is_rejected(self):
        url = "https://example.com/204"
        api = Controller({"secret": "test-secret", "test_url": url})
        with patch.object(api, "request", side_effect=[
            {"delay": 88}, {"extra": {url: {"alive": False}}}
        ]):
            self.assertIsNone(api.delay("A"))

    def test_missing_url_validation_does_not_count_as_a_success(self):
        api = Controller({"secret": "test-secret", "test_url": "https://example.com/204"})
        with patch.object(api, "request", side_effect=[{"delay": 88}, {"extra": {}}]):
            with self.assertRaises(RuntimeError):
                api.delay("A")

    def test_generated_config_is_fail_closed_and_socks_is_loopback_only(self):
        config = make_config("https://example.com/subscribe?token=test", "secret", "")
        self.assertEqual(config["external-controller"], "127.0.0.1:9090")
        self.assertEqual(config["proxy-groups"][0]["proxies"], ["REJECT"])
        self.assertEqual(config["listeners"][0]["type"], "socks")
        self.assertEqual(config["listeners"][0]["listen"], "127.0.0.1")
        self.assertEqual(config["listeners"][0]["port"], 10809)
        self.assertEqual(config["listeners"][0]["proxy"], "订阅自动切换")
        self.assertEqual(config["rules"], ["MATCH,订阅自动切换"])
        self.assertFalse(config["proxy-providers"]["subscription"]["health-check"]["enable"])

    def test_subscription_download_does_not_depend_on_its_own_uninitialized_group(self):
        config = make_config("https://example.com/sub", "secret", "")
        self.assertEqual(config["proxy-providers"]["subscription"].get("proxy"), "DIRECT")

    def test_subscription_download_can_use_an_independent_host_proxy(self):
        config = make_config("https://example.com/sub", "secret", "",
                             subscription_proxy="http://host.docker.internal:10808")
        name = config["proxy-providers"]["subscription"]["proxy"]
        proxy = next(item for item in config["proxies"] if item["name"] == name)
        self.assertEqual(proxy["server"], "host.docker.internal")
        self.assertEqual(proxy["port"], 10808)
        self.assertEqual(proxy["type"], "http")

    def test_vmess_import_uses_external_port_and_same_uuid(self):
        import base64
        link = vmess_link("home.example.com", 23456, "my-uuid")
        payload = json.loads(base64.b64decode(link.removeprefix("vmess://")))
        self.assertEqual(payload["port"], "23456")
        self.assertEqual(payload["add"], "home.example.com")
        self.assertEqual(payload["id"], "my-uuid")
        self.assertEqual(payload["net"], "tcp")
        self.assertEqual(payload["aid"], "0")

    def test_api_encodes_names_and_checks_status_through_real_http(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, self.headers.get("Authorization")))
                body = (b'{"delay": 88}' if "/healthcheck?" in self.path else
                        b'{"extra":{"https://example.com/204":{"alive":true}}}')
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            api = Controller({"secret": "test-secret", "test_url": "https://example.com/204"})
            api.base = "http://127.0.0.1:" + str(server.server_port)
            self.assertEqual(api.delay("日本/A #1"), 88)
            self.assertTrue(requests[0][0].startswith("/providers/proxies/subscription/"))
            self.assertIn("/healthcheck?", requests[0][0])
            self.assertIn("%2F", requests[0][0])
            self.assertIn("expected=204", requests[0][0])
            self.assertEqual(requests[0][1], "Bearer test-secret")
        finally:
            server.shutdown()
            server.server_close()
            worker.join()


if __name__ == "__main__":
    unittest.main()
