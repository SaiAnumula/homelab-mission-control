from tests import safety  # noqa: F401; deny live I/O in targeted test runs

import io
import socket
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import Mock, patch

from deploy import dashboard_server, demo_snapshot


class DemoDeviceTests(unittest.TestCase):
    def test_devices_without_an_agent_serve_demo_data_without_network(self):
        for endpoint in ("", "demo", None):
            device = {"id": "ghost", "name": "Ghost", "type": "server"}
            if endpoint is not None:
                device["endpoint"] = endpoint
            with self.subTest(endpoint=endpoint), patch.object(dashboard_server, "open_endpoint") as request:
                dashboard_server.validate_devices([device])
                result = dashboard_server.fetch_device(device)
                live = dashboard_server.fetch_live(device)
                request.assert_not_called()
            self.assertEqual((result["online"], result["demo"], result["status"]), (True, True, "up"))
            self.assertEqual(result["name"], "Ghost")
            self.assertEqual(dashboard_server.validate_stats(result)["online"], True)
            self.assertEqual(dashboard_server.validate_live(live)["memory_total"], 32 * 2**30)
            self.assertTrue(all(0 <= core <= 100 for core in live["cores"]))

    def test_demo_devices_never_need_health_checks(self):
        self.assertFalse(dashboard_server.check_health({"id": "ghost", "name": "Ghost", "endpoint": "demo"}))


class FetchDeviceEndpointTests(unittest.TestCase):
    def test_transient_timeout_preserves_degraded_status(self):
        device = {"id": "node", "name": "Node", "endpoint": "http://node.example"}
        payload = b'{"online":true,"services":[{"name":"Fixture","state":"inactive"}]}'
        for error in (
            TimeoutError("private endpoint"),
            socket.timeout("private endpoint"),
            URLError(TimeoutError("private endpoint")),
            URLError(socket.timeout("private endpoint")),
        ):
            with self.subTest(error=type(error)):
                with patch.object(
                    dashboard_server, "open_endpoint", side_effect=[error, io.BytesIO(payload)],
                ) as request, self.assertLogs(dashboard_server.LOGGER, level="WARNING") as logs:
                    result = dashboard_server.fetch_device(device)
                self.assertEqual(result["status"], "degraded")
                self.assertEqual([call.kwargs["timeout"] for call in request.call_args_list], [4, 3])
                self.assertNotIn("private endpoint", str(logs.output))

    def test_persistent_timeout_only_retries_once(self):
        device = {"id": "node", "name": "Node", "endpoint": "http://node.example"}
        with patch.object(dashboard_server, "open_endpoint", side_effect=TimeoutError) as request, \
                self.assertLogs(dashboard_server.LOGGER, level="WARNING"):
            result = dashboard_server.fetch_device(device)
        self.assertFalse(result["online"])
        self.assertEqual(request.call_count, 2)

    def test_reachable_agent_endpoint_merges_stats_into_device(self):
        import io
        device = {"id": "node", "name": "Node", "endpoint": "http://node.example"}
        with patch.object(dashboard_server, "open_endpoint", return_value=io.BytesIO(
            b'{"online": true, "specs": {"cpu": "test"}, "usage": {"cpu": 7}}'
        )) as request:
            result = dashboard_server.fetch_device(device)
        self.assertTrue(result["online"])
        self.assertEqual(result["specs"], {"cpu": "test"})
        self.assertEqual(result["usage"], {"cpu": 7})
        self.assertEqual(result["name"], "Node")
        self.assertEqual(request.call_args.kwargs["timeout"], 4)

    def test_local_endpoint_resolves_to_local_agent(self):
        import io
        with patch.dict("os.environ", {"MISSION_CONTROL_PORT": "4243"}), patch.object(
            dashboard_server, "open_endpoint", return_value=io.BytesIO(
                b'{"online": true, "specs": {}, "usage": {}}'
            )
        ) as request:
            result = dashboard_server.fetch_device({"id": "local", "endpoint": "local"})
        self.assertTrue(result["online"])
        self.assertEqual(request.call_args.args[0].full_url, "http://127.0.0.1:4243/api/agent/stats")

    def test_unreachable_endpoint_reports_offline_with_reason(self):
        with patch.object(dashboard_server, "open_endpoint", side_effect=OSError("fixture timeout")):
            result = dashboard_server.fetch_device({"id": "dead", "endpoint": "http://down.example"})
        self.assertFalse(result["online"])
        self.assertTrue(result["error"])
        self.assertEqual(result["usage"], {})

    def test_agent_token_is_sent_on_data_requests_only(self):
        device = {"id": "node", "endpoint": "http://node.example"}
        for token, expected in (("", None), ("fixture-token", "Bearer fixture-token")):
            with self.subTest(token=token), patch.object(dashboard_server, "AGENT_TOKEN", token), \
                    patch.object(dashboard_server, "open_endpoint", side_effect=OSError) as request:
                dashboard_server.fetch_device(device)
                with self.assertRaises(OSError):
                    dashboard_server.fetch_live(device)
                dashboard_server.check_health(device)
                stats, live, health = (call.args[0] for call in request.call_args_list)
            self.assertEqual([stats.get_header("Authorization"), live.get_header("Authorization")], [expected] * 2)
            self.assertEqual(health, "http://node.example/api/health")

    def test_rejected_token_is_a_clear_error(self):
        device = {"id": "node", "name": "Node", "endpoint": "http://node.example"}
        error = HTTPError("http://node.example/api/agent/stats", 401, "Unauthorized", None, None)
        self.addCleanup(error.close)
        with patch.object(dashboard_server, "AGENT_TOKEN", "fixture-token"), \
                patch.object(dashboard_server, "open_endpoint", side_effect=error):
            result = dashboard_server.fetch_device(device)
        self.assertEqual(result["error"], dashboard_server.AGENT_AUTH_ERROR)
        self.assertNotIn("fixture-token", str(result))


