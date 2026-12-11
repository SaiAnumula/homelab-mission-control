from tests import safety  # noqa: F401; deny live I/O in targeted test runs

import hashlib
import io
import json
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from agent import telemetry_agent as agent


class StatsCompositionTests(unittest.TestCase):
    def test_stats_maps_fixture_collectors_and_missing_storage(self):
        fixtures = {
            "memory": (16 * 2**30, 30), "storage_details": [],
            "cpu_details": ("Fixture CPU", "4C / 8T"), "gpu_details": ("Fixture GPU", 20),
            "gpu_vram": (2 * 2**30, 8 * 2**30), "io_rates": ("1 MB/s", "2 MB/s", "3 MB/s", "4 MB/s"),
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
            "cpu_details": ("Fixture CPU", "4C / 8T"), "gpu_details": ("Fixture GPU", 20),
            "gpu_vram": (2 * 2**30, 8 * 2**30), "io_rates": ("1 MB/s", "2 MB/s", "3 MB/s", "4 MB/s"),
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
            "cpu_details": ("Fixture CPU", "4C / 8T"), "gpu_details": ("Fixture GPU", 20),
            "gpu_vram": (2 * 2**30, 8 * 2**30), "io_rates": ("1 MB/s", "2 MB/s", "3 MB/s", "4 MB/s"),
            "cpu_usage": 10, "system_temperature": None, "monitored_services": [],
        }
        def fixture_read(path):
            return 'PRETTY_NAME="Fixture OS"' if path == "/etc/os-release" else "1234 0"
        with ExitStack() as stack:
            for name, value in fixtures.items():
                stack.enter_context(patch.object(agent, name, return_value=value))
            stack.enter_context(patch.object(agent, "read", side_effect=lambda path, *_args: fixture_read(path)))
            stack.enter_context(patch.object(agent.shutil, "which", return_value="/usr/bin/docker"))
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
            "cpu_details": ("Fixture CPU", "4C / 8T"), "gpu_details": ("Fixture GPU", 20),
            "gpu_vram": (2 * 2**30, 8 * 2**30), "io_rates": ("1 MB/s", "2 MB/s", "3 MB/s", "4 MB/s"),
            "cpu_usage": 10, "system_temperature": None, "monitored_services": [],
            "docker_containers": [],
        }
        for which, status in (("/usr/bin/docker", "ok"), (None, "absent")):
            with self.subTest(which=which):
                def fixture_read(path):
                    return 'PRETTY_NAME="Fixture OS"' if path == "/etc/os-release" else "1234 0"
                with ExitStack() as stack:
                    for name, value in base.items():
                        stack.enter_context(patch.object(agent, name, return_value=value))
                    stack.enter_context(patch.object(agent, "read", side_effect=lambda path, *_args: fixture_read(path)))
                    stack.enter_context(patch.object(agent.shutil, "which", return_value=which))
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
    def handler(self, path):
        handler = object.__new__(agent.Handler)
        handler.path = path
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
