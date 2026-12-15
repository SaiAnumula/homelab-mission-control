from tests import safety  # noqa: F401; deny live I/O in targeted test runs

import hashlib
import io
import json
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, mock_open, patch

from agent import telemetry_agent as agent


class StatsCompositionTests(unittest.TestCase):
    def setUp(self):
        agent.os_name.cache_clear()
        self.addCleanup(agent.os_name.cache_clear)

    def test_stats_maps_fixture_collectors_and_missing_storage(self):
        fixtures = {
            "memory": (16 * 2**30, 30), "storage_details": [],
            "cpu_details": ("Fixture CPU", "4C / 8T"), "gpu_details": ("Fixture GPU", 20, 2 * 2**30, 8 * 2**30),
            "io_rates": ("1 MB/s", "2 MB/s", "3 MB/s", "4 MB/s"),
            "cpu_usage": 10, "system_temperature": None, "docker_containers": [], "monitored_services": [],
        }
        def fixture_read(path):
            return 'PRETTY_NAME="Fixture OS"' if path == "/etc/os-release" else "1234 0"
        with ExitStack() as stack:
            for name, value in fixtures.items():
                stack.enter_context(patch.object(agent, name, return_value=value))
            stack.enter_context(patch.object(agent, "read", side_effect=lambda path, *_args: fixture_read(path)))
            fallback = stack.enter_context(patch.object(agent.platform, "platform", side_effect=AssertionError("Unneeded platform probe")))
            data = agent.stats()
            fallback.assert_not_called()
        self.assertTrue(data["online"])
        self.assertEqual(data["os"], "Fixture OS")
        self.assertEqual(data["uptime"], 1234)
        self.assertEqual(data["specs"]["disk"], "Unavailable")
        self.assertIsNone(data["usage"]["disk"])
        self.assertEqual(data["usage"]["gpu_vram"], 25)
        self.assertIsNone(data["btrfs"])
        self.assertIn("collectedAt", data)
        source = Path(agent.__file__).read_bytes()
        self.assertEqual(data["agent_hash"], hashlib.sha256(source).hexdigest()[:12])

    def test_stats_carries_the_btrfs_collector_result(self):
        fixtures = {
            "memory": (16 * 2**30, 30), "storage_details": [],
            "cpu_details": ("Fixture CPU", "4C / 8T"), "gpu_details": ("Fixture GPU", 20, 2 * 2**30, 8 * 2**30),
            "io_rates": ("1 MB/s", "2 MB/s", "3 MB/s", "4 MB/s"),
            "cpu_usage": 10, "system_temperature": None, "docker_containers": [], "monitored_services": [],
            "btrfs_device_stats": [{"mount": "/", "status": "errors",
                                    "errors": {"corruption_errs": 5}, "total_errors": 5}],
        }
        def fixture_read(path):
            return 'PRETTY_NAME="Fixture OS"' if path == "/etc/os-release" else "1234 0"
        with ExitStack() as stack:
            for name, value in fixtures.items():
                stack.enter_context(patch.object(agent, name, return_value=value))
            stack.enter_context(patch.object(agent, "read", side_effect=lambda path, *_args: fixture_read(path)))
            data = agent.stats()
        self.assertEqual(data["btrfs"], fixtures["btrfs_device_stats"])

    def test_stats_surfaces_a_failing_docker_collector(self):
        fixtures = {
            "memory": (16 * 2**30, 30), "storage_details": [],
            "cpu_details": ("Fixture CPU", "4C / 8T"), "gpu_details": ("Fixture GPU", 20, 2 * 2**30, 8 * 2**30),
            "io_rates": ("1 MB/s", "2 MB/s", "3 MB/s", "4 MB/s"),
            "cpu_usage": 10, "system_temperature": None, "monitored_services": [],
        }
        def fixture_read(path):
            return 'PRETTY_NAME="Fixture OS"' if path == "/etc/os-release" else "1234 0"
        with ExitStack() as stack:
            for name, value in fixtures.items():
                stack.enter_context(patch.object(agent, name, return_value=value))
            stack.enter_context(patch.object(agent, "read", side_effect=lambda path, *_args: fixture_read(path)))
            stack.enter_context(patch.object(agent, "docker_installed", return_value=True))
            stack.enter_context(patch.object(agent, "docker_containers",
                                            side_effect=RuntimeError("Docker status check failed")))
            data = agent.stats()
        self.assertTrue(data["online"])
        self.assertEqual(data["containers"], [])
        self.assertEqual(data["docker_status"], "error")
        self.assertEqual(data["error"], "Docker status check failed")

    def test_stats_keeps_healthy_and_absent_docker_collectors_green(self):
        base = {
            "memory": (16 * 2**30, 30), "storage_details": [],
            "cpu_details": ("Fixture CPU", "4C / 8T"), "gpu_details": ("Fixture GPU", 20, 2 * 2**30, 8 * 2**30),
            "io_rates": ("1 MB/s", "2 MB/s", "3 MB/s", "4 MB/s"),
            "cpu_usage": 10, "system_temperature": None, "monitored_services": [],
            "docker_containers": [],
        }
        for installed, status in ((True, "ok"), (False, "absent")):
            with self.subTest(installed=installed):
                def fixture_read(path):
                    return 'PRETTY_NAME="Fixture OS"' if path == "/etc/os-release" else "1234 0"
                with ExitStack() as stack:
                    for name, value in base.items():
                        stack.enter_context(patch.object(agent, name, return_value=value))
                    stack.enter_context(patch.object(agent, "read", side_effect=lambda path, *_args: fixture_read(path)))
                    stack.enter_context(patch.object(agent, "docker_installed", return_value=installed))
                    data = agent.stats()
                self.assertTrue(data["online"])
                self.assertEqual(data["containers"], [])
                self.assertEqual(data["docker_status"], status)
                self.assertNotIn("error", data)


