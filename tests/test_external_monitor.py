from tests import safety  # noqa: F401

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import URLError

from deploy import dashboard_server, external_monitor as monitor


class ExternalMonitorTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.path = root / "state.json"
        self.config_path = root / "config.json"
        self.config_path.write_text(json.dumps({"hosts": [
            {"id": "home", "agentHealthUrl": "http://home.example/api/health",
             "services": {"photos": "https://home.example/photos", "dashboard": "https://home.example/health"}},
            {"id": "peer", "agentHealthUrl": "http://peer.example/api/health"},
        ]}))
        self.config = monitor.load_config(self.config_path)
        self.state = monitor.load_state(self.path)
        self.now = int(datetime(2026, 1, 1, 22, 0, tzinfo=timezone.utc).timestamp())

    def step(self, *, agent=200, photos=200, dashboard=200, peer=200, seconds=60, resumed=True):
        self.now += seconds
        monitor.record_round(self.state, self.config, {
            "home": {"agent": agent, "photos": photos, "dashboard": dashboard},
            "peer": {"agent": peer},
        }, self.now, resumed=resumed, discord=True, watchdog=True)
        return self.state["report"]

    def test_whole_host_is_one_alert_then_partial_and_full_recovery(self):
        self.step()
        self.step(agent=None, photos=None, dashboard=None)
        started = self.now
        report = self.step(agent=None, photos=None, dashboard=None)
        self.assertEqual(len(self.state["outbox"]), 1)
        incident, = report["incidents"]
        self.assertEqual(incident["startedAt"], started)
        phase, = incident["transitions"]
        self.assertEqual(phase["kind"], "host_unreachable")
        self.assertEqual(phase["downServices"], ["agent", "dashboard", "photos"])
        self.assertIn("1/1", self.state["outbox"][0]["embeds"][0]["description"])
        self.step(agent=None, photos=None, dashboard=None)
        self.step(photos=503)
        report = self.step(photos=503)
        partial = report["incidents"][0]["transitions"][-1]
        self.assertEqual(partial["recoveredServices"], ["agent", "dashboard"])
        self.assertEqual(partial["downServices"], ["photos"])
        self.assertEqual(partial["hostDowntimeSeconds"], 240)
        self.step()
        report = self.step()
        self.assertEqual(report["incidents"][0]["endedAt"], self.now)
        self.assertEqual(report["incidents"][0]["id"], incident["id"])
        self.assertEqual(report["incidents"][0]["transitions"][-1]["recoveredServices"], ["photos"])
        self.assertEqual(report["hosts"]["home"]["uptime"], {
            "upSeconds": 240, "downSeconds": 180, "observedSeconds": 420, "percent": 57.14,
        })
        self.assertEqual(len(self.state["outbox"]), 3)

    def test_shared_outage_and_staggered_recovery_are_grouped_across_restart(self):
        self.step(agent=None, photos=None, dashboard=None, peer=None)
        report = self.step(agent=None, photos=None, dashboard=None, peer=None)
        self.assertEqual(len(report["incidents"]), 2)
        alert, = self.state["outbox"]
        self.assertEqual(alert["embeds"][0]["title"], "Monitor-side or shared network outage")
        self.assertEqual(alert["embeds"][0]["timestamp"], "2026-01-01T22:02:00Z")
        self.step(photos=503, peer=None)
        self.step(photos=503, peer=None)
        self.assertEqual(len(self.state["outbox"]), 1)
        monitor.save_state(self.path, self.state)
        self.state = monitor.load_state(self.path)
        self.step(photos=503, resumed=False)
        self.assertEqual(len(self.state["outbox"]), 1)
        self.step(photos=503)
        self.assertEqual(len(self.state["outbox"]), 2)
        recovery = self.state["outbox"][-1]["embeds"][0]
        self.assertEqual(recovery["title"], "Shared outage recovery")
        self.assertIn("Reachable again: home, peer", recovery["description"])
        self.assertIn("Still degraded: home (photos)", recovery["description"])
        self.step(photos=503)
        self.assertEqual(len(self.state["outbox"]), 2)

    def test_confirmed_incident_stays_open_through_flapping(self):
        self.step(dashboard=503)
        self.step(dashboard=503)
        for _ in range(3):
            self.step()
            self.step(dashboard=503)
            self.step(dashboard=503)
        report = self.step()
        self.assertEqual(len(self.state["outbox"]), 1)
        self.assertIsNone(report["incidents"][0]["endedAt"])
        report = self.step()
        incident, = report["incidents"]
        self.assertEqual(incident["endedAt"], self.now)
        self.assertEqual(len(self.state["outbox"]), 2)

    def test_corrupt_state_returns_configuration_exit(self):
        base = {
            "schemaVersion": 1, "hosts": {}, "history": [], "outbox": [],
            "dropped": 0, "retryAt": 0, "watchdogAt": None, "discordAt": None,
        }
        host = {"spans": [], "pending": {}, "incident": None, "scheduled": False}
        malformed = [
            '{',
            '{"schemaVersion": 2}',
            '{"schemaVersion": 1}',
            json.dumps({**base, "report": None}),
            json.dumps({**base, "report": {"health": None}}),
            json.dumps({**base, "report": {"health": {"lastCompletedAt": "bad"}}}),
            json.dumps({**base, "dropped": -1}),
            json.dumps({**base, "retryAt": "soon"}),
            json.dumps({**base, "retryAt": 10**400}),
            '{"schemaVersion": 1, "hosts": {}, "history": [], "outbox": [{"x": NaN}], "dropped": 0, "retryAt": 0, "watchdogAt": null, "discordAt": null}',
            json.dumps({**base, "sharedOutage": {"hosts": ["home"]}}),
            json.dumps({**base, "history": [{"id": "x"}]}),
            json.dumps({**base, "hosts": {"home": {**host, "scheduled": "no"}}}),
            json.dumps({**base, "hosts": {"home": {**host, "spans": [[]]}}}),
            json.dumps({**base, "hosts": {"home": {**host, "spans": [[1, 2, "up"]]}}}),
            json.dumps({**base, "hosts": {"home": {**host, "pending": {"agent": [1]}}}}),
            json.dumps({**base, "hosts": {"home": {**host, "passing": None}}}),
            json.dumps({**base, "hosts": {"home": {**host, "incident": {"id": "1", "hostId": "home", "startedAt": 1, "endedAt": None}}}}),
            json.dumps({**base, "hosts": {"home": {**host, "incident": {
                "id": "1", "hostId": "home", "startedAt": 1, "endedAt": None,
                "transitions": [{"at": 1, "kind": [], "downServices": [], "recoveredServices": []}],
            }}}}),
            json.dumps({**base, "hosts": {"home": {**host, "incident": {
                "id": "1", "hostId": "home", "startedAt": 1, "endedAt": None,
                "transitions": [{"at": 1, "kind": "host_unreachable", "downServices": [], "recoveredServices": []}],
            }}}}),
        ]
        for body in malformed:
            with self.subTest(body=body):
                self.path.write_text(body)
                with patch.dict(os.environ, {
                    "MISSION_CONTROL_MONITOR_CONFIG": str(self.config_path),
                    "MISSION_CONTROL_MONITOR_STATE": str(self.path),
                }, clear=True), self.assertLogs(monitor.LOG, level="ERROR"):
                    self.assertEqual(monitor.main(), 78)
                self.assertEqual(self.path.read_text(), body)

    def test_dashboard_only_failure_agent_http_error_and_flapping(self):
        self.step(dashboard=503)
        self.step()
        self.step(dashboard=503)
        self.assertEqual(self.state["outbox"], [])
        report = self.step(dashboard=503)
        self.assertEqual(report["hosts"]["home"]["status"], "degraded")
        self.assertEqual(report["incidents"][0]["transitions"][-1]["downServices"], ["dashboard"])
        report = self.step(agent=500, dashboard=None, photos=None)
        self.assertTrue(report["hosts"]["home"]["reachable"])
        report = self.step(agent=500, dashboard=None, photos=None)
        self.assertEqual(report["incidents"][0]["transitions"][-1]["kind"], "service_degradation")
        self.assertEqual(len(self.state["outbox"]), 2)

    def test_grace_and_consecutive_failures_both_gate_alerting(self):
        self.config["graceSeconds"] = 150
        for count in range(3):
            with self.subTest(count=count):
                self.step(dashboard=503)
                self.assertFalse(self.state["outbox"])
        self.step(dashboard=503)
        self.assertEqual(len(self.state["outbox"]), 1)

    def test_slow_rounds_count_as_consecutive_but_long_gaps_do_not(self):
        self.config.update(intervalSeconds=15, timeoutSeconds=15)
        self.step(dashboard=503)
        self.step(dashboard=503, seconds=3600)
        self.assertEqual(self.state["outbox"], [])
        self.step(dashboard=503, seconds=45)
        self.assertEqual(len(self.state["outbox"]), 1)

    def test_removed_service_is_not_reported_as_recovered(self):
        self.step(dashboard=503)
        self.step(dashboard=503)
        self.now += 60
        monitor.record_round(self.state, self.config, {
            "home": {"agent": 200, "photos": 200}, "peer": {"agent": 200},
        }, self.now, resumed=False, discord=True, watchdog=True)
        incident, = self.state["report"]["incidents"]
        self.assertEqual(incident["endedAt"], self.now)
        self.assertEqual(incident["transitions"][-1], {
            "kind": "monitoring_removed", "at": self.now, "downServices": [],
            "recoveredServices": [], "removedServices": ["dashboard"],
        })

    def test_offline_window_wraps_and_optional_host_never_alerts(self):
        self.config["hosts"]["home"]["hours"] = "23:00-07:00"
        self.config["hosts"]["peer"]["optional"] = True
        self.now += 59 * 60
        self.step(agent=None, photos=None, dashboard=None, peer=None, seconds=0)
        report = self.step(agent=None, photos=None, dashboard=None, peer=None)
        self.assertEqual(report["hosts"]["home"]["status"], "expected_offline")
        self.assertEqual(report["hosts"]["peer"]["status"], "expected_offline")
        self.assertEqual(report["hosts"]["home"]["uptime"]["observedSeconds"], 0)
        self.now += 8 * 3600 - 60
        self.step(agent=None, photos=None, dashboard=None, peer=None)
        self.assertEqual(self.state["outbox"], [])
        self.step(agent=None, photos=None, dashboard=None, peer=None)
        self.assertEqual(len(self.state["outbox"]), 1)
        self.assertIn("No other hosts were expected online", self.state["outbox"][0]["embeds"][0]["description"])

    def test_open_incident_survives_restart_without_double_alert_or_gap_uptime(self):
        self.step()
        self.step(dashboard=None)
        first = self.step(dashboard=None)
        monitor.save_state(self.path, self.state)
        self.state = monitor.load_state(self.path)
        second = self.step(dashboard=None, seconds=3600, resumed=False)
        self.assertEqual(first["incidents"], second["incidents"])
        self.assertEqual(first["hosts"]["home"]["uptime"], second["hosts"]["home"]["uptime"])
        self.assertEqual(len(self.state["outbox"]), 1)
        self.step()
        third = self.step()
        self.assertIsNotNone(third["incidents"][0]["endedAt"])

    def test_watchdog_and_discord_retry_after_restart(self):
        self.step(dashboard=503)
        self.step(dashboard=503)
        webhook = monitor.webhook_url("https://discord.example/hook?thread_id=7&wait=false")
        watchdog = "https://hc-ping.com/fixture"
        sender = Mock(side_effect=[(200, {}, b"OK"), (429, {"Retry-After": "120"}, b"")])

        def save():
            monitor.save_state(self.path, self.state)

        with self.assertLogs(monitor.LOG, level="WARNING") as logs:
            monitor.deliver(self.state, save, self.config, self.now, webhook, watchdog, sender)
        self.assertNotIn(watchdog, str(logs.output))
        ping, post = sender.call_args_list
        self.assertEqual(ping.args[0], watchdog)
        self.assertEqual(post.args[0].full_url, "https://discord.example/hook?thread_id=7&wait=true")
        self.assertRegex(post.args[0].get_header("User-agent"), r"^DiscordBot \(https://\S+, \S+\)$")
        sent = json.loads(post.args[0].data)
        self.assertEqual(sent["allowed_mentions"], {"parse": []})
        self.assertEqual(sent["embeds"][0]["timestamp"], "2026-01-01T22:02:00Z")
        self.state = monitor.load_state(self.path)
        self.assertEqual(self.state["watchdogAt"], self.now)
        sender.reset_mock(side_effect=True)
        sender.return_value = (200, {}, b"OK")
        monitor.deliver(self.state, save, self.config, self.now + 60, webhook, watchdog, sender)
        sender.assert_called_once_with(watchdog, 4, read_body=True)
        sender.reset_mock()
        monitor.deliver(self.state, save, self.config, self.now + 120, webhook, watchdog, sender)
        self.assertEqual(sender.call_count, 2)
        self.assertEqual(monitor.load_state(self.path)["outbox"], [])

    def test_failed_persist_does_not_ping_watchdog(self):
        with patch.object(monitor, "probe_endpoints", return_value={
            "home": {"agent": None, "photos": None, "dashboard": None}, "peer": {"agent": None},
        }), patch.object(monitor, "save_state", side_effect=OSError), patch.object(monitor, "deliver") as deliver:
            with self.assertRaises(OSError):
                monitor.run_round(self.state, self.path, self.config, None, "https://watchdog.example", False)
        deliver.assert_not_called()

    def test_http_error_is_reachable_but_transport_error_is_not(self):
        opener = Mock()
        opener.open.side_effect = [monitor.urllib.error.HTTPError("https://node.example", 503, "", {}, None),
                                   URLError(TimeoutError())]
        with patch.object(monitor.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(monitor.request_status("https://node.example", 1)[0], 503)
            self.assertIsNone(monitor.request_status("https://node.example", 1)[0])

    def test_rejects_token_in_url_authority(self):
        for url in ("https://token@node.example/health", "http://@node.example/health", "file:///tmp/x"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                monitor.checked_url(url, ("http", "https"))

    def test_shared_outage_partial_recovery_reports_remaining_host(self):
        self.step(agent=None, photos=None, dashboard=None, peer=None)
        self.step(agent=None, photos=None, dashboard=None, peer=None)
        self.assertEqual(len(self.state["outbox"]), 1)
        # peer recovers while home stays unreachable: wait 1 stagger round, then emit partial recovery
        self.step(agent=None, photos=None, dashboard=None, peer=200)
        self.step(agent=None, photos=None, dashboard=None, peer=200)
        self.assertEqual(len(self.state["outbox"]), 1)
        self.step(agent=None, photos=None, dashboard=None, peer=200)
        self.assertEqual(len(self.state["outbox"]), 2)
        embed = self.state["outbox"][1]["embeds"][0]
        self.assertEqual(embed["title"], "Shared outage partial recovery")
        self.assertIn("Reachable again: peer", embed["description"])
        self.assertIn("Still unreachable: home", embed["description"])
        self.assertIsNone(self.state["sharedOutage"])
        # Once home later recovers, it reports individually
        self.step()
        self.step()
        self.assertEqual(len(self.state["outbox"]), 3)
        self.assertEqual(self.state["outbox"][2]["embeds"][0]["title"], "home | Host reachable again")

    def test_host_still_down_after_offline_hours_alerts_once_after_shared_outage(self):
        self.config["hosts"]["home"]["hours"] = "22:03-07:00"
        down = {"agent": None, "photos": None, "dashboard": None}
        self.step(**down, peer=None)
        report = self.step(**down, peer=None)
        original = next(incident for incident in report["incidents"] if incident["hostId"] == "home")
        self.step(**down)
        self.step(**down)
        self.assertEqual([m["embeds"][0]["title"] for m in self.state["outbox"]],
                         ["Monitor-side or shared network outage", "Shared outage recovery"])
        monitor.save_state(self.path, self.state)
        self.state = monitor.load_state(self.path)
        self.step(**down, seconds=9 * 3600)
        self.assertEqual(len(self.state["outbox"]), 2)
        for _ in range(3):
            report = self.step(**down)
        self.assertEqual(len(self.state["outbox"]), 3)
        embed = self.state["outbox"][-1]["embeds"][0]
        self.assertEqual(embed["title"], "home | Host unreachable")
        with self.subTest(field="timestamp"):
            self.assertEqual(embed["timestamp"], "2026-01-02T07:05:00Z")
        with self.subTest(field="incident elapsed"):
            self.assertIn("Incident elapsed: 32640s", embed["description"].splitlines())
        with self.subTest(field="host unreachable duration"):
            self.assertIn("Host unreachable for: 32640s", embed["description"].splitlines())
        self.assertEqual(embed["footer"]["text"], f"Incident {original['id']}")
        self.assertIn(original, report["incidents"])
        # The next offline window must not repeat an alert that was already sent.
        report = self.step(**down, seconds=16 * 3600)
        self.assertEqual(report["hosts"]["home"]["status"], "expected_offline")
        self.step(**down, seconds=9 * 3600)
        self.step(**down)
        self.assertEqual(len(self.state["outbox"]), 3)

    def test_dashboard_contract_filters_internal_state_and_reports_staleness(self):
        self.step()
        handler = object.__new__(dashboard_server.Handler)
        handler.path = "/api/monitor"
        handler.send_json = Mock()
        with patch.dict(os.environ, {"MISSION_CONTROL_MONITOR_STATE": str(self.path)}):
            handler.do_GET()
            handler.send_json.assert_called_once_with({"error": "External monitoring data unavailable"}, status=503)
            handler.send_json.reset_mock()
            monitor.save_state(self.path, self.state)
            with patch.object(dashboard_server.time, "time", return_value=self.now + 121):
                handler.do_GET()
        report, = handler.send_json.call_args.args
        self.assertEqual(set(report), {"schemaVersion", "windowSeconds", "hosts", "health", "incidents"})
        self.assertTrue(report["health"]["stale"])
        self.assertNotIn("outbox", report)
        self.assertNotIn("example", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
