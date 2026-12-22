from tests import safety  # noqa: F401; no live monitoring

import io
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from deploy import dashboard_server as dashboard


DEVICE = {"id": "pc", "name": "PC", "endpoint": "http://pc.example"}


class ManualPool:
    def __init__(self):
        self.jobs = []

    def submit(self, fn, *args):
        self.jobs.append((fn, args))

    def finish(self):
        jobs, self.jobs = self.jobs, []
        for fn, args in jobs:
            fn(*args)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0
        self.fetch = Mock(return_value={"online": True, "status": "up", "usage": {"cpu": 7},
                                       "checkedAt": "2026-10-15T16:00:00+00:00"})
        self.health = Mock(return_value=False)
        self.monitor = dashboard.DeviceMonitor(fetch=self.fetch, health=self.health, now=lambda: self.clock)
        self.pool = self.monitor._pool = ManualPool()
        self.monitor.get([DEVICE])

    def snapshot(self, devices=None):
        return self.monitor.get(devices or [DEVICE])["devices"][0]

    def check(self, at):
        self.clock = at
        self.monitor.run_due()
        self.pool.finish()

    def test_rejected_token_stays_the_reported_error_while_health_answers(self):
        self.fetch.return_value = dashboard.failed_device(DEVICE, dashboard.AGENT_AUTH_ERROR)
        self.health.return_value = True
        for at in (0, 1):
            self.check(at)
            self.assertEqual(self.snapshot()["error"], dashboard.AGENT_AUTH_ERROR)
        self.health.assert_called_once()

    def test_malformed_telemetry_shows_the_validation_reason_without_agent_text(self):
        self.monitor._fetch = dashboard.fetch_device
        self.health.return_value = True
        cases = (
            (b'{"online": true, "usage": []}', "Invalid telemetry: usage must be an object"),
            (b'{"online": true, "usage": {"agent-text": []}}',
             "Invalid telemetry: usage values must be finite numbers, strings or null"),
            (b'{"online": true, "specs": {"agent-text": []}}',
             "Invalid telemetry: specs values must be strings or null"),
            (b'{"online": "\\agent-text"}', "Invalid telemetry: response is not valid JSON"),
            (b"x" * (dashboard.MAX_RESPONSE_BYTES + 1), "Invalid telemetry: response exceeds size limit"),
            (b'{"online": false, "error": "Invalid telemetry: agent-text"}',
             "Telemetry delayed; device responds to health checks"),
        )
        self.fetch.return_value = {"online": False}
        self.check(0)
        for at, (body, reason) in enumerate(cases, start=20):
            with self.subTest(reason=reason), \
                    patch.object(dashboard, "open_endpoint", side_effect=lambda *_a, **_k: io.BytesIO(body)):
                self.check(at * 20)
                self.assertEqual((self.snapshot()["status"], self.snapshot()["error"]), ("stale", reason))

    def test_failing_device_reports_offline_only_inside_its_offline_hours(self):
        device, real = {**DEVICE, "offlineHours": "23:00-09:00"}, dashboard.datetime
        def status_at(hour):
            with patch.object(dashboard, "datetime", Mock(now=lambda tz=None: real(2026, 12, 15, hour, tzinfo=tz))):
                return self.snapshot([device])["status"]
        self.check(0)
        self.assertEqual(status_at(3), "up")
        self.fetch.return_value = dashboard.failed_device(DEVICE, "unreachable")
        self.check(10)
        self.assertEqual((status_at(3), status_at(12)), ("offline", "stale"))
        self.check(25)
        self.assertEqual((status_at(3), status_at(12)), ("offline", "down"))

    def test_initial_check_is_background_and_shared_by_clients(self):
        self.assertEqual(self.snapshot()["status"], "stale")
        self.fetch.assert_not_called()
        self.monitor.run_due()
        for _ in range(20):
            self.snapshot()
            self.monitor.run_due()
        self.assertEqual(len(self.pool.jobs), 1)
        self.pool.finish()
        self.assertEqual(self.snapshot()["status"], "up")
        self.fetch.assert_called_once()
        self.check(9.999)
        self.fetch.assert_called_once()
        self.check(10)
        self.assertEqual(self.fetch.call_count, 2)

    def test_running_scheduler_does_not_block_snapshot_reads_and_closes_cleanly(self):
        started, release = threading.Event(), threading.Event()
        def collect(_device):
            started.set()
            release.wait(timeout=2)
            return {"online": True, "status": "up"}
        self.fetch.side_effect = collect
        self.monitor.start()
        try:
            self.assertTrue(started.wait(timeout=1))
            self.assertEqual(self.snapshot()["status"], "stale")
        finally:
            release.set()
            self.monitor.close()
        self.assertEqual(self.snapshot()["status"], "up")
        self.assertFalse(self.monitor._thread.is_alive())

    def test_one_second_recovery_preserves_readings_and_resumes_telemetry(self):
        self.check(0)
        self.fetch.return_value = {"online": False}
        self.check(10)
        failed = self.snapshot()
        self.assertEqual(failed["status"], "stale")
        self.assertEqual(failed["usage"], {"cpu": 7})
        self.assertEqual(failed["lastGoodAt"], "2026-10-15T16:00:00+00:00")
        self.check(10.999)
        self.health.assert_not_called()
        self.health.return_value = True
        self.fetch.return_value = {"online": True, "status": "up", "usage": {"cpu": 9}}
        self.check(11)
        self.health.assert_called_once()
        self.assertEqual(self.snapshot()["usage"], {"cpu": 9})
        self.assertEqual(self.snapshot()["status"], "up")

    def test_down_at_exactly_ten_seconds_then_fifteen_second_checks(self):
        self.fetch.side_effect = OSError("private endpoint")
        self.check(0)
        for second in range(1, 10):
            self.check(second)
        self.clock = 9.999
        self.assertEqual(self.snapshot()["status"], "stale")
        self.clock = 10
        self.assertEqual(self.snapshot()["status"], "down")
        self.monitor.run_due()
        self.pool.finish()
        self.assertEqual(self.health.call_count, 10)
        self.check(24.999)
        self.assertEqual(self.health.call_count, 10)
        self.health.return_value = True
        self.fetch.side_effect = None
        self.check(25)
        self.assertEqual(self.snapshot()["status"], "up")
        self.assertNotIn("private", str(self.snapshot()))

    def test_healthy_connection_with_slow_metrics_remains_stale(self):
        self.fetch.return_value = {"online": False}
        self.check(0)
        self.health.return_value = True
        for second in range(1, 13):
            self.check(second)
        self.assertEqual(self.snapshot()["status"], "stale")
        self.assertIn("responds to health", self.snapshot()["error"])

    def test_persistently_failing_metrics_retry_fast_then_every_fifteen_seconds(self):
        self.fetch.return_value = {"online": False}
        self.check(0)
        self.health.return_value = True
        for second in range(1, 11):
            self.check(second)
        self.assertEqual(self.health.call_count, 10)
        self.check(24.999)
        self.assertEqual(self.health.call_count, 10)
        self.check(25)
        self.assertEqual(self.health.call_count, 11)
        self.assertEqual(self.snapshot()["status"], "stale")

    def test_next_check_is_timed_from_completion(self):
        def slow_fetch(_device):
            self.clock += 3
            return {"online": True, "status": "up"}
        self.fetch.side_effect = slow_fetch
        self.check(0)
        self.check(12.999)
        self.assertEqual(self.fetch.call_count, 1)
        self.check(13)
        self.assertEqual(self.fetch.call_count, 2)

    def test_down_does_not_clear_last_readings(self):
        self.check(0)
        self.fetch.return_value = {"online": False}
        self.check(10)
        self.check(20)
        self.assertEqual(self.snapshot()["status"], "down")
        self.assertFalse(self.snapshot()["online"])
        self.assertEqual(self.snapshot()["usage"], {"cpu": 7})

    def test_worker_limit_and_no_overlapping_checks_during_config_changes(self):
        devices = [{**DEVICE, "id": str(i)} for i in range(12)]
        self.monitor.get(devices)
        self.monitor.run_due()
        self.assertEqual(len(self.pool.jobs), 8)
        self.monitor.get([{**d, "name": "Renamed"} for d in devices])
        self.monitor.run_due()
        self.assertEqual(len(self.pool.jobs), 8)
        self.pool.finish()
        self.monitor.run_due()
        self.assertEqual(len(self.pool.jobs), 4)
        self.pool.finish()
        self.assertEqual(self.fetch.call_count, 12)

    def test_endpoint_change_ignores_old_result_and_keeps_global_worker_limit(self):
        self.monitor.run_due()
        replacement = {**DEVICE, "endpoint": "http://replacement.example", "name": "New PC"}
        self.monitor.get([replacement])
        self.pool.finish()
        self.assertEqual(self.snapshot([replacement])["status"], "stale")
        self.check(0)
        result = self.snapshot([replacement])
        self.assertEqual(result["status"], "up")
        self.assertEqual(result["name"], "New PC")
        self.assertNotIn("endpoint", result)

    def test_replaced_endpoints_cannot_exceed_worker_capacity(self):
        devices = [{**DEVICE, "id": str(i)} for i in range(8)]
        self.monitor.get(devices)
        self.monitor.run_due()
        replacement = [{**d, "endpoint": "http://replacement.example"} for d in devices]
        self.monitor.get(replacement)
        self.monitor.run_due()
        self.assertEqual(len(self.pool.jobs), 8)
        self.pool.finish()
        self.monitor.run_due()
        self.assertEqual(len(self.pool.jobs), 8)
        self.pool.finish()
        self.assertTrue(all(d["status"] == "up" for d in self.monitor.get(replacement)["devices"]))

    def test_health_exception_does_not_poison_future_checks(self):
        self.fetch.return_value = {"online": False}
        self.check(0)
        self.health.side_effect = RuntimeError("private endpoint")
        self.check(1)
        self.assertNotIn("private", str(self.snapshot()))
        self.health.side_effect = None
        self.health.return_value = True
        self.fetch.return_value = {"online": True, "status": "up"}
        self.check(2)
        self.assertEqual(self.snapshot()["status"], "up")

    def test_unexpected_state_update_error_releases_worker_for_retry(self):
        with patch.object(dashboard, "datetime") as date:
            date.now.side_effect = RuntimeError("fixture formatting error")
            self.check(0)
        self.assertEqual(self.snapshot()["status"], "stale")
        self.assertEqual(self.monitor._active, 0)
        self.health.return_value = True
        self.check(1)
        self.assertEqual(self.snapshot()["status"], "up")

    def test_scheduler_start_is_idempotent_and_can_restart_after_close(self):
        self.monitor.start()
        thread = self.monitor._thread
        try:
            self.monitor.start()
            self.assertIs(self.monitor._thread, thread)
        finally:
            self.monitor.close()
        self.assertIsNone(self.monitor._pool)
        self.monitor.start()
        try:
            self.assertIsNot(self.monitor._thread, thread)
            self.assertTrue(self.monitor._thread.is_alive())
        finally:
            self.monitor.close()

    def test_loader_starts_checks_at_boot_and_keeps_list_on_bad_config(self):
        other = {**DEVICE, "id": "nas"}
        load = Mock(side_effect=[[DEVICE], dashboard.ConfigurationError("bad JSON"), RecursionError(), [{}], [DEVICE, other]])
        monitor = dashboard.DeviceMonitor(fetch=self.fetch, health=self.health, now=lambda: self.clock, load=load)
        pool = monitor._pool = ManualPool()
        monitor.reload_due()
        monitor.run_due()
        pool.finish()
        self.fetch.assert_called_once()
        self.clock = 29.9
        monitor.reload_due()
        self.assertEqual(load.call_count, 1)
        self.clock = 30
        with self.assertLogs(dashboard.LOGGER, "WARNING"):
            monitor.reload_due()
        self.assertEqual(list(monitor._entries), ["pc"])
        for self.clock in (60, 90):
            with self.assertLogs(dashboard.LOGGER, "ERROR"):
                monitor.reload_due()
            self.assertEqual(list(monitor._entries), ["pc"])
        self.clock = 120
        monitor.reload_due()
        self.assertEqual(list(monitor._entries), ["pc", "nas"])
        self.assertEqual(monitor._entries["pc"]["last_good"]["usage"], {"cpu": 7})

    def test_removed_devices_stop_scheduling_and_empty_configuration_works(self):
        self.assertEqual(self.monitor.get([])["devices"], [])
        self.check(0)
        self.fetch.assert_not_called()