class AgentCacheTests(unittest.TestCase):
    def test_cache_expires_and_caches_failures_without_old_online_data(self):
        cache = agent.StatsCache()
        with patch.object(agent, "stats", return_value={"online": True, "collectedAt": "fixture"}) as stats, patch.object(
            agent.time, "monotonic", return_value=100
        ) as clock:
            self.assertEqual(cache.get()[1], 200)
            cache.get()
            self.assertEqual(stats.call_count, 1)
            clock.return_value = 110
            stats.side_effect = RuntimeError("private fixture")
            payload, status = cache.get()
            self.assertEqual(status, 503)
            self.assertFalse(payload["online"])
            self.assertNotIn("private", payload["error"])
            cache.get()
            self.assertEqual(stats.call_count, 2)
            clock.return_value = 120
            stats.side_effect = None
            self.assertEqual(cache.get()[1], 200)

    def test_multiple_dashboard_clients_share_collection(self):
        cache = agent.StatsCache()
        results = []
        def fixture():
            time.sleep(0.05)
            return {"online": True}
        with patch.object(agent, "stats", side_effect=fixture) as stats:
            workers = [threading.Thread(target=lambda: results.append(cache.get())) for _ in range(8)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=2)
        self.assertEqual(len(results), 8)
        self.assertEqual(stats.call_count, 1)


class AgentApiTests(unittest.TestCase):
    def handler(self, path, headers=None):
        handler = object.__new__(agent.Handler)
        handler.path = path
        handler.headers = headers or {}
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.send_error = Mock()
        handler.wfile = io.BytesIO()
        return handler

    def test_stats_returns_json_with_collection_failure_status(self):
        handler = self.handler("/api/agent/stats?fixture=1")
        with patch.object(agent, "STATS_CACHE") as cache:
            cache.get.return_value = ({"online": False, "error": "Fixture unavailable"}, 503)
            handler.do_GET()
        handler.send_response.assert_called_once_with(503)
        handler.send_header.assert_any_call("Cache-Control", "no-store")
        self.assertFalse(json.loads(handler.wfile.getvalue())["online"])

    def test_unknown_routes_and_health_do_not_collect_hardware(self):
        with patch.object(agent, "STATS_CACHE") as cache:
            handler = self.handler("/api/unknown")
            handler.do_GET()
            handler.send_error.assert_called_once_with(404)
            health = self.handler("/api/health")
            health.do_GET()
            self.assertEqual(json.loads(health.wfile.getvalue()), {"ok": True})
            cache.get.assert_not_called()

    def test_token_guards_data_routes_but_not_health(self):
        with patch.object(agent, "AGENT_TOKEN", "fixture-token"), patch.object(agent, "STATS_CACHE") as cache, \
                patch.object(agent, "LIVE_SAMPLER") as sampler:
            cache.get.return_value = sampler.get.return_value = ({"online": True}, 200)
            for path in ("/api/agent/stats", "/api/agent/live"):
                for header, status in ((None, 401), ("Bearer wrong", 401), ("Bearer fixture-tokén", 401),
                                       ("fixture-token", 401), ("Bearer fixture-token", 200)):
                    with self.subTest(path=path, header=header):
                        handler = self.handler(path, {"Authorization": header} if header else None)
                        handler.do_GET()
                        handler.send_response.assert_called_once_with(status)
                        self.assertNotIn("fixture-token", handler.wfile.getvalue().decode())
                        if status == 401:
                            handler.send_header.assert_any_call("WWW-Authenticate", "Bearer")
            self.assertEqual((cache.get.call_count, sampler.get.call_count), (1, 1))
            health = self.handler("/api/health")
            health.do_GET()
            health.send_response.assert_called_once_with(200)


