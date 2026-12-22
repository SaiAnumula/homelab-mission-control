from tests import safety  # noqa: F401; deny live I/O in targeted test runs

import io
import json
import unittest
from datetime import datetime
from unittest.mock import Mock, patch

from deploy import dashboard_server as dashboard


DEVICE = {"id": "node", "name": "Fixture Node", "endpoint": "http://node.example"}


class ConfigurationTests(unittest.TestCase):
    def test_rejects_bad_shapes_duplicate_ids_and_credentials(self):
        for value in ({}, [None], [{}], [DEVICE] * 65, [{**DEVICE, "endpoint": 123}],
                      [DEVICE, DEVICE], [{**DEVICE, "endpoint": "file:///tmp/fixture"}],
                      [{**DEVICE, "endpoint": "https://user:fixture@node.example"}],
                      [{**DEVICE, "endpoint": "http://node.example:invalid"}],
                      [{**DEVICE, "endpoint": "https://node.example?fixture=1"}]):
            with self.subTest(value=value), self.assertRaises(dashboard.ConfigurationError):
                dashboard.validate_devices(value)

    def test_empty_and_missing_endpoint_are_allowed(self):
        self.assertEqual(dashboard.validate_devices([]), [])
        device = {"id": "fixture", "name": "Fixture"}
        self.assertEqual(dashboard.validate_devices([device]), [device])

    def test_offline_hours_wrap_midnight_and_bad_values_are_dropped(self):
        def at(hour, minute):
            return datetime(2026, 12, 15, hour, minute)
        for window, inside, outside in (("00:00-10:00", (at(0, 0), at(9, 59)), (at(10, 0), at(23, 59))),
                                        ("23:00-09:00", (at(23, 0), at(0, 30), at(8, 59)), (at(9, 0), at(22, 59)))):
            for moment in inside:
                self.assertTrue(dashboard.expected_offline(window, moment), (window, moment))
            for moment in outside:
                self.assertFalse(dashboard.expected_offline(window, moment), (window, moment))
        for bad in ("24:00-01:00", "1:00-2:00", "08:00-08:00", "08:00", 800, None):
            with self.subTest(bad=bad), self.assertLogs(dashboard.LOGGER, "WARNING"):
                self.assertEqual(dashboard.validate_devices([{**DEVICE, "offlineHours": bad}]), [DEVICE])
                self.assertFalse(dashboard.expected_offline(bad, at(8, 0)))
            with self.assertNoLogs(dashboard.LOGGER, "WARNING"):
                dashboard.validate_devices([{**DEVICE, "offlineHours": bad}])

    def test_api_config_failure_has_error_status(self):
        for path in ("/api/devices?fixture=1", "/api/problems"):
            handler = object.__new__(dashboard.Handler)
            handler.path = path
            handler.send_json = Mock()
            with self.subTest(path=path), patch.object(
                dashboard, "load_devices", side_effect=dashboard.ConfigurationError("Bad fixture")
            ):
                handler.do_GET()
            handler.send_json.assert_called_once_with({"error": "Bad fixture"}, status=503)

    def test_api_returns_cached_payload_without_collecting_again(self):
        handler = object.__new__(dashboard.Handler)
        handler.path = "/api/devices"
        handler.send_json = Mock()
        with patch.object(dashboard, "load_devices", return_value=[DEVICE]), patch.object(
            dashboard, "DEVICE_MONITOR"
        ) as cache:
            cache.get.return_value = {"devices": []}
            handler.do_GET()
        cache.get.assert_called_once_with([DEVICE])
        handler.send_json.assert_called_once_with({"devices": []})


