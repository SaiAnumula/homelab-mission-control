from tests import safety  # noqa: F401; no live monitoring

import io
import json
import os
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
                self.assertIn(corrupt, [kept.read_text() for kept in path.parent.glob("*.rejected-*")])
                self.assertFalse(path.exists())
            for attempt in range(dashboard.MAX_REJECTED_HISTORIES + 1):
                path.write_text(f"{{broken {attempt}")
                os.utime(path, (DAY + attempt, DAY + attempt))
                with self.assertLogs(dashboard.LOGGER, "WARNING"):
                    monitor()
            self.assertEqual(len(list(path.parent.iterdir())), dashboard.MAX_REJECTED_HISTORIES)
            # Deep nesting overflows the decoder only on a small enough stack, so raise it directly.
            with patch.object(dashboard.json, "loads", side_effect=RecursionError("too deep")), \
                    self.assertLogs(dashboard.LOGGER, "WARNING"):
                self.assertIsNone(monitor().get([DEVICE])["devices"][0]["availability"]["percent"])


class ProblemHistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "uptime-history.json"
        self.path.write_text('{"devices": {}}')
        self.clock, self.wall_offset = 0, DAY
        self.device = DEVICE
        self.health = Mock(return_value=False)
        self.fetch = Mock()
        self.report()
        self.start()

    def start(self):
        self.monitor = dashboard.DeviceMonitor(fetch=self.fetch, health=self.health, now=lambda: self.clock,
                                               history_path=self.path, wall=lambda: self.clock + self.wall_offset)
        self.monitor.load_history()
        self.monitor._pool = ManualPool()
        self.monitor.get([self.device])

    def restart(self, away=0):
        self.monitor.save_history()
        self.clock += away
        self.start()

    def report(self, **stats):
        self.fetch.side_effect = None
        self.fetch.return_value = {"online": True, "containers": [], "services": [], "drives": [], **stats}

    def service(self, state="failed", name="web"):
        self.report(services=[{"name": name, "state": state}])

    def disk(self, usage):
        self.report(drives=[{"name": "sda", "mount": "/data", "usage": usage}])

    def lose_agent(self, reachable=False):
        self.fetch.side_effect = OSError("http://pc.example secret")
        self.health.return_value = reachable

    def run_for(self, seconds, step=1):
        for _ in range(0, seconds, step):
            self.monitor.run_due()
            self.monitor._pool.finish()
            self.clock += step

    def problems(self):
        """Listed problems with times as seconds since the test began."""
        def seconds(value):
            return value and int(dashboard.datetime.fromisoformat(value).timestamp()) - DAY
        times = ("start", "end", "lastSeenAt", "goneAt")
        return [{key: seconds(value) if key in times else value for key, value in problem.items()}
                for problem in self.monitor.get_problems([self.device])["problems"]]

    def only(self, *fields):
        problem, = self.problems()
        return tuple(problem[field] for field in fields)

    def test_problem_opens_and_closes_with_the_checks_that_saw_it(self):
        self.run_for(100)
        self.service()
        self.run_for(200)
        self.assertEqual(self.problems(), [{
            "device": "pc", "kind": "service", "subject": "web", "severity": "warning", "detail": "failed",
            "state": "ongoing", "start": 100, "end": None, "lastSeenAt": 290, "goneAt": None}])
        self.report()
        self.run_for(100)
        self.assertEqual(self.only("state", "start", "end", "lastSeenAt", "goneAt"), ("ended", 100, 300, 290, 300))
        self.disk(85)
        self.run_for(200)
        self.assertEqual([problem["kind"] for problem in self.problems()], ["disk_usage", "service"])

    def test_device_down_is_listed_at_once_and_leaves_inner_problems_unknown(self):
        self.service()
        self.run_for(200)
        self.lose_agent()
        self.run_for(5)
        self.assertEqual(self.only("kind", "state"), ("service", "unknown"))
        self.run_for(300)
        down, service = self.problems()
        self.assertEqual((down["kind"], down["subject"], down["severity"], down["state"], down["start"]),
                         ("device", None, "critical", "ongoing", 210))
        self.assertEqual((service["state"], service["end"], service["lastSeenAt"]), ("unknown", None, 190))
        # A health answer ends the outage but says nothing about the service.
        self.health.return_value = True
        self.run_for(100)
        down, service = self.problems()
        self.assertEqual((down["state"], service["state"]), ("ended", "unknown"))
        self.assertEqual(down["end"], down["goneAt"])
        self.service()
        self.run_for(20)
        self.assertEqual([(p["kind"], p["state"], p["start"]) for p in self.problems()],
                         [("device", "ended", 210), ("service", "ongoing", 0)])

    def test_stale_device_is_not_a_problem(self):
        self.run_for(20)
        self.lose_agent()
        self.run_for(9)
        self.health.return_value = True
        self.run_for(600)
        self.assertEqual(self.monitor.get([DEVICE])["devices"][0]["status"], "stale")
        self.assertEqual(self.problems(), [])

    def test_problem_gone_after_a_gap_has_no_end_time(self):
        self.service()
        self.run_for(200)
        self.lose_agent(reachable=True)
        self.run_for(600)
        self.report()
        self.run_for(20)
        state, end, seen, gone = self.only("state", "end", "lastSeenAt", "goneAt")
        self.assertEqual((state, end, seen), ("ended", None, 190))
        self.assertGreaterEqual(gone, 800)

    def test_restart_keeps_one_interval_and_never_invents_an_end(self):
        self.service()
        self.run_for(200)
        self.restart(away=3600)
        self.assertEqual(self.only("state", "start", "lastSeenAt"), ("unknown", 0, 190))
        self.run_for(10)
        self.assertEqual(self.only("state", "start", "lastSeenAt"), ("ongoing", 0, 3800))
        self.report()
        self.restart(away=3600)
        self.run_for(10)
        self.assertEqual(self.only("state", "end", "lastSeenAt", "goneAt"), ("ended", None, 3800, 7410))

    def test_unreadable_parts_of_the_telemetry_do_not_close_problems(self):
        broken = {"containers": [{"name": "media", "state": "exited"}], "services": [{"name": "web", "state": "failed"}],
                  "drives": [{"name": "sda", "health": "failing", "usage": 95}],
                  "btrfs": [{"mount": "/", "status": "errors", "total_errors": 2}]}
        def states():
            return {problem["kind"]: problem["state"] for problem in self.problems()}
        self.report(**broken)
        self.run_for(200)
        inner = ("container", "drive_health", "disk_usage", "btrfs")
        self.assertEqual(states(), dict.fromkeys((*inner, "service"), "ongoing"))
        for drives, btrfs in (([], None), ([{"name": "sda", "health": "unavailable", "usage": None}],
                                           [{"mount": "/", "status": "unavailable", "total_errors": None}])):
            self.report(docker_status="error", error="secret", drives=drives, btrfs=btrfs)
            self.run_for(200)
            self.assertEqual(states(), {**dict.fromkeys(inner, "unknown"), "service": "ended", "docker": "ongoing"})
        self.assertNotIn("secret", json.dumps(self.problems()))
        self.report(drives=[{"name": "sda", "health": "healthy", "usage": 10}],
                    btrfs=[{"mount": "/", "status": "ok", "total_errors": 0}])
        self.run_for(20)
        self.assertEqual(set(states().values()), {"ended"})

    def test_offline_hours_are_unobserved(self):
        real, self.device = dashboard.datetime, {**DEVICE, "offlineHours": "23:00-09:00"}
        def run_at(hour, seconds):
            fake = Mock(now=lambda tz=None: real(2026, 12, 15, hour, tzinfo=tz), fromtimestamp=real.fromtimestamp,
                        fromisoformat=real.fromisoformat)
            with patch.object(dashboard, "datetime", fake):
                self.monitor.get([self.device])
                self.run_for(seconds)
        self.service()
        run_at(22, 200)
        self.lose_agent()
        run_at(3, 600)
        self.assertEqual(self.only("kind", "state", "lastSeenAt"), ("service", "unknown", 190))
        self.report()
        self.health.return_value = True
        run_at(3, 60)
        self.assertEqual(self.only("state"), ("unknown",))
        run_at(12, 60)
        self.assertEqual(self.only("kind", "state", "end"), ("service", "ended", None))

    def test_failed_service_check_does_not_confirm_an_earlier_problem(self):
        self.service()
        self.run_for(200)
        self.service("unknown")
        self.run_for(200)
        self.assertEqual(self.only("detail", "state", "lastSeenAt"), ("failed", "unknown", 190))
        self.service("active")
        self.run_for(20)
        self.assertEqual(self.only("state", "end"), ("ended", None))
        # Nor does it reopen one that was just fixed.
        self.service("unknown")
        self.run_for(20)
        self.assertEqual(self.only("detail", "state"), ("failed", "ended"))

    def test_problem_older_than_the_window_does_not_return_after_a_long_stop(self):
        self.service()
        self.run_for(200)
        self.service("active")
        self.restart(away=8 * 24 * 3600)
        self.run_for(20)
        self.assertEqual(self.problems(), [])

    def test_removed_device_loses_its_problems_and_late_checks_are_ignored(self):
        self.service()
        self.run_for(201)
        self.clock += 10
        self.monitor.run_due()
        self.assertEqual(self.monitor.get_problems([])["problems"], [])
        self.monitor._pool.finish()
        self.monitor.save_history()
        self.assertEqual(json.loads(self.path.read_text())["problems"], {})
        self.assertEqual(self.problems(), [])

    def test_clock_stepping_back_keeps_recording_and_interval_lengths(self):
        self.service()
        self.run_for(200)
        self.report()
        self.run_for(400)
        self.disk(85)
        self.run_for(200)
        self.wall_offset -= 3600
        self.assertTrue(all(problem["start"] <= self.clock - 3600 for problem in self.problems()))
        self.run_for(10)
        disk, service = self.problems()
        self.assertEqual((disk["state"], disk["lastSeenAt"] - disk["start"]), ("ongoing", 190))
        self.assertEqual((service["state"], service["end"] - service["start"]), ("ended", 200))
        self.disk(10)
        self.run_for(20)
        self.assertEqual(self.problems()[0]["end"], self.clock - 3600 - 20)
        # A step back during a gap hides how long the gap was, so there is no end to claim.
        self.disk(85)
        self.run_for(200)
        self.wall_offset -= 3600
        self.disk(10)
        self.run_for(20)
        disk = next(problem for problem in self.problems() if problem["kind"] == "disk_usage")
        self.assertEqual((disk["state"], disk["end"]), ("ended", None))

    def test_short_problems_stay_out_and_repeats_join_up(self):
        for state in ("exited", "running"):
            self.report(containers=[{"name": "media", "state": state, "health": "starting"}])
            self.run_for(40)
        self.report()
        self.run_for(400)
        self.assertEqual(self.problems(), [])
        # A crash loop never fails for long at once, yet it is one lasting problem.
        for _ in range(10):
            self.service()
            self.run_for(20)
            self.report()
            self.run_for(20)
        self.assertEqual(self.only("state", "start"), ("ended", 480))
        self.assertEqual(self.only("end"), (860,))

    def test_disk_getting_worse_is_one_problem_at_its_worst(self):
        for usage in (85, 98, 95, 85):
            self.disk(usage)
            self.run_for(200)
        self.assertEqual(self.only("kind", "subject", "severity", "detail", "state", "start"),
                         ("disk_usage", "sda", "critical", "98% used on /data", "ongoing", 0))

    def test_flapping_is_capped_and_finished_problems_expire(self):
        for _ in range(dashboard.PROBLEM_MAX_RECORDS + 20):
            self.service()
            self.run_for(200, step=50)
            self.report()
            self.run_for(400, step=50)
        problems = self.problems()
        self.assertEqual(len(problems), dashboard.PROBLEM_MAX_RECORDS)
        self.assertEqual(problems[0]["start"], self.clock - 600)
        self.clock += dashboard.PROBLEM_WINDOW_SECONDS
        self.run_for(10)
        self.assertEqual(self.problems(), [])

    def test_untrusted_subjects_are_bounded(self):
        self.service()
        self.run_for(200)
        for batch in range(10):
            self.report(services=[{"name": "web", "state": "failed"}],
                        containers=[{"name": f"{batch}-{n}" + "x" * 1000, "state": "y" * 1000} for n in range(2000)])
            self.run_for(10)
        self.assertLessEqual(len(self.monitor._problems["pc"]), dashboard.PROBLEM_MAX_RECORDS)
        self.assertEqual(self.problems()[-1]["subject"], "web")
        self.run_for(200)
        problems = self.problems()
        self.assertEqual(len(problems), dashboard.PROBLEM_MAX_ONGOING_PER_KIND + 1)
        self.assertLessEqual(max(len(problem[key]) for problem in problems for key in ("subject", "detail")),
                             dashboard.PROBLEM_TEXT_MAX)

    def test_old_and_damaged_files_load_what_is_valid(self):
        spans = [[DAY - 1000, DAY - 500, True], [DAY - 500, DAY - 400, False]]
        record = {"kind": "service", "subject": "web", "severity": "warning", "detail": "failed",
                  "start": DAY - 900, "seen": DAY - 600, "gone": DAY - 590, "end": DAY - 590}
        def load(saved):
            self.path.write_text(json.dumps(saved))
            self.start()
            return self.monitor.get([DEVICE])["devices"][0]["availability"]["percent"], len(self.problems())
        with self.assertNoLogs(dashboard.LOGGER, "WARNING"):
            self.assertEqual(load({"devices": {"pc": spans}}), (83.3, 0))
            self.assertEqual(load({"devices": {"pc": spans}, "problems": {"pc": [record]}}), (83.3, 1))
            self.assertEqual(load({"devices": {"pc": [*spans, [DAY, DAY + 30, True]]}})[0], 83.3)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        def kept():
            return [json.loads(path.read_text()) for path in self.path.parent.glob("*.rejected-*")]
        # One part the clock would cut, one refused, and both refused: each file is kept whole, once.
        late = {**record, "seen": DAY + 7200, "gone": DAY + 7210, "end": DAY + 7210}
        for saved, loaded in (({"devices": {"pc": [*spans, [DAY + 3600, DAY + 7200, True]]}, "problems": {"pc": [record]}}, (83.3, 1)),
                              ({"devices": {"pc": spans}, "problems": {"pc": [late]}}, (83.3, 1)),
                              ({"devices": {"pc": spans}, "problems": None}, (83.3, 0)),
                              ({"devices": None, "problems": {"pc": [late]}}, (None, 1)),
                              ({"devices": None, "problems": None}, (None, 0))):
            with self.subTest(saved=str(saved)[:80]), self.assertLogs(dashboard.LOGGER, "WARNING") as logs:
                self.assertEqual(load(saved), loaded)
                self.assertEqual((len(logs.output), kept()), (1, [saved]))
            # The server's own new file is fine at the next start, even with the clock still behind.
            self.monitor.save_history()
            with self.assertNoLogs(dashboard.LOGGER, "WARNING"):
                self.start()
            self.assertEqual(kept(), [saved])
            for path in self.path.parent.glob("*.rejected-*"):
                path.unlink()
        for bad in (None, [], {"pc": None}, {"pc": [None]}, {"pc": [{**record, "kind": "other"}]},
                    {"pc": [{**record, "severity": 1}]}, {"pc": [{**record, "subject": "x" * 1000}]},
                    {"pc": [{**record, "seen": DAY - 901}]}, {"pc": [{**record, "end": DAY - 600}]},
                    {"pc": [{**record, "gone": DAY * 9, "end": None}]}, {"pc": [{**record, "start": 10 ** 400}]},
                    {"pc": [record] * (dashboard.PROBLEM_MAX_RECORDS + 1)}):
            with self.subTest(bad=str(bad)[:80]), self.assertLogs(dashboard.LOGGER, "WARNING"):
                self.assertEqual(load({"devices": {"pc": spans}, "problems": bad}), (83.3, 0))
        with self.assertLogs(dashboard.LOGGER, "WARNING"):
            self.assertEqual(load({"devices": None, "problems": {"pc": [record]}}), (None, 1))
        self.path.write_text("{broken")
        with self.assertLogs(dashboard.LOGGER, "WARNING"):
            self.start()
        self.assertEqual(self.problems(), [])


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