class DashboardHandlerRoutingTests(unittest.TestCase):
    def test_load_devices_handles_missing_file_safely(self):
        from pathlib import Path
        with patch.object(dashboard_server, "DEVICES", Path("/nonexistent/devices.json")):
            with self.assertRaises(dashboard_server.ConfigurationError):
                dashboard_server.load_devices()

    def test_load_devices_handles_malformed_json_safely(self, tmp_path=None):
        import tempfile
        from pathlib import Path
        with tempfile.NamedTemporaryFile("w+", delete=False) as f:
            f.write("{ invalid json")
            f.flush()
            temp_path = Path(f.name)
        try:
            with patch.object(dashboard_server, "DEVICES", temp_path):
                with self.assertRaises(dashboard_server.ConfigurationError):
                    dashboard_server.load_devices()
        finally:
            temp_path.unlink(missing_ok=True)

    def test_do_get_query_string_routing(self):
        from unittest.mock import Mock
        handler = object.__new__(dashboard_server.Handler)
        handler.path = "/api/health?cache=123"
        handler.send_json = Mock()
        handler.do_GET()
        handler.send_json.assert_called_once_with({"ok": True})

    def test_unknown_api_route_is_json_404_instead_of_spa_html(self):
        from unittest.mock import Mock
        handler = object.__new__(dashboard_server.Handler)
        handler.path = "/api/missing?fixture=1"
        handler.send_json = Mock()
        handler.do_GET()
        handler.send_json.assert_called_once_with({"error": "Not found"}, status=404)

    def test_host_allowlist_blocks_rebinding_names(self):
        allowed = ("127.0.0.1:8080", "localhost", "LOCALHOST.", "[::1]:8080", "192.168.1.5", "169.254.1.1",
                   "100.101.102.103:8080", "[fd7a:115c:a1e0::1]", "dashboard:8080", "box.tail0.ts.net.",
                   "board.lan")
        denied = (None, "", "attacker.example", "8.8.8.8", "[2606:4700::1111]", "ts.net", "a:b:c", "x.ts.net.evil")
        for host in allowed + denied:
            with self.subTest(host=host):
                self.assertEqual(dashboard_server.host_allowed(host, extra={"board.lan"}), host in allowed)

    def test_disallowed_host_gets_403_before_routing(self):
        for host, ok in ((b"attacker.example", False), (b"127.0.0.1:8080", True)):
            handler = object.__new__(dashboard_server.Handler)
            handler.raw_requestline = b"GET /api/devices HTTP/1.1\r\n"
            handler.rfile, handler.wfile = io.BytesIO(b"Host: " + host + b"\r\n\r\n"), io.BytesIO()
            handler.client_address, handler.request_version = ("127.0.0.1", 1), "HTTP/1.1"
            with self.subTest(host=host), patch.object(handler, "log_message"):
                self.assertEqual(handler.parse_request(), ok)
                self.assertEqual(b" 403 " in handler.wfile.getvalue(), not ok)

    def test_spa_traversal_path_rewrites_to_index_html(self):
        handler = object.__new__(dashboard_server.Handler)
        handler.path = "/../etc/passwd"
        with patch.object(dashboard_server.SimpleHTTPRequestHandler, "do_GET", return_value=None) as super_get:
            handler.do_GET()
        self.assertEqual(handler.path, "/index.html")
        super_get.assert_called_once()

    def test_asset_traversal_path_returns_404(self):
        from unittest.mock import Mock
        handler = object.__new__(dashboard_server.Handler)
        handler.path = "/assets/../../etc/passwd"
        handler.send_error = Mock()
        with patch.object(dashboard_server.SimpleHTTPRequestHandler, "do_GET", return_value=None) as super_get:
            handler.do_GET()
        handler.send_error.assert_called_once_with(404)
        super_get.assert_not_called()

    def test_legitimate_asset_is_served_and_symlink_escapes_are_blocked(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            dist = tmp_root / "dist"
            assets = dist / "assets"
            assets.mkdir(parents=True)
            (assets / "app.js").write_text("console.log('ok');")
            outside = tmp_root / "secret.txt"
            outside.write_text("secret")
            (assets / "escape.js").symlink_to(outside)
            (dist / "escape.html").symlink_to(outside)

            with patch.object(dashboard_server, "DIST", dist):
                # Legitimate asset passes through unchanged
                ok_handler = object.__new__(dashboard_server.Handler)
                ok_handler.path = "/assets/app.js"
                ok_handler.send_error = Mock()
                with patch.object(dashboard_server.SimpleHTTPRequestHandler, "do_GET", return_value=None) as super_get:
                    ok_handler.do_GET()
                self.assertEqual(ok_handler.path, "/assets/app.js")
                ok_handler.send_error.assert_not_called()
                super_get.assert_called_once()

                # Asset symlink escaping DIST returns 404
                asset_esc = object.__new__(dashboard_server.Handler)
                asset_esc.path = "/assets/escape.js"
                asset_esc.send_error = Mock()
                with patch.object(dashboard_server.SimpleHTTPRequestHandler, "do_GET", return_value=None) as super_get:
                    asset_esc.do_GET()
                asset_esc.send_error.assert_called_once_with(404)
                super_get.assert_not_called()

                # Non-asset symlink escaping DIST rewrites to /index.html
                root_esc = object.__new__(dashboard_server.Handler)
                root_esc.path = "/escape.html"
                with patch.object(dashboard_server.SimpleHTTPRequestHandler, "do_GET", return_value=None) as super_get:
                    root_esc.do_GET()
                self.assertEqual(root_esc.path, "/index.html")
                super_get.assert_called_once()


if __name__ == "__main__":
    unittest.main()


class LiveTelemetryTests(unittest.TestCase):
    LIVE = {"online": True, "cpu": 40, "cores": [10, 70], "load": [1.5, 1, 0.5], "memory": 50,
            "net_rx": 100, "processes": [{"pid": 7, "name": "game", "cpu": 30.5, "memory": 2.0, "cmdline": "secret"}],
            "endpoint": "http://private.example", "collectedAt": "fixture"}

    def test_validate_live_keeps_only_public_fields(self):
        clean = dashboard_server.validate_live(self.LIVE)
        self.assertNotIn("endpoint", clean)
        self.assertEqual(clean["processes"], [{"pid": 7, "name": "game", "cpu": 30.5, "memory": 2.0}])
        self.assertEqual((clean["cpu"], clean["cores"], clean["gpu"]), (40, [10, 70], None))

    def test_validate_live_rejects_malformed_payloads(self):
        for bad in ({**self.LIVE, "cpu": "40"}, {**self.LIVE, "cpu": True}, {**self.LIVE, "cores": [1, None]},
                    {**self.LIVE, "cores": [0] * 2000}, {**self.LIVE, "load": [1, 2, 3, 4]},
                    {**self.LIVE, "processes": [{"pid": "7", "name": "x", "cpu": 1}]}, {**self.LIVE, "online": False}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dashboard_server.validate_live(bad)

    def test_old_agents_are_marked_unsupported_on_404(self):
        error = HTTPError("http://node.example/api/agent/live", 404, "Not Found", None, None)
        self.addCleanup(error.close)
        with patch.object(dashboard_server, "open_endpoint", side_effect=error), \
                self.assertRaises(dashboard_server.LiveUnsupported):
            dashboard_server.fetch_live({"id": "old", "endpoint": "http://node.example"})

    def test_monitor_never_waits_on_fetches_and_backs_off_failing_devices(self):
        clock = Mock(return_value=100.0)
        jobs = []
        outcomes = {"pc": {"cpu": 1}, "old": dashboard_server.LiveUnsupported(), "flaky": {"cpu": 2}}

        def fetch(device):
            outcome = outcomes[device["id"]]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        def run(ids=None):
            for job, entry in [item for item in jobs if ids is None or item[1]["device"]["id"] in ids]:
                jobs.remove((job, entry))
                job(entry)

        devices = [{"id": "pc", "endpoint": "a"}, {"id": "old", "endpoint": "b"}, {"id": "flaky", "endpoint": "c"}]
        monitor = dashboard_server.LiveMonitor(fetch=fetch, now=clock, submit=lambda job, entry: jobs.append((job, entry)))
        self.assertEqual(monitor.get(devices)["devices"], {"pc": None, "old": None, "flaky": None})
        self.assertEqual(len(jobs), 3)
        monitor.get(devices)
        self.assertEqual(len(jobs), 3, "Pending fetches are not started twice")
        run(["pc", "old"])
        self.assertEqual(monitor.get(devices)["devices"]["pc"], {"cpu": 1},
                         "A stalled device does not hold back the others")
        run()
        clock.return_value = 101.0
        outcomes["flaky"] = OSError("private endpoint")
        monitor.get(devices)
        self.assertEqual(sorted(entry["device"]["id"] for _, entry in jobs), ["flaky", "pc"])
        run()
        self.assertEqual(monitor.get(devices)["devices"]["flaky"], {"cpu": 2}, "A recent reading survives one failure")
        clock.return_value = 105.5
        self.assertIsNone(monitor.get(devices)["devices"]["flaky"])
        self.assertNotIn("old", [entry["device"]["id"] for _, entry in jobs], "Unsupported agents wait a minute")


class ServerClassTests(unittest.TestCase):
    def test_ipv6_literals_bind_ipv6_and_everything_else_keeps_ipv4(self):
        for host in ("::1", "::", "fd7a:115c:a1e0::1"):
            with self.subTest(host=host):
                self.assertEqual(dashboard_server.server_class(host).address_family, socket.AF_INET6)
        for host in ("0.0.0.0", "127.0.0.1", "100.64.0.1", "localhost", "node.example.ts.net"):
            with self.subTest(host=host):
                self.assertIs(dashboard_server.server_class(host), dashboard_server.ThreadingHTTPServer)


class DemoSnapshotTests(unittest.TestCase):
    def test_snapshot_includes_valid_devices_live_frames_and_monitor(self):
        devices = [
            {"id": "pc", "name": "Workstation", "type": "pc", "endpoint": "demo", "accent": "green"},
            {"id": "srv", "name": "Home Server", "type": "server", "endpoint": "demo", "accent": "cyan"},
            {"id": "edge", "name": "Game Server", "type": "server", "endpoint": "demo", "accent": "amber"},
        ]
        payload = demo_snapshot.snapshot(devices)
        self.assertEqual(payload["generatedAt"], demo_snapshot.BASE_TIME)
        self.assertEqual(len(payload["devices"]), 3)
        self.assertEqual(len(payload["live"]), demo_snapshot.LIVE_FRAMES)
        for result in payload["devices"]:
            self.assertEqual(dashboard_server.validate_stats(result)["online"], True)
            self.assertIn("availability", result)
            self.assertIsNotNone(result["availability"]["percent"])
        for reading in payload["live"][0].values():
            dashboard_server.validate_live(reading)
        monitor = payload["monitor"]
        self.assertEqual(monitor["schemaVersion"], 1)
        self.assertEqual(set(monitor["hosts"]), {"pc", "srv", "edge"})
        self.assertEqual(len(monitor["incidents"]), 1)
        incident = monitor["incidents"][0]
        self.assertEqual(incident["hostId"], "srv")
        self.assertIsNotNone(incident["endedAt"])
        self.assertEqual(incident["transitions"][0]["kind"], "host_unreachable")
        self.assertEqual(incident["transitions"][0]["unreachableSince"], incident["startedAt"])
        self.assertEqual(incident["transitions"][1]["hostDowntimeSeconds"], demo_snapshot.INCIDENT_DURATION)
        self.assertEqual({problem["device"] for problem in payload["problems"]}, {"srv", "edge"})
        self.assertEqual({problem["state"] for problem in payload["problems"]}, {"ended"})
        down = next(problem for problem in payload["problems"] if problem["kind"] == "device")
        srv_device = next(item for item in payload["devices"] if item["id"] == "srv")
        self.assertEqual(down["start"], srv_device["availability"]["lastDownAt"])
        self.assertEqual(srv_device["availability"]["percent"], monitor["hosts"]["srv"]["uptime"]["percent"])
