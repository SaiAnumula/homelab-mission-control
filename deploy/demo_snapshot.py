#!/usr/bin/env python3
"""Write the server's demo payloads to a JSON file for the static demo build."""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    from deploy import dashboard_server as server
except ImportError:
    import dashboard_server as server

# Two minutes of one-second readings, one full graph; the static demo replays them in a loop.
LIVE_FRAMES = 120
# Fixed reference epoch; the browser shifts all snapshot timestamps to the visitor's clock.
BASE_TIME = 1_700_000_000
INCIDENT_START_OFFSET = 5400
INCIDENT_DURATION = 180
INCIDENT_END_OFFSET = INCIDENT_START_OFFSET - INCIDENT_DURATION


def _iso(epoch_seconds):
    return datetime.fromtimestamp(epoch_seconds, timezone.utc).isoformat()


def _demo_device(device, server_index):
    stats = server.demo_stats(device)
    if device.get("type") == "server":
        if server_index == 0:
            stats["containers"] = [
                {"name": "jellyfin", "state": "running", "status": "Up 16 days (healthy)", "health": "healthy"},
                {"name": "immich-server", "state": "running", "status": "Up 16 days (healthy)", "health": "healthy"},
                {"name": "redis", "state": "running", "status": "Up 16 days", "health": None},
            ]
        else:
            stats["services"] = [
                {"id": "palworld.service", "name": "palworld", "state": "active", "detail": "active (running)"},
            ]
    result = server.device_result(device, stats)
    result["checkedAt"] = _iso(BASE_TIME)
    if device.get("type") == "server" and server_index == 0:
        result["availability"] = {"percent": 99.8, "lastDownAt": _iso(BASE_TIME - INCIDENT_START_OFFSET)}
    else:
        result["availability"] = {"percent": 100.0, "lastDownAt": None}
    return result


def demo_monitor(devices, now=BASE_TIME):
    """Build a schemaVersion 1 external monitor snapshot for the configured demo devices."""
    incident_host = next((device["id"] for device in devices if device.get("type") == "server"), None)
    if incident_host is None and devices:
        incident_host = devices[0]["id"]

    hosts = {}
    server_index = 0
    for device in devices:
        device_id = device["id"]
        if device.get("type") == "server":
            checks = {"agent": 200, "media": 200, "photos": 200} if server_index == 0 else {"agent": 200, "game": 200}
            server_index += 1
        else:
            checks = {"agent": 200}
        if device_id == incident_host:
            uptime = {
                "upSeconds": 86400 - INCIDENT_DURATION,
                "downSeconds": INCIDENT_DURATION,
                "observedSeconds": 86400,
                "percent": round(100 * (86400 - INCIDENT_DURATION) / 86400, 2),
            }
        else:
            uptime = {"upSeconds": 86400, "downSeconds": 0, "observedSeconds": 86400, "percent": 100.0}
        hosts[device_id] = {
            "status": "up",
            "reachable": True,
            "expectedOffline": False,
            "checks": checks,
            "uptime": uptime,
        }

    incidents = []
    if incident_host is not None:
        started_at = now - INCIDENT_START_OFFSET
        ended_at = now - INCIDENT_END_OFFSET
        incidents.append({
            "id": "inc-demo-1",
            "hostId": incident_host,
            "startedAt": started_at,
            "endedAt": ended_at,
            "transitions": [
                {"at": started_at, "kind": "service_degradation", "downServices": ["media"], "recoveredServices": []},
                {"at": ended_at, "kind": "recovered", "downServices": [], "recoveredServices": ["media"]},
            ],
        })

    return {
        "schemaVersion": 1,
        "windowSeconds": 86400,
        "health": {
            "lastCompletedAt": now - 15,
            "intervalSeconds": 60,
            "staleAfterSeconds": 180,
            "stale": False,
            "watchdogConfigured": True,
            "lastWatchdogSuccessAt": now - 15,
            "discordConfigured": True,
            "lastDiscordSuccessAt": now - INCIDENT_END_OFFSET if incidents else None,
            "pendingNotifications": 0,
            "droppedNotifications": 0,
        },
        "hosts": hosts,
        "incidents": incidents,
    }


def snapshot(devices):
    server_index = 0
    demo_devices = []
    for device in devices:
        demo_devices.append(_demo_device(device, server_index))
        if device.get("type") == "server":
            server_index += 1
    return {
        "generatedAt": BASE_TIME,
        "devices": demo_devices,
        "live": [{device["id"]: server.demo_live(device, now=lambda second=second: float(second)) for device in devices}
                 for second in range(LIVE_FRAMES)],
        "monitor": demo_monitor(devices, now=BASE_TIME),
    }


if __name__ == "__main__":
    source, target = map(Path, sys.argv[1:3])
    devices = server.validate_devices(json.loads(source.read_text()))
    target.write_text(json.dumps(snapshot(devices)))