DAY = 1_800_000_000


class UptimeHistoryTests(unittest.TestCase):
    def record(self, *checks):
        spans = []
        for at, up in checks:
            spans = dashboard.record_uptime(spans, DAY + at, up)
        return spans

    def test_checks_extend_spans_and_a_silent_dashboard_counts_neither_way(self):
        spans = self.record((0, True), (10, True), (20, False), (30, False), (500, True), (490, False), (510, True))
        self.assertEqual(spans, [[DAY, DAY + 10, True], [DAY + 10, DAY + 30, False], [DAY + 500, DAY + 510, True]])
        summary = dashboard.uptime_summary([[DAY, DAY + 590, True], [DAY + 590, DAY + 600, False]], DAY + 600)
        self.assertEqual(summary["percent"], 98.3)
        self.assertEqual(summary["lastDownAt"], "2027-01-15T08:09:50+00:00")
        gap = dashboard.uptime_summary([[DAY, DAY + 300, True], [DAY + 9000, DAY + 9300, False]], DAY + 9300)
        self.assertEqual(gap["percent"], 50.0)

    def test_window_clips_old_time_and_short_history_is_not_enough_data(self):
        now = DAY + dashboard.UPTIME_WINDOW_SECONDS
        spans = [[DAY - 1000, DAY + 100, False], [DAY + 100, now, True]]
        self.assertEqual(dashboard.uptime_summary(spans, now)["percent"], 99.8)
        self.assertIsNone(dashboard.uptime_summary(spans, now)["lastDownAt"])
        self.assertEqual(dashboard.record_uptime(spans, now + 200, True), [[DAY + 100, now, True], [now + 200, now + 200, True]])
        self.assertIsNone(dashboard.uptime_summary([[DAY - 900, DAY - 1, False], [DAY, now, True]], now)["lastDownAt"])
        ahead = {"devices": {"pc": [[DAY, DAY + 100, True], [DAY + 100, DAY + 105, False], [DAY + 105, DAY + 110, True]]}}
        self.assertEqual(dashboard.parse_uptime_history(ahead, DAY + 102), {"pc": [[DAY, DAY + 100, True], [DAY + 100, DAY + 102, False]]})
        self.assertEqual(dashboard.uptime_summary([[DAY, DAY + 299, True]], DAY + 299),
                         {"percent": None, "lastDownAt": None})

    def test_outage_across_a_restart_keeps_its_first_down_time(self):
        spans = [[DAY, DAY + 100, True], [DAY + 100, DAY + 200, False], [DAY + 900, DAY + 1000, False]]
        self.assertEqual(dashboard.uptime_summary(spans, DAY + 1000)["lastDownAt"], "2027-01-15T08:01:40+00:00")
        spans = self.record((0, False), (100, False), (40000, False), (40100, False), (90000, False))
        self.assertIsNone(dashboard.uptime_summary(spans, DAY + 90000)["lastDownAt"])

    def test_scheduled_offline_hours_are_not_an_outage(self):
        clock, real = {"now": 0}, dashboard.datetime
        device = {**DEVICE, "offlineHours": "23:00-09:00"}
        fetch, health = Mock(return_value={"online": True, "status": "up"}), Mock(return_value=False)
        monitor = dashboard.DeviceMonitor(fetch=fetch, health=health, now=lambda: clock["now"],
                                          wall=lambda: DAY + clock["now"])
        monitor._pool = ManualPool()
        def run(until, hour):
            fake = Mock(now=lambda tz=None: real(2026, 12, 15, hour, tzinfo=tz), fromtimestamp=real.fromtimestamp)
            with patch.object(dashboard, "datetime", fake):
                for clock["now"] in range(clock["now"], until):
                    monitor.get([device])
                    monitor.run_due()
                    monitor._pool.finish()
                return monitor.get([device])["devices"][0]["availability"]
        self.assertEqual(run(200, 22), {"percent": None, "lastDownAt": None})
        # Inside the window, answering, telemetry-only failures and down all count neither way.
        self.assertEqual(run(600, 3), {"percent": None, "lastDownAt": None})
        fetch.return_value, health.return_value = {"online": False, "error": "telemetry unreachable"}, True
        self.assertEqual(run(1000, 3), {"percent": None, "lastDownAt": None})
        fetch.side_effect, health.return_value = OSError("powered off"), False
        self.assertEqual(run(1400, 3), {"percent": None, "lastDownAt": None})
        # The first check after the window starts a new span instead of bridging it.
        self.assertEqual(run(1800, 12), {"percent": 32.7, "lastDownAt": "2027-01-15T08:23:25+00:00"})
        # A skipped check splits the span even when the next one comes within the 60-second gap cutoff.
        run(1900, 12)
        run(1925, 3)
        self.assertEqual(run(1940, 12), {"percent": 28.3, "lastDownAt": "2027-01-15T08:23:25+00:00"})

    def test_monitor_records_down_time_and_reloads_it_after_a_restart(self):
        clock = {"now": 0}
        fetch = Mock(return_value={"online": True, "status": "up"})
        health = Mock(return_value=False)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "uptime-history.json"
            def monitor():
                result = dashboard.DeviceMonitor(fetch=fetch, health=health, now=lambda: clock["now"],
                                                 history_path=path, wall=lambda: DAY + clock["now"])
                result.load_history()
                result._pool = ManualPool()
                return result
            first = monitor()
            fetch.side_effect = OSError("private endpoint")
            for clock["now"] in range(0, 60):
                first.get([DEVICE])
                first.run_due()
                first._pool.finish()
            fetch.side_effect = None
            health.return_value = True
            for clock["now"] in range(60, 400):
                first.run_due()
                first._pool.finish()
            first.save_history()
            self.assertEqual(list(path.parent.iterdir()), [path])
            clock["now"] = 430
            second = monitor()
            second.get([DEVICE])
            second.run_due()
            second._pool.finish()
            availability = second.get([DEVICE])["devices"][0]["availability"]
            self.assertEqual(availability["percent"], 88.1)
            self.assertEqual(availability["lastDownAt"], "2027-01-15T08:00:10+00:00")
            for corrupt in ("{broken", '{"devices": {"pc": [[1e15, 1e15, false]]}}', '{"devices": {"pc": [[1%s, 1, true]]}}' % ("0" * 400),
                            f'{{"devices": {{"pc": [[{DAY}, {DAY + 400}, true], [{DAY + 10}, {DAY + 20}, false]]}}}}'):
                path.write_text(corrupt)
                with self.subTest(corrupt=corrupt[:30]), self.assertLogs(dashboard.LOGGER, "WARNING"):
                    self.assertIsNone(monitor().get([DEVICE])["devices"][0]["availability"]["percent"])
            # Deep nesting overflows the decoder only on a small enough stack, so raise it directly.
            with patch.object(dashboard.json, "loads", side_effect=RecursionError("too deep")), \
                    self.assertLogs(dashboard.LOGGER, "WARNING"):
                self.assertIsNone(monitor().get([DEVICE])["devices"][0]["availability"]["percent"])