class TelemetryValidationTests(unittest.TestCase):
    def fetch(self, payload, device=None):
        with patch.object(dashboard, "open_endpoint", return_value=io.BytesIO(json.dumps(payload).encode())):
            return dashboard.fetch_device(device or DEVICE)

    def test_identity_and_private_config_do_not_leave_backend(self):
        result = self.fetch({"online": True, "id": "spoofed", "name": "Spoofed", "token": "fixture-secret",
                             "agent_hash": "0123456789ab"},
                            {**DEVICE, "token": "fixture-secret"})
        self.assertEqual(result["agent_hash"], "0123456789ab")
        self.assertEqual(result["id"], "node")
        self.assertEqual(result["name"], "Fixture Node")
        self.assertNotIn("token", result)
        self.assertNotIn("endpoint", result)
        self.assertEqual(result["status"], "up")
        self.assertIn("checkedAt", result)

    def test_invalid_agent_responses_report_down(self):
        for payload in ([], None, {}, {"online": "yes"}, {"online": True, "usage": []},
                        {"online": True, "services": [None]}, {"online": True, "os": []},
                        {"online": True, "agent_hash": 5}):
            with self.subTest(payload=payload):
                result = self.fetch(payload)
                self.assertFalse(result["online"])
                self.assertEqual(result["status"], "down")
                self.assertIn("Invalid telemetry", result["error"])

    def test_truncated_and_oversized_responses_report_down(self):
        for body in (b'{"online":', b'{"online": true, "uptime": NaN}',
                     b"x" * (dashboard.MAX_RESPONSE_BYTES + 1)):
            with patch.object(dashboard, "open_endpoint", return_value=io.BytesIO(body)):
                self.assertEqual(dashboard.fetch_device(DEVICE)["status"], "down")

    def test_nested_display_fields_and_nonfinite_numbers_are_rejected(self):
        for extra in ({"specs": {"cpu": {}}}, {"usage": {"cpu": []}},
                      {"containers": [{"name": {}}]}, {"services": [{"state": []}]},
                      {"drives": [{"capacity": {}}]}, {"services": [{"name": "fixture", "state": None}]}, {"uptime": float("inf")}):
            with self.subTest(extra=extra):
                self.assertEqual(self.fetch({"online": True, **extra})["status"], "down")

    def test_network_error_does_not_disclose_endpoint(self):
        with patch.object(dashboard, "open_endpoint", side_effect=OSError("private fixture URL")):
            result = dashboard.fetch_device(DEVICE)
        self.assertNotIn("private", result["error"])

    def test_unhealthy_services_containers_and_drives_are_degraded(self):
        for extra in ({"services": [{"name": "fixture", "state": "failed"}]},
                      {"services": [{"name": "fixture", "state": "unknown"}]},
                      {"containers": [{"name": "fixture", "state": "running", "health": "unhealthy"}]},
                      {"drives": [{"health": "warning"}]}):
            with self.subTest(extra=extra):
                self.assertEqual(self.fetch({"online": True, **extra})["status"], "degraded")
        self.assertEqual(self.fetch({"online": False})["status"], "down")

    def test_unverified_no_healthcheck_containers_stay_up(self):
        # Unknown is not failing: a running container Docker never probed must
        # not degrade the device, only read as unverified in the UI.
        for extra in ({"containers": [{"name": "plex", "state": "running", "health": "no_healthcheck"}]},
                      {"containers": [{"name": "plex", "state": "running", "health": None}]},
                      {"containers": [{"name": "plex", "state": "running"}]}):
            with self.subTest(extra=extra):
                self.assertEqual(self.fetch({"online": True, **extra})["status"], "up")

    def test_btrfs_errors_degrade_but_unknown_stays_up(self):
        clean = {"corruption_errs": 0, "read_io_errs": 0, "write_io_errs": 0,
                 "flush_io_errs": 0, "generation_errs": 0}
        corrupt = {**clean, "corruption_errs": 5}
        for extra in ({"btrfs": [{"mount": "/", "status": "errors", "errors": corrupt, "total_errors": 5, "last_error_at": "2026-12-07T05:10:00+00:00"}]},
                      {"btrfs": [{"mount": "/", "status": "errors", "errors": corrupt, "total_errors": 5, "last_error_at": None}]},
                      # Counters are trusted even if the status field disagrees.
                      {"btrfs": [{"mount": "/", "status": "ok", "errors": corrupt, "total_errors": 5}]}):
            with self.subTest(extra=extra):
                self.assertEqual(self.fetch({"online": True, **extra})["status"], "degraded")
        for extra in ({"btrfs": []}, {"btrfs": None},
                      {"btrfs": [{"mount": "/", "status": "ok", "errors": clean, "total_errors": 0}]},
                      {"btrfs": [{"mount": "/", "status": "unavailable", "errors": None, "total_errors": None}]}):
            with self.subTest(extra=extra):
                self.assertEqual(self.fetch({"online": True, **extra})["status"], "up")
        for extra in ({"btrfs": {}}, {"btrfs": [None]},
                      {"btrfs": [{"mount": "/", "status": "errors", "errors": {"corruption_errs": "5"}, "total_errors": 5}]},
                      {"btrfs": [{"mount": 1, "status": "errors"}]},
                      {"btrfs": [{"mount": "/", "status": "errors", "total_errors": True}]},
                      {"btrfs": [{"mount": "/", "status": "errors", "last_error_at": 123}]}):
            with self.subTest(extra=extra):
                self.assertEqual(self.fetch({"online": True, **extra})["status"], "down")

    def test_docker_collector_failure_degrades_an_otherwise_healthy_device(self):
        for extra in ({"docker_status": "error"},
                      {"docker_status": "error", "error": "Docker status check failed"},
                      {"error": "Docker status unavailable"}):
            with self.subTest(extra=extra):
                self.assertEqual(self.fetch({"online": True, **extra})["status"], "degraded")

    def test_docker_status_flows_through_and_healthy_values_stay_up(self):
        for status in ("ok", "absent"):
            with self.subTest(status=status):
                result = self.fetch({"online": True, "docker_status": status, "containers": []})
                self.assertEqual(result["status"], "up")
                self.assertEqual(result["docker_status"], status)
        self.assertEqual(self.fetch({"online": True, "docker_status": 5})["status"], "down")

    def test_disk_pressure_degrades_regardless_of_agent_version(self):
        # Newer agents send an explicit usage_status; older ones only a number.
        for extra in ({"drives": [{"usage_status": "warning", "usage": 80}]},
                      {"drives": [{"usage_status": "critical", "usage": 90}]},
                      {"drives": [{"usage": 91}]},
                      {"drives": [{"usage": 80}]}):
            with self.subTest(extra=extra):
                self.assertEqual(self.fetch({"online": True, **extra})["status"], "degraded")
        # An agent with custom ceilings has already classified the drive; 91% can be ok.
        for extra in ({"drives": [{"usage_status": "ok", "usage": 76}]},
                      {"drives": [{"usage_status": "ok", "usage": 91}]},
                      {"drives": [{"usage": 76}]},
                      {"drives": [{"usage": None}]},
                      {"drives": [{"usage_status": None}]},
                      {"drives": []}):
            with self.subTest(extra=extra):
                self.assertEqual(self.fetch({"online": True, **extra})["status"], "up")
        # usage_status must be a string, like the other display fields.
        self.assertEqual(self.fetch({"online": True, "drives": [{"usage_status": 90}]})["status"], "down")

    def test_drive_usage_status_honors_explicit_and_derived_pressure(self):
        for drive, expected in (({"usage_status": "critical", "usage": 40}, "critical"),
                                ({"usage_status": "warning"}, "warning"),
                                ({"usage": 90}, "critical"), ({"usage": 80}, "warning"),
                                ({"usage": 76}, "ok"), ({"usage": None}, None),
                                ({}, None), ({"usage": True}, None)):
            with self.subTest(drive=drive):
                self.assertEqual(dashboard.drive_usage_status(drive), expected)

    def test_server_fills_usage_status_from_its_own_thresholds(self):
        # An older agent sends only usage; the browser must see the server's class per drive.
        payload = {"online": True, "drives": [{"name": "sda", "usage": 72}, {"name": "sdb", "usage": 60},
                                              {"name": "sdc", "usage": None}, {"name": "sdd", "usage_status": "bogus", "usage": 90},
                                              {"name": "sde", "usage_status": "ok", "usage": 95}]}
        with patch.object(dashboard, "DISK_WARNING_PCT", 70.0), patch.object(dashboard, "DISK_CRITICAL_PCT", 85.0):
            result = self.fetch(payload)
        self.assertEqual(result["status"], "degraded")
        self.assertEqual([drive["usage_status"] for drive in result["drives"]],
                         ["warning", "ok", None, "critical", "ok"])
        self.assertNotIn("usage_status", payload["drives"][0])

    def test_status_follows_from_the_listed_problems(self):
        for extra, expected in (
            ({"online": False}, {("device", ""): "critical"}),
            ({"error": "boom"}, {("agent", ""): "warning"}),
            ({"docker_status": "error", "error": "boom"}, {("docker", ""): "warning"}),
            ({"services": [{"id": "web.service", "name": "Web", "state": "failed"}]},
             {("service", "web.service"): "warning"}),
            ({"containers": [{"name": "a", "state": "exited"}, {"name": "b", "state": "running", "health": "starting"},
                             {"name": "c", "state": "running", "health": "healthy"}]},
             {("container", "a"): "warning", ("container", "b"): "warning"}),
            ({"drives": [{"name": "sda", "health": "failing", "usage": 85}, {"name": "sdb", "health": "warning"},
                         {"name": "sdc", "usage_status": "critical"}, {"name": "sdd", "health": "healthy", "usage": 5}]},
             {("drive_health", "sda"): "critical", ("disk_usage", "sda"): "warning",
              ("drive_health", "sdb"): "warning", ("disk_usage", "sdc"): "critical"}),
            ({"btrfs": [{"mount": "/", "status": "errors", "total_errors": 2}]}, {("btrfs", "/"): "warning"}),
            ({"containers": [], "services": [], "drives": [], "btrfs": None}, {}),
        ):
            with self.subTest(extra=extra):
                stats = {"online": True, **extra}
                problems = dashboard.telemetry_problems(stats)
                self.assertEqual({key: severity for key, (severity, _detail) in problems.items()}, expected)
                status = "up" if not expected else "down" if ("device", "") in expected else "degraded"
                self.assertEqual(dashboard.telemetry_status(stats), status)
                self.assertNotIn("boom", str(problems))

    def test_json_response_has_error_status_and_no_store(self):
        handler = object.__new__(dashboard.Handler)
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.wfile = io.BytesIO()
        handler.send_json({"error": "fixture"}, status=503)
        handler.send_response.assert_called_once_with(503)
        handler.send_header.assert_any_call("Cache-Control", "no-store")
        self.assertEqual(json.loads(handler.wfile.getvalue()), {"error": "fixture"})


if __name__ == "__main__":
    unittest.main()