class LiveTelemetryTests(unittest.TestCase):
    STAT_BEFORE = "cpu  100 0 100 800 0 0 0 0 50 0\ncpu0 50 0 50 400 0 0 0 0\ncpu1 50 0 50 400 0 0 0 0\nintr 1\n"
    STAT_AFTER = "cpu  250 0 150 1000 0 0 0 0 90 0\ncpu0 150 0 100 450 0 0 0 0\ncpu1 100 0 50 550 0 0 0 0\nintr 2\n"

    def sample(self, at, stat, processes, net=(0, 0), disk=(0, 0)):
        return {"at": at, "cpu": agent.parse_proc_stat(stat), "processes": processes, "net": net, "disk": disk}

    def test_cpu_counters_ignore_guest_time_and_report_each_core(self):
        counters = agent.parse_proc_stat(self.STAT_BEFORE)
        self.assertEqual(counters["cpu"], (1000, 800))
        self.assertEqual(sorted(counters), ["cpu", "cpu0", "cpu1"])
        self.assertEqual(agent.busy_percent(counters["cpu"], agent.parse_proc_stat(self.STAT_AFTER)["cpu"]), 50)

    def test_live_payload_reports_rates_cores_and_busiest_processes(self):
        before = self.sample(10, self.STAT_BEFORE, {1: (b"init", 10, 100), 7: (b"game server", 100, 1000), 9: (b"old", 5, 1)},
                             net=(1000, 2000), disk=(0, 4096))
        after = self.sample(12, self.STAT_AFTER, {1: (b"init", 15, 100), 7: (b"game server", 250, 1000), 9: (b"reused", 50, 1)},
                            net=(5000, 2000), disk=(0, 8192))
        meminfo = {"MemTotal": 1000 * 4096, "MemAvailable": 250 * 4096, "SwapTotal": 100, "SwapFree": 75}
        with patch.object(agent, "meminfo", return_value=meminfo), \
                patch.object(agent, "gpu_metrics", return_value=(12, 1, 4)), \
                patch.object(agent, "system_temperature", return_value=55), \
                patch.object(agent, "load_average", return_value=[1.0, 0.5, 0.25]), \
                patch.object(agent.os, "sysconf", return_value=4096):
            live = agent.live_payload(before, after)
        self.assertEqual((live["cpu"], live["cores"]), (50, [75, 25]))
        self.assertEqual((live["memory"], live["swap"], live["gpu"], live["gpu_vram"]), (75, 25, 12, 25))
        self.assertEqual((live["net_rx"], live["net_tx"], live["disk_write"]), (2000, 0, 2048))
        # The reused PID is a new process, so only processes seen in both samples rank.
        self.assertEqual([(p["name"], p["cpu"], p["memory"]) for p in live["processes"]],
                         [("game server", 37.5, 100.0), ("init", 1.2, 10.0)])

    def test_sampler_primes_a_baseline_then_reuses_rounds_within_its_ttl(self):
        clock = Mock(return_value=100.0)
        samples = [self.sample(100, self.STAT_BEFORE, {}), self.sample(100.25, self.STAT_AFTER, {}),
                   self.sample(101.5, self.STAT_AFTER, {})]
        sampler = agent.LiveSampler(sample=Mock(side_effect=samples), clock=clock, sleep=Mock())
        with patch.object(agent, "live_payload", side_effect=lambda before, after: {"pair": (before["at"], after["at"])}):
            self.assertEqual(sampler.get(), ({"pair": (100, 100.25)}, 200))
            clock.return_value = 100.5
            self.assertEqual(sampler.get(), ({"pair": (100, 100.25)}, 200))
            clock.return_value = 101.5
            self.assertEqual(sampler.get(), ({"pair": (100.25, 101.5)}, 200))
        sampler._sleep.assert_called_once()

    def test_sampler_failure_is_a_generic_503(self):
        sampler = agent.LiveSampler(sample=Mock(side_effect=RuntimeError("private fixture")), clock=Mock(return_value=1))
        payload, status = sampler.get()
        self.assertEqual(status, 503)
        self.assertNotIn("private", json.dumps(payload))

    def test_live_route_serves_the_sampler(self):
        handler = AgentApiTests.handler(None, "/api/agent/live")
        with patch.object(agent, "LIVE_SAMPLER") as sampler, patch.object(agent, "STATS_CACHE") as cache:
            sampler.get.return_value = ({"online": True, "cpu": 5}, 200)
            handler.do_GET()
        cache.get.assert_not_called()
        self.assertEqual(json.loads(handler.wfile.getvalue())["cpu"], 5)

    def test_process_share_never_exceeds_the_whole_machine(self):
        ranked = agent.top_processes({1: (b"busy", 0, 0)}, {1: (b"busy", 105, 0)}, 100, 0, 4096)
        self.assertEqual(ranked[0]["cpu"], 100.0)

    def test_processes_are_sampled_as_bytes_and_only_ranked_names_are_decoded(self):
        # utime and stime are stat fields 14 and 15, rss is field 24.
        tail = b" S " + b" ".join(str(n).encode() for n in range(1, 30)) + b"\n"
        stats = {"/proc/42/stat": b"42 (we(ird) n\xffme)" + tail, "/proc/7/stat": b"7 (short"}
        with patch.object(agent.os, "listdir", return_value=["42", "7", "self"]), \
                patch.object(agent, "open", side_effect=lambda path, _mode: mock_open(read_data=stats[path])(),
                             create=True):
            processes = agent.sample_processes()
        self.assertEqual(processes, {42: (b"we(ird) n\xffme", 11 + 12, 21)})
        ranked = agent.top_processes({42: (b"we(ird) n\xffme", 0, 21)}, processes, 100, 0, 4096)
        self.assertEqual(ranked[0]["name"], "we(ird) n\ufffdme")