class HealthTests(unittest.TestCase):
    def test_redirects_never_contact_the_redirect_target(self):
        from email.message import Message
        for health_check in (False, True):
            response = io.BytesIO(b"")
            response.code, response.msg = 302, "Found"
            headers = Message()
            headers["Location"] = "http://unexpected.example/private"
            response.info = lambda: headers
            with self.subTest(health=health_check), patch.object(
                dashboard.urllib.request.HTTPHandler, "http_open", return_value=response
            ) as transport:
                if health_check:
                    self.assertFalse(dashboard.check_health(DEVICE))
                else:
                    self.assertEqual(dashboard.fetch_device(DEVICE)["status"], "down")
                transport.assert_called_once()

    def test_health_has_short_timeout_and_validates_payload(self):
        for body, expected in [(b'{"ok": true}', True), (b'{"ok": false}', False),
                               (b'[]', False), (b'broken', False), (b'x' * 16385, False)]:
            with self.subTest(body=body[:20]), patch.object(
                dashboard, "open_endpoint", return_value=io.BytesIO(body)
            ) as request:
                self.assertEqual(dashboard.check_health(DEVICE), expected)
                self.assertEqual(request.call_args.kwargs["timeout"], 1)
                self.assertEqual(request.call_args.args[0], "http://pc.example/api/health")

    def test_network_errors_and_local_endpoint(self):
        with patch.object(dashboard, "open_endpoint", side_effect=OSError):
            self.assertFalse(dashboard.check_health(DEVICE))
        with patch.dict("os.environ", {"MISSION_CONTROL_PORT": "4243"}), patch.object(
            dashboard, "open_endpoint", return_value=io.BytesIO(b'{"ok": true}')
        ) as request:
            self.assertTrue(dashboard.check_health({"endpoint": "local"}))
            self.assertEqual(request.call_args.args[0], "http://127.0.0.1:4243/api/health")


if __name__ == "__main__":
    unittest.main()
