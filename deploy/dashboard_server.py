#!/usr/bin/env python3
"""Static Mission Control host and remote telemetry aggregator."""

import ipaddress
import json
import logging
import math
import os
import random
import re
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
DEVICES = Path(os.environ.get("MISSION_CONTROL_DEVICES", ROOT / "devices.json"))
DIST = Path(os.environ.get("MISSION_CONTROL_DIST", ROOT / "dist"))
UPTIME_HISTORY = DEVICES.with_name("uptime-history.json")
MAX_FETCH_WORKERS = 8
AGENT_TOKEN = os.environ.get("MISSION_CONTROL_AGENT_TOKEN", "").strip()
AGENT_AUTH_ERROR = "Agent rejected the request; check MISSION_CONTROL_AGENT_TOKEN"
LOGGER = logging.getLogger(__name__)
def resolve_disk_thresholds(warn_raw=None, crit_raw=None, default_warn=80.0, default_crit=90.0):
    """Parse disk pressure ceilings, falling back safely on malformed or inverted overrides."""
    def _parse(raw, fallback):
        if raw is None or str(raw).strip() == "":
            return fallback
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return None
        return val if math.isfinite(val) and 0 < val <= 100 else None

    warn = _parse(warn_raw, default_warn)
    crit = _parse(crit_raw, default_crit)
    if warn is None or crit is None or warn >= crit:
        return default_warn, default_crit
    return warn, crit


# Disk pressure ceilings mirror the agent's policy so older agents that only
# report a usage number still get threshold semantics server-side.
DISK_WARNING_PCT, DISK_CRITICAL_PCT = resolve_disk_thresholds(
    os.environ.get("MISSION_CONTROL_DISK_WARNING_PCT"),
    os.environ.get("MISSION_CONTROL_DISK_CRITICAL_PCT"),
)


HEALTHY_CHECK_SECONDS = 10
# Failing devices retry quickly at first, then settle at a fixed slower rate.
FAST_RETRY_SECONDS = 1
FAST_RETRY_WINDOW_SECONDS = 10
SLOW_RETRY_SECONDS = 15
DOWN_AFTER_SECONDS = 10
# Picks up devices.json edits without a restart; browser reads also resync.
DEVICE_RELOAD_SECONDS = 30
HISTORY_SAVE_SECONDS = 60
MAX_REJECTED_HISTORIES = 5
MAX_RESPONSE_BYTES = 1024 * 1024
PUBLIC_DEVICE_FIELDS = ("id", "name", "label", "type", "accent")
# Minimum spacing between the starts of live fetches to one device; below the
# browser's one-second poll so every poll starts a fresh fetch.
LIVE_MIN_SPACING_SECONDS = 0.5
LIVE_TIMEOUT_SECONDS = 1.5
# Failed devices sit out a few rounds; agents without /api/agent/live sit out longer.
LIVE_RETRY_SECONDS = 5
LIVE_UNSUPPORTED_RETRY_SECONDS = 60
LIVE_KEEP_SECONDS = 5
MAX_LIVE_CORES = 1024
MAX_LIVE_PROCESSES = 16
LIVE_NUMBER_FIELDS = ("cpu", "memory", "memory_used", "memory_total", "swap", "gpu", "gpu_vram",
                      "temperature", "net_rx", "net_tx", "disk_read", "disk_write")
TELEMETRY_FIELDS = ("online", "os", "uptime", "specs", "usage", "drives", "containers", "services", "btrfs", "error", "docker_status", "collectedAt", "agent_hash")


class ConfigurationError(ValueError):
    """An invalid device configuration must be visible, not an empty dashboard."""


def public_device(device):
    return {key: device[key] for key in PUBLIC_DEVICE_FIELDS if key in device}


def failed_device(device, error):
    return {**public_device(device), "online": False, "status": "down", "error": str(error),
            "checkedAt": datetime.now(timezone.utc).isoformat(), "usage": {}, "specs": {}}


# Devices are validated on every API request, so each bad window is logged once.
_logged_offline_hours = set()
OFFLINE_HOURS = re.compile(r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)")


def parse_offline_hours(value):
    """Return an "HH:MM-HH:MM" window as (start, end) minutes after midnight, or None."""
    match = OFFLINE_HOURS.fullmatch(value) if isinstance(value, str) else None
    if not match:
        return None
    start_h, start_m, end_h, end_m = map(int, match.groups())
    start, end = start_h * 60 + start_m, end_h * 60 + end_m
    return (start, end) if start != end else None


def expected_offline(value, moment):
    """Whether a naive local time falls in the window; a window may wrap past midnight."""
    window = parse_offline_hours(value)
    if window is None:
        return False
    start, end = window
    minute = moment.hour * 60 + moment.minute
    return start <= minute < end if start < end else minute >= start or minute < end


def validate_devices(data):
    if not isinstance(data, list) or len(data) > 64:
        raise ConfigurationError("Device configuration must be a JSON array of at most 64 devices")
    seen = set()
    for index, device in enumerate(data):
        if not isinstance(device, dict):
            raise ConfigurationError(f"Device {index + 1} must be an object")
        for key in ("id", "name"):
            if not isinstance(device.get(key), str) or not device[key].strip():
                raise ConfigurationError(f"Device {index + 1} needs a nonempty {key}")
        if device["id"] in seen:
            raise ConfigurationError(f"Device {index + 1} has a duplicate id")
        seen.add(device["id"])
        for key in ("label", "type", "accent", "endpoint"):
            if key in device and not isinstance(device[key], str):
                raise ConfigurationError(f"Device {index + 1} {key} must be a string")
        endpoint = device.get("endpoint", "").strip()
        if endpoint not in ("", "local", "demo"):
            try:
                parsed = urlsplit(endpoint)
                port = parsed.port
                valid = (parsed.scheme in ("http", "https") and parsed.hostname
                         and not parsed.username and not parsed.password
                         and not parsed.query and not parsed.fragment
                         and (port is None or port > 0))
            except ValueError:
                valid = False
            if not valid:
                raise ConfigurationError(f"Device {index + 1} needs an HTTP(S) endpoint without credentials")
        if "offlineHours" in device and parse_offline_hours(device["offlineHours"]) is None:
            bad = (device["id"], repr(device["offlineHours"]))
            if bad not in _logged_offline_hours:
                _logged_offline_hours.add(bad)
                LOGGER.warning("Ignoring device %r offlineHours; expected HH:MM-HH:MM", device["id"])
            del device["offlineHours"]
    return data


def validate_stats(stats):
    if not isinstance(stats, dict) or not isinstance(stats.get("online"), bool):
        raise ValueError("Invalid telemetry: expected an object with boolean online")
    for key in ("specs", "usage"):
        if key in stats and not isinstance(stats[key], dict):
            raise ValueError(f"Invalid telemetry: {key} must be an object")
    for key in ("drives", "containers", "services"):
        if key in stats and (not isinstance(stats[key], list)
                             or any(not isinstance(item, dict) for item in stats[key])):
            raise ValueError(f"Invalid telemetry: {key} must be an array of objects")
    for key in ("os", "error", "collectedAt", "docker_status"):
        if key in stats and not isinstance(stats[key], str):
            raise ValueError(f"Invalid telemetry: {key} must be a string")
    if stats.get("agent_hash") is not None and not isinstance(stats["agent_hash"], str):
        raise ValueError("Invalid telemetry: agent_hash must be a string or null")
    if "uptime" in stats and (isinstance(stats["uptime"], bool)
                             or not isinstance(stats["uptime"], (float, int))
                             or not math.isfinite(stats["uptime"])):
        raise ValueError("Invalid telemetry: uptime must be numeric")
    for key, value in stats.get("specs", {}).items():
        if value is not None and not isinstance(value, str):
            raise ValueError(f"Invalid telemetry: specs.{key} must be a string or null")
    for key, value in stats.get("usage", {}).items():
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float, str))
                                  or isinstance(value, (int, float)) and not math.isfinite(value)):
            raise ValueError(f"Invalid telemetry: usage.{key} must be a finite number, string or null")
    string_fields = {
        "drives": ("name", "device", "model", "capacity", "mount", "health", "usage_status"),
        "containers": ("name", "state", "status", "health"),
        "services": ("id", "name", "state", "detail"),
    }
    for collection, fields in string_fields.items():
        for item in stats.get(collection, []):
            if collection in ("services", "containers") and any(
                not isinstance(item.get(key), str) for key in ("name", "state")
            ):
                raise ValueError(f"Invalid telemetry: {collection} entries need string name and state")
            for key in fields:
                if key in item and item[key] is not None and not isinstance(item[key], str):
                    raise ValueError(f"Invalid telemetry: {collection}.{key} must be a string or null")
    btrfs = stats.get("btrfs")
    if btrfs is not None:
        if not isinstance(btrfs, list) or any(not isinstance(item, dict) for item in btrfs):
            raise ValueError("Invalid telemetry: btrfs must be an array of objects")
        for item in btrfs:
            if not isinstance(item.get("mount"), str) or not isinstance(item.get("status"), str):
                raise ValueError("Invalid telemetry: btrfs entries need string mount and status")
            errors = item.get("errors")
            if errors is not None and (not isinstance(errors, dict) or any(
                isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                for value in errors.values()
            )):
                raise ValueError("Invalid telemetry: btrfs.errors must be an object of finite numbers")
            total = item.get("total_errors")
            if total is not None and (isinstance(total, bool) or not isinstance(total, (int, float))
                                      or not math.isfinite(total)):
                raise ValueError("Invalid telemetry: btrfs.total_errors must be a finite number or null")
            last_error_at = item.get("last_error_at")
            if last_error_at is not None and not isinstance(last_error_at, str):
                raise ValueError("Invalid telemetry: btrfs.last_error_at must be a string or null")
    return {key: stats[key] for key in TELEMETRY_FIELDS if key in stats}


def drive_usage_status(drive):
    """Return a drive's disk pressure class, deriving it for older agents.

    Newer agents send an explicit ``usage_status``; agents that only report
    the rounded ``usage`` percent get the same classes from the server's
    thresholds. Unknown usage stays ``None``, as in the agent.
    """
    status = drive.get("usage_status")
    if status in ("ok", "warning", "critical"):
        return status
    usage = drive.get("usage")
    if isinstance(usage, (int, float)) and not isinstance(usage, bool):
        if usage >= DISK_CRITICAL_PCT:
            return "critical"
        if usage >= DISK_WARNING_PCT:
            return "warning"
        return "ok"
    return None


def btrfs_mount_errors(entry):
    """Whether a Btrfs mount reports non-zero device error counters.

    Unknown counters (an ``unavailable`` collector) never degrade, mirroring
    how unknown SMART health stays visible without failing the device.
    """
    errors = entry.get("errors")
    if isinstance(errors, dict) and any(
        isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
        for value in errors.values()
    ):
        return True
    total = entry.get("total_errors")
    return isinstance(total, (int, float)) and not isinstance(total, bool) and total > 0


PROBLEM_TEXT_MAX = 128


def problem_text(value):
    """Bound untrusted agent text kept in the problem history."""
    return (value or "unknown")[:PROBLEM_TEXT_MAX]


def drive_subject(drive):
    # A disk's shown mount changes with whichever partition is fullest; its name does not.
    return problem_text(drive.get("name") or drive.get("device") or drive.get("mount"))


def telemetry_problems(stats):
    """Return every reason a device is not UP, as {(kind, subject): (severity, detail)}."""
    if not stats.get("online"):
        return {("device", ""): ("critical", "Not answering")}
    problems = {}

    def add(kind, subject, severity, detail):
        # Clipped or repeated names can collide; keep the worst reading.
        if problems.get((kind, subject), ("",))[0] != "critical":
            problems[kind, subject] = severity, problem_text(detail)

    if stats.get("docker_status") == "error":
        add("docker", "", "warning", "Docker status check failed")
    elif stats.get("error"):
        add("agent", "", "warning", "Agent reported an error")
    for drive in stats.get("drives", []):
        if drive.get("health") in ("warning", "failing"):
            add("drive_health", drive_subject(drive), "critical" if drive["health"] == "failing" else "warning",
                drive["health"])
        pressure = drive_usage_status(drive)
        if pressure in ("warning", "critical"):
            usage = drive.get("usage")
            measured = isinstance(usage, (int, float)) and not isinstance(usage, bool)
            detail = f"{usage}% used" if measured else f"{pressure} usage"
            add("disk_usage", drive_subject(drive), pressure,
                f"{detail} on {drive['mount']}" if drive.get("mount") else detail)
    for entry in stats.get("btrfs") or []:
        if btrfs_mount_errors(entry):
            add("btrfs", problem_text(entry.get("mount")), "warning", "Device error counters above zero")
    for service in stats.get("services", []):
        if service.get("state") != "active":
            add("service", problem_text(service.get("id") or service.get("name")), "warning", service.get("state"))
    for container in stats.get("containers", []):
        if container.get("state") != "running" or container.get("health") in ("unhealthy", "starting"):
            add("container", problem_text(container.get("name")), "warning",
                container["health"] if container.get("state") == "running" else container.get("state"))
    return problems


def problem_cleared(stats, kind, subject):
    """Whether online telemetry that lacks a problem shows it fixed, rather than failing to report on it."""
    if kind == "drive_health":
        return any(drive.get("health") not in (None, "unavailable")
                   for drive in stats.get("drives", []) if drive_subject(drive) == subject)
    if kind == "disk_usage":
        return any(drive_usage_status(drive) for drive in stats.get("drives", []) if drive_subject(drive) == subject)
    if kind == "btrfs":
        return any(entry.get("errors") or entry.get("total_errors") is not None
                   for entry in stats.get("btrfs") or [] if problem_text(entry.get("mount")) == subject)
    if kind == "container":
        # A failed Docker check sends an empty container list.
        return "containers" in stats and stats.get("docker_status") != "error" and not stats.get("error")
    if kind == "service":
        return "services" in stats
    return True


def telemetry_status(stats):
    problems = telemetry_problems(stats)
    if ("device", "") in problems:
        return "down"
    return "degraded" if problems else "up"


UPTIME_WINDOW_SECONDS = 24 * 3600
# Checks run at most ~25 s apart; a longer silence means the dashboard itself was not running.
UPTIME_GAP_SECONDS = 60
UPTIME_MIN_SECONDS = 300
# A device that flaps every check still keeps a bounded history.
UPTIME_MAX_SPANS = 2000


def record_uptime(spans, at, up, resumed=True):
    """Return spans of [start, end, up] wall-clock seconds extended by a check at ``at``.

    The time since the previous check counts toward the new state. After a
    silence longer than UPTIME_GAP_SECONDS, or with ``resumed`` false for the
    first check after a restart, a new span starts, so time the dashboard was
    not running counts neither up nor down.
    """
    if spans and at < spans[-1][1]:
        return spans
    kept = [span for span in spans if span[1] > at - UPTIME_WINDOW_SECONDS]
    # Keep the newest pre-window span when none remain in the window or the next one shares
    # its state, so an outage split by a restart still reads as one outage in uptime_summary.
    dropped = len(spans) - len(kept)
    if dropped and (not kept or kept[0][2] == spans[dropped - 1][2]):
        kept.insert(0, spans[dropped - 1])
    spans = kept
    if resumed and spans and at - spans[-1][1] <= UPTIME_GAP_SECONDS:
        start, end, last_up = spans[-1]
        if last_up == up:
            spans[-1] = [start, at, up]
        else:
            spans.append([end, at, up])
    else:
        spans.append([at, at, up])
    return spans[-UPTIME_MAX_SPANS:]


def uptime_summary(spans, now):
    """Share of observed time up over the last 24 hours, and when the device last went down."""
    window_start = now - UPTIME_WINDOW_SECONDS
    observed = up_seconds = 0
    last_down = None
    previous_up = True
    for start, end, up in spans:
        if end <= window_start:
            previous_up = up
            continue
        length = max(0, min(end, now) - max(start, window_start))
        observed += length
        up_seconds += length if up else 0
        if not up and previous_up and start >= window_start:
            last_down = start
        previous_up = up
    percent = math.floor(1000 * up_seconds / observed) / 10 if observed >= UPTIME_MIN_SECONDS else None
    return {"percent": percent,
            "lastDownAt": None if last_down is None else datetime.fromtimestamp(last_down, timezone.utc).isoformat()}


def parse_uptime_history(data, now):
    """Validate a saved history: {"devices": {id: [[start, end, up], ...]}} in order.

    Time after ``now``, left by a clock that stepped back since the save, is cut off. Time more
    than UPTIME_WINDOW_SECONDS after it marks the file corrupt.
    """
    devices = data.get("devices") if isinstance(data, dict) else None
    if not isinstance(devices, dict):
        raise ValueError("expected an object with a devices object")
    for spans in devices.values():
        if not isinstance(spans, list) or not all(
            isinstance(span, list) and len(span) == 3 and is_number(span[0]) and is_number(span[1])
            and 0 <= span[0] <= span[1] <= now + UPTIME_WINDOW_SECONDS and isinstance(span[2], bool) for span in spans
        ) or any(later[0] < earlier[1] for earlier, later in zip(spans, spans[1:])):
            raise ValueError("expected each device to hold ordered [start, end, up] spans")
    return {device_id: [[start, min(end, now), up] for start, end, up in spans if start <= now]
            for device_id, spans in devices.items()}


PROBLEM_WINDOW_SECONDS = 7 * 24 * 3600
# Longer than a routine container restart, including its first health probes.
PROBLEM_CONFIRM_SECONDS = 120
# A problem back this soon after clearing continues its old interval.
PROBLEM_REOPEN_SECONDS = 300
# Per device. Enough room for every kind at its ongoing limit, plus finished problems.
PROBLEM_MAX_RECORDS = 300
PROBLEM_MAX_ONGOING_PER_KIND = 50
PROBLEM_KINDS = ("device", "docker", "agent", "drive_health", "disk_usage", "btrfs", "service", "container")
PROBLEM_SEVERITIES = ("warning", "critical")
# States that say less about a problem than whatever was recorded before them.
PASSING_STATES = ("starting", "activating", "unknown")


def problem_listed(record):
    """Whether a problem lasted long enough to show. DOWN already waited DOWN_AFTER_SECONDS."""
    return record["kind"] == "device" or record["seen"] - record["start"] >= PROBLEM_CONFIRM_SECONDS


def usage_percent(detail):
    """The percentage a disk usage detail starts with, or 0 for any other detail."""
    match = re.match(r"(\d+(?:\.\d+)?)% used", detail)
    return float(match[1]) if match else 0


def problem_last(record):
    return record["seen"] if record["gone"] is None else record["gone"]


def record_problems(records, at, problems, cleared):
    """Return a device's problem records updated by a check at ``at``.

    ``problems`` is what the check found, as from telemetry_problems. An ongoing problem it
    lacks is closed only if ``cleared(kind, subject)``; otherwise its state is unknown.
    ``gone`` is the first check that found a problem fixed. ``end`` matches it only when the
    problem was seen within UPTIME_GAP_SECONDS before, and stays None when it ended unobserved.
    """
    # An expired problem found fixed after a long stop must not come back as one that just ended.
    records = [dict(record) for record in records if at - problem_last(record) <= PROBLEM_WINDOW_SECONDS]
    newest = {}

    def sight(record, severity, detail):
        record.update(seen=at, gone=None, end=None)
        worse = PROBLEM_SEVERITIES.index(severity) - PROBLEM_SEVERITIES.index(record["severity"])
        if worse > 0 or worse == 0 and detail not in PASSING_STATES and usage_percent(detail) >= usage_percent(record["detail"]):
            record.update(severity=severity, detail=detail)

    def says_nothing(record, detail):
        # A service whose check failed reads "unknown", which neither confirms nor clears an earlier problem.
        return record["kind"] == "service" and detail == "unknown" and record["detail"] != "unknown"

    for record in records:
        key = record["kind"], record["subject"]
        newest[key] = record
        unseen_for = at - record["seen"]
        ahead = problem_last(record) - at
        if ahead > 0:
            # The clock stepped back; move the interval with it so its length survives.
            record.update({field: record[field] - ahead for field in ("start", "seen", "gone", "end")
                           if record[field] is not None})
        if record["gone"] is not None:
            continue
        if key in problems:
            if not says_nothing(record, problems[key][1]):
                sight(record, *problems[key])
        elif cleared(*key):
            record.update(gone=at, end=at if 0 <= unseen_for <= UPTIME_GAP_SECONDS else None)

    ongoing = Counter(record["kind"] for record in records if record["gone"] is None)
    for (kind, subject), (severity, detail) in problems.items():
        record = newest.get((kind, subject))
        if record and record["gone"] is None or ongoing[kind] >= PROBLEM_MAX_ONGOING_PER_KIND:
            continue
        ongoing[kind] += 1
        if record and at - record["gone"] <= PROBLEM_REOPEN_SECONDS and not says_nothing(record, detail):
            sight(record, severity, detail)
        else:
            records.append({"kind": kind, "subject": subject, "severity": severity, "detail": detail,
                            "start": at, "seen": at, "gone": None, "end": None})

    records = [record for record in records if at - problem_last(record) <= (
        PROBLEM_WINDOW_SECONDS if record["gone"] is None or problem_listed(record) else PROBLEM_REOPEN_SECONDS)]
    finished = sorted((record for record in records if record["gone"] is not None),
                      key=lambda record: (problem_listed(record), record["gone"]))
    dropped = {id(record) for record in finished[:max(0, len(records) - PROBLEM_MAX_RECORDS)]}
    return [record for record in records if id(record) not in dropped]


def problem_summary(device_id, record, observed_at, now):
    """One problem as the API shows it; ``observed_at`` is the device's latest check."""
    def moment(value):
        return None if value is None else datetime.fromtimestamp(min(value, now), timezone.utc).isoformat()

    if record["gone"] is not None:
        state = "ended"
    else:
        state = "ongoing" if record["seen"] == observed_at else "unknown"
    return {"device": device_id, "kind": record["kind"], "subject": record["subject"] or None,
            "severity": record["severity"], "detail": record["detail"], "state": state,
            "start": moment(record["start"]), "end": moment(record["end"]),
            "lastSeenAt": moment(record["seen"]), "goneAt": moment(record["gone"])}


def parse_problem_history(data, now):
    """Validate the saved problems: {"problems": {id: [record, ...]}}; older files have none."""
    def valid(record):
        if not isinstance(record, dict) or not all(
            isinstance(record.get(field), str) and len(record[field]) <= PROBLEM_TEXT_MAX
            for field in ("kind", "subject", "severity", "detail")
        ) or record["kind"] not in PROBLEM_KINDS or record["severity"] not in PROBLEM_SEVERITIES:
            return False
        start, seen, gone, end = (record.get(field) for field in ("start", "seen", "gone", "end"))
        return (is_number(start) and is_number(seen) and (gone is None or is_number(gone)) and end in (None, gone)
                and 0 <= start <= seen <= (seen if gone is None else gone) <= now + UPTIME_WINDOW_SECONDS)

    devices = data.get("problems", {}) if isinstance(data, dict) else None
    if not isinstance(devices, dict) or not all(
        isinstance(records, list) and len(records) <= PROBLEM_MAX_RECORDS and all(map(valid, records))
        for records in devices.values()
    ):
        raise ValueError("expected each device to hold valid problem records")
    fields = ("kind", "subject", "severity", "detail", "start", "seen", "gone", "end")
    return {device_id: [{field: record.get(field) for field in fields} for record in records]
            for device_id, records in devices.items()}


def saved_after(devices, problems, at):
    """Whether a valid saved history, uptime or problems, has any time after ``at``."""
    return (any(spans and spans[-1][1] > at for spans in devices.values())
            or any(problem_last(record) > at for records in problems.values() for record in records))


def problems_until(problems, now):
    """The problems as they stood at ``now``; one that cleared later is still open."""
    def cut(record):
        gone = record["gone"] if record["gone"] is None or record["gone"] <= now else None
        return {**record, "seen": min(record["seen"], now), "gone": gone, "end": record["end"] and gone}

    return {device_id: [cut(record) for record in records if record["start"] <= now]
            for device_id, records in problems.items()}


def reject_constant(_value):
    raise ValueError("Invalid telemetry: non-finite JSON number")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_endpoint(request, timeout):
    try:
        return urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        error.close()
        raise


def read_stats(request, timeout):
    with open_endpoint(request, timeout=timeout) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("Telemetry response exceeds size limit")
    return validate_stats(json.loads(body, parse_constant=reject_constant))


def agent_request(url):
    """A data request to an agent; health checks stay unauthenticated and never carry the token."""
    headers = {"Authorization": f"Bearer {AGENT_TOKEN}"} if AGENT_TOKEN else {}
    return urllib.request.Request(url, headers=headers)


def agent_base(device):
    """The agent URL for a device, or "" for a demo device."""
    endpoint = (device.get("endpoint") or "").strip().rstrip("/")
    if endpoint == "local":
        return f"http://127.0.0.1:{os.environ.get('MISSION_CONTROL_PORT', '4242')}"
    return "" if endpoint == "demo" else endpoint


def _demo_variant(device):
    return zlib.crc32(device["id"].encode()) % 3


def demo_stats(device):
    """Synthetic telemetry for a device without an agent endpoint."""
    cpu, memory, disk = ((21, 44, 61), (34, 58, 47), (16, 37, 28))[_demo_variant(device)]
    server = device.get("type") == "server"
    drives = [{"name": "nvme0n1", "device": "/dev/nvme0n1", "model": "Samsung 980 Pro",
               "capacity": "2 TB" if server else "1 TB", "size_bytes": 2e12 if server else 1e12,
               "mount": "/", "used_bytes": None, "usage": disk, "health": "healthy", "primary": True}]
    if server:
        drives.append({"name": "sda", "device": "/dev/sda", "model": "Seagate IronWolf", "capacity": "4 TB",
                       "size_bytes": 4e12, "mount": "/mnt/storage", "used_bytes": None, "usage": 38,
                       "health": "healthy", "primary": False})
    return {
        "online": True,
        "demo": True,
        "os": "Ubuntu Server 24.04" if server else "Ubuntu 24.04 LTS",
        "uptime": 1450920 if server else 341880,
        "specs": {
            "cpu": "Intel Xeon E-2236" if server else "Intel Core i7",
            "cores": "6C / 12T" if server else "8C / 16T",
            "memory": "32 GB" if server else "16 GB",
            "disk": "2 TB" if server else "1 TB",
            "gpu": "Headless" if server else "Intel Iris Xe",
            "vram": None if server else "1.2 / 8 GB",
        },
        "usage": {
            "cpu": cpu, "memory": memory, "disk": disk,
            "gpu": None if server else 23,
            "gpu_vram": None if server else 15,
            "temperature": 42 if server else 48,
            "net_rx_rate": "4.8 MB/s" if server else "850 KB/s",
            "net_tx_rate": "2.1 MB/s" if server else "120 KB/s",
            "disk_read_rate": "12 MB/s" if server else "0 B/s",
            "disk_write_rate": "34 MB/s" if server else "45 KB/s",
        },
        "drives": drives,
        "containers": [],
        "services": [],
    }


def demo_live(device, now=time.time):
    """Synthetic fast metrics that drift smoothly, so demo graphs move."""
    server = device.get("type") == "server"
    t = now()
    phase = _demo_variant(device)

    def wave(period, offset, low, high):
        return low + (high - low) * (0.5 + 0.5 * math.sin(t / period + offset + phase))

    cores = [round(min(100, max(0, wave(3 + core % 5, core, 2, 45 if server else 80) + random.uniform(-6, 6))))
             for core in range(12 if server else 16)]
    cpu = round(sum(cores) / len(cores))
    memory_total = (32 if server else 16) * 2**30
    processes = [
        {"pid": 1201, "name": "jellyfin" if server else "firefox", "cpu": round(wave(3, 0, 1, 20), 1), "memory": 6.2},
        {"pid": 884, "name": "immich-server" if server else "code", "cpu": round(wave(5, 1, 0.5, 9), 1), "memory": 4.1},
        {"pid": 312, "name": "dockerd", "cpu": round(wave(8, 2, 0.2, 3), 1), "memory": 1.3},
    ]
    return {
        "online": True,
        "collectedAt": datetime.now(timezone.utc).isoformat(),
        "cpu": cpu,
        "cores": cores,
        "load": [round(cpu / divisor, 2) for divisor in (8, 10, 12)],
        "memory": round(wave(40, 0, 40, 48)),
        "memory_used": round(wave(40, 0, 0.4, 0.48) * memory_total),
        "memory_total": memory_total,
        "swap": 3 if server else 0,
        "gpu": None if server else round(wave(5, 1, 5, 60)),
        "gpu_vram": None if server else 15,
        "temperature": round(wave(20, 2, 42, 58)),
        "net_rx": round(wave(4, 0, 2e5, 6e6 if server else 1e6)),
        "net_tx": round(wave(6, 1, 5e4, 2e6 if server else 2e5)),
        "disk_read": round(wave(7, 0, 0, 2e7)),
        "disk_write": round(wave(9, 2, 0, 3e7)),
        "processes": sorted(processes, key=lambda item: item["cpu"], reverse=True),
    }


def device_result(device, stats):
    # The browser reads usage_status as-is, so every drive leaves with a canonical class.
    if "drives" in stats:
        stats = {**stats, "drives": [{**drive, "usage_status": drive_usage_status(drive)}
                                     for drive in stats["drives"]]}
    return {**public_device(device), **stats, "status": telemetry_status(stats),
            "checkedAt": datetime.now(timezone.utc).isoformat()}


def fetch_device(device):
    endpoint = agent_base(device)
    if not endpoint:
        return device_result(device, demo_stats(device))
    try:
        request = agent_request(f"{endpoint}/api/agent/stats")
        try:
            stats = read_stats(request, timeout=4)
        except (TimeoutError, socket.timeout, urllib.error.URLError) as error:
            if not isinstance(getattr(error, "reason", error), (TimeoutError, socket.timeout)):
                raise
            LOGGER.warning("Telemetry request timed out for device %r; retrying once", device.get("id"))
            stats = read_stats(request, timeout=3)
        return device_result(device, stats)
    except ValueError as error:
        return failed_device(device, error)
    except (OSError, urllib.error.URLError) as error:
        if isinstance(error, urllib.error.HTTPError) and error.code == 401:
            return failed_device(device, AGENT_AUTH_ERROR)
        return failed_device(device, "Telemetry endpoint unavailable or timed out")


def load_devices():
    try:
        return validate_devices(json.loads(DEVICES.read_text()))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ConfigurationError("Cannot read device configuration; check its path and JSON syntax") from error


def check_health(device):
    endpoint = agent_base(device)
    if not endpoint:
        return False
    try:
        with open_endpoint(f"{endpoint}/api/health", timeout=1) as response:
            body = response.read(16385)
            return len(body) <= 16384 and json.loads(body).get("ok") is True
    except (OSError, ValueError, AttributeError):
        return False


class DeviceMonitor:
    """Background checks shared by all clients, with one job per device."""
    def __init__(self, fetch=fetch_device, health=check_health, now=time.monotonic, load=None,
                 history_path=None, wall=time.time):
        self._lock = threading.Lock()
        self._entries = {}
        self._history = {}
        self._problems = {}
        # Devices with a check recorded since the history was loaded.
        self._recorded = set()
        self._history_path = history_path
        self._saved_at = None
        self._wall = wall
        self._fetch = fetch
        self._health = health
        self._now = now
        self._load = load
        self._loaded_at = None
        self._stop = threading.Event()
        self._thread = None
        self._pool = None
        self._active = 0

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self.load_history()
        self._pool = ThreadPoolExecutor(max_workers=MAX_FETCH_WORKERS)
        self._thread = threading.Thread(target=self._run, daemon=True, name="device-monitor")
        self._thread.start()

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join()
        if self._pool:
            self._pool.shutdown(wait=True, cancel_futures=True)
            self._pool = None
        self.save_history()

    def _run(self):
        while not self._stop.is_set():
            self.reload_due()
            self.run_due()
            if self._saved_at is None or self._now() - self._saved_at >= HISTORY_SAVE_SECONDS:
                self.save_history()
            self._stop.wait(0.1)

    def load_history(self):
        if self._history_path is None:
            return
        now = self._wall()
        data, refused = {"devices": {}}, []
        try:
            data = json.loads(self._history_path.read_text())
        except FileNotFoundError:
            LOGGER.warning("No uptime history at %s; starting fresh", self._history_path)
        except (OSError, UnicodeError, ValueError, OverflowError, RecursionError) as error:
            refused.append(str(error))

        def parse_part(parse):
            try:
                return parse(data, now)
            except (ValueError, OverflowError) as error:
                refused.append(str(error))
                return {}

        # Parsed apart, so damage to one history does not cost the other.
        history, problems = parse_part(parse_uptime_history), parse_part(parse_problem_history)
        if not refused and saved_after(data["devices"], problems, now + UPTIME_GAP_SECONDS):
            # Loading cuts or moves these times, so the next save would lose them if only the clock is wrong.
            refused.append("it has times after the current clock")
            # Without this the next start would set the server's own new file aside too.
            problems = problems_until(problems, now)
        if refused:
            LOGGER.warning("Cannot use all of the history at %s (%s); %s; continuing with what is valid",
                           self._history_path, "; ".join(refused), self._set_history_aside())
        with self._lock:
            self._history = history
            self._problems = problems
            self._recorded = set()

    def _set_history_aside(self):
        """Move a rejected history out of the next save's way and return what happened, for the log."""
        prefix = self._history_path.name + ".rejected-"
        try:
            # Named after its last save, because the clock may be wrong now.
            saved = datetime.fromtimestamp(self._history_path.stat().st_mtime, timezone.utc)
            kept = self._history_path.with_name(f"{prefix}{saved:%Y%m%dT%H%M%S.%fZ}")
            os.replace(self._history_path, kept)
        except (OSError, ValueError, OverflowError) as error:
            return f"could not set it aside: {error}"
        try:
            others = sorted(path for path in self._history_path.parent.glob(prefix + "*") if path != kept)
            for old in others[:max(0, len(others) + 1 - MAX_REJECTED_HISTORIES)]:
                old.unlink()
        except OSError as error:
            return f"moved it to {kept}, but could not remove older copies: {error}"
        return f"moved it to {kept}"

    def save_history(self):
        """Write the history atomically, so a crash mid-write leaves the previous file intact."""
        self._saved_at = self._now()
        if self._history_path is None:
            return
        with self._lock:
            payload = json.dumps({"devices": self._history, "problems": self._problems})
        temporary = self._history_path.with_name(self._history_path.name + ".tmp")
        try:
            with open(temporary, "w", encoding="utf-8") as file:
                file.write(payload)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self._history_path)
        except OSError as error:
            LOGGER.warning("Cannot save uptime history to %s: %s", self._history_path, error)

    def reload_due(self):
        """Load the device list on a timer so checks run before any browser asks."""
        if self._load is None or (self._loaded_at is not None
                                  and self._now() - self._loaded_at < DEVICE_RELOAD_SECONDS):
            return
        self._loaded_at = self._now()
        try:
            devices = self._load()
            with self._lock:
                self._sync(devices)
        except ConfigurationError as error:
            LOGGER.warning("Keeping the current device list: %s", error)
        except Exception:
            # An escaped error would end the monitor thread and freeze every card.
            LOGGER.exception("Device list reload failed; keeping the current list")

    def run_due(self):
        with self._lock:
            if self._pool is None:
                return
            # Submit only available worker slots, rather than queueing stale jobs.
            available = max(0, MAX_FETCH_WORKERS - self._active)
            due = sorted((e for e in self._entries.values()
                          if not e["pending"] and e["due"] <= self._now()), key=lambda e: e["due"])
            for entry in due[:available]:
                entry["pending"] = True
                self._active += 1
                self._pool.submit(self._check, entry)

    def _is_down(self, entry):
        return (entry["failed_since"] is not None
                and self._now() - entry["failed_since"] >= DOWN_AFTER_SECONDS)

    def _next_delay(self, entry):
        if not entry["recovering"]:
            return HEALTHY_CHECK_SECONDS
        since = entry["recovering_since"]
        if since is None or self._now() - since < FAST_RETRY_WINDOW_SECONDS:
            return FAST_RETRY_SECONDS
        return SLOW_RETRY_SECONDS

    def _mark_failed(self, entry, error, reachable=False):
        """Record a failed check; the caller holds the lock and schedules the next one."""
        now = self._now()
        entry["recovering"] = True
        entry["error"] = error
        if entry["recovering_since"] is None:
            entry["recovering_since"] = now
        if not reachable and entry["failed_since"] is None:
            entry["failed_since"] = now

    def _check(self, entry):
        try:
            self._collect(entry)
        except Exception:
            with self._lock:
                self._mark_failed(entry, "Telemetry check failed")
                entry["due"] = self._now() + self._next_delay(entry)
        finally:
            with self._lock:
                entry["pending"] = False
                self._active -= 1
                down = self._is_down(entry)
                # Until it answers a telemetry or health request, a failing device is
                # only STALE: neither up nor down yet.
                device_id = entry["device"]["id"]
                known = (down or entry["last_good"] is not None or entry["failed_since"] is None
                         or device_id in self._recorded)
                # A check that outlived its device's removal or endpoint change must not touch its history.
                current = self._entries.get(device_id) is entry
                # Offline hours are unobserved time, like a stopped dashboard: the
                # first check after the window starts a new span.
                hours = entry["device"].get("offlineHours")
                offline = bool(hours) and expected_offline(hours, datetime.now())
                at = self._wall()
                if offline:
                    known = False
                    if current:
                        self._recorded.discard(device_id)
                if known and current:
                    self._history[device_id] = record_uptime(self._history.get(device_id, []), at,
                                                             not down, device_id in self._recorded)
                    self._recorded.add(device_id)
                if current:
                    entry["observed_at"] = None if offline else at
                    if not offline:
                        self._problems[device_id] = record_problems(self._problems.get(device_id, []), at,
                                                                    *self._findings(entry, down))

    def _findings(self, entry, down):
        """What the last check says about a device: its problems, and a test for which others are fixed."""
        if down:
            return telemetry_problems({"online": False}), lambda kind, subject: False
        if entry["failed_since"] is not None:
            return {}, lambda kind, subject: False
        if entry["recovering"]:
            # Only the health endpoint answered, so problems inside the device are unknown.
            return {}, lambda kind, subject: kind == "device"
        stats = entry["last_good"]
        return telemetry_problems(stats), lambda kind, subject: problem_cleared(stats, kind, subject)

    def _collect(self, entry):
        reachable = False
        result = None
        try:
            if entry["recovering"]:
                reachable = self._health(entry["device"])
                if reachable:
                    # A live health endpoint establishes reachability even if
                    # the slower metrics request fails or is still in progress.
                    with self._lock:
                        entry["failed_since"] = None
            if not entry["recovering"] or reachable:
                result = self._fetch(entry["device"])
        except Exception:
            result = failed_device(entry["device"], "Telemetry check failed")
        with self._lock:
            entry["checked_at"] = datetime.now(timezone.utc).isoformat()
            if result and result.get("online"):
                entry["last_good"] = result
                entry["recovering"] = False
                entry["recovering_since"] = None
                entry["failed_since"] = None
                entry["error"] = None
            elif result and result.get("error") == AGENT_AUTH_ERROR:
                self._mark_failed(entry, AGENT_AUTH_ERROR, reachable)
            else:
                self._mark_failed(entry, "Telemetry delayed; device responds to health checks" if reachable
                                  else "Telemetry unavailable; checking connection", reachable)
            # Timing from completion keeps checks behind agent caches of the same TTL.
            entry["due"] = self._now() + self._next_delay(entry)

    def _sync(self, devices):
        entries = {}
        for device in devices:
            entry = self._entries.get(device["id"])
            if entry is None or entry["device"].get("endpoint") != device.get("endpoint"):
                entry = {"device": dict(device), "last_good": None, "failed_since": None,
                         "recovering_since": None, "recovering": False, "pending": False, "due": 0,
                         "checked_at": None, "observed_at": None, "error": "Waiting for first telemetry check"}
            entry["device"] = dict(device)
            entries[device["id"]] = entry
        self._entries = entries
        self._history = {device_id: spans for device_id, spans in self._history.items() if device_id in entries}
        self._problems = {device_id: records for device_id, records in self._problems.items() if device_id in entries}

    def get(self, devices):
        local_now = datetime.now()
        with self._lock:
            self._sync(devices)
            results = []
            for entry in self._entries.values():
                result = dict(entry["last_good"] or {
                    **public_device(entry["device"]), "online": False, "specs": {}, "usage": {},
                })
                if entry["recovering"] or entry["last_good"] is None:
                    down = self._is_down(entry)
                    result.update(status="down" if down else "stale", error=entry["error"])
                    hours = entry["device"].get("offlineHours")
                    if expected_offline(hours, local_now):
                        result.update(status="offline", error=f"Expected offline {hours}")
                    if down:
                        result["online"] = False
                    result["lastGoodAt"] = (entry["last_good"] or {}).get("checkedAt")
                result["checkedAt"] = entry["checked_at"]
                result["availability"] = uptime_summary(self._history.get(entry["device"]["id"], []),
                                                        self._wall())
                result.update(public_device(entry["device"]))
                results.append(result)
            return {"devices": results, "updatedAt": datetime.now(timezone.utc).isoformat()}

    def get_problems(self, devices):
        """Recorded problems of the configured devices, newest first."""
        with self._lock:
            self._sync(devices)
            now = self._wall()
            listed = [(device_id, record) for device_id, records in self._problems.items()
                      for record in records if problem_listed(record)]
            listed.sort(key=lambda item: item[1]["start"], reverse=True)
            problems = [problem_summary(device_id, record, self._entries[device_id]["observed_at"], now)
                        for device_id, record in listed]
        return {"problems": problems, "updatedAt": datetime.now(timezone.utc).isoformat()}


DEVICE_MONITOR = DeviceMonitor(load=load_devices, history_path=UPTIME_HISTORY)


def is_number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def validate_live(live):
    """Keep only the expected fast-metric fields, rejecting anything malformed."""
    if not isinstance(live, dict) or live.get("online") is not True:
        raise ValueError("Invalid live telemetry: expected an online object")
    for key in LIVE_NUMBER_FIELDS:
        if live.get(key) is not None and not is_number(live[key]):
            raise ValueError(f"Invalid live telemetry: {key} must be a finite number or null")
    cores = live.get("cores", [])
    if not isinstance(cores, list) or len(cores) > MAX_LIVE_CORES or not all(map(is_number, cores)):
        raise ValueError("Invalid live telemetry: cores must be a bounded array of numbers")
    load = live.get("load")
    if load is not None and (not isinstance(load, list) or len(load) > 3 or not all(map(is_number, load))):
        raise ValueError("Invalid live telemetry: load must be up to three numbers or null")
    processes = live.get("processes", [])
    if not isinstance(processes, list) or len(processes) > MAX_LIVE_PROCESSES:
        raise ValueError("Invalid live telemetry: processes must be a bounded array")
    clean_processes = []
    for item in processes:
        if (not isinstance(item, dict) or not isinstance(item.get("pid"), int) or isinstance(item.get("pid"), bool)
                or not isinstance(item.get("name"), str) or not is_number(item.get("cpu"))
                or (item.get("memory") is not None and not is_number(item["memory"]))):
            raise ValueError("Invalid live telemetry: malformed process entry")
        clean_processes.append({"pid": item["pid"], "name": item["name"][:64],
                                "cpu": item["cpu"], "memory": item.get("memory")})
    collected = live.get("collectedAt")
    if collected is not None and not isinstance(collected, str):
        raise ValueError("Invalid live telemetry: collectedAt must be a string")
    clean = {key: live.get(key) for key in LIVE_NUMBER_FIELDS}
    clean.update(cores=cores, load=load, processes=clean_processes, collectedAt=collected)
    return clean


class LiveUnsupported(Exception):
    """The agent predates /api/agent/live."""


def fetch_live(device):
    endpoint = agent_base(device)
    if not endpoint:
        return demo_live(device)
    try:
        with open_endpoint(agent_request(f"{endpoint}/api/agent/live"), timeout=LIVE_TIMEOUT_SECONDS) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise LiveUnsupported() from error
        raise
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("Live telemetry response exceeds size limit")
    return validate_live(json.loads(body, parse_constant=reject_constant))


class LiveMonitor:
    """Fast metrics fetched only while browsers ask.

    A request never waits on the network: it starts fetches for devices that
    are due and returns the latest readings, so one slow agent cannot stall
    the others or the browser.
    """
    def __init__(self, fetch=fetch_live, now=time.monotonic, submit=None):
        self._lock = threading.Lock()
        self._fetch = fetch
        self._now = now
        self._entries = {}
        self._pool = None
        self._submit = submit or self._submit_to_pool

    def _submit_to_pool(self, job, entry):
        with self._lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=MAX_FETCH_WORKERS, thread_name_prefix="live")
            pool = self._pool
        pool.submit(job, entry)

    def _poll(self, entry):
        try:
            outcome, live = "ok", self._fetch(entry["device"])
        except LiveUnsupported:
            outcome, live = "unsupported", None
        except Exception:
            outcome, live = "failed", None
        with self._lock:
            now = self._now()
            entry["pending"] = False
            if outcome == "ok":
                entry.update(live=live, at=now, retry_at=entry["started"] + LIVE_MIN_SPACING_SECONDS)
            else:
                entry["retry_at"] = now + (LIVE_UNSUPPORTED_RETRY_SECONDS if outcome == "unsupported"
                                           else LIVE_RETRY_SECONDS)

    def get(self, devices):
        with self._lock:
            now = self._now()
            entries = {}
            for device in devices:
                entry = self._entries.get(device["id"])
                if entry is None or entry["device"].get("endpoint") != device.get("endpoint"):
                    entry = {"device": device, "live": None, "at": None, "retry_at": 0, "pending": False}
                entry["device"] = device
                entries[device["id"]] = entry
            self._entries = entries
            due = [entry for entry in entries.values() if not entry["pending"] and entry["retry_at"] <= now]
            for entry in due:
                entry.update(pending=True, started=now)
            result = {device_id: entry["live"] if entry["at"] is not None and now - entry["at"] <= LIVE_KEEP_SECONDS
                      else None for device_id, entry in entries.items()}
        for entry in due:
            self._submit(self._poll, entry)
        return {"devices": result, "updatedAt": datetime.now(timezone.utc).isoformat()}


LIVE_MONITOR = LiveMonitor()
TAILSCALE_NETWORKS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
ALLOWED_HOSTS = frozenset(name.strip().lower().rstrip(".")
                          for name in os.environ.get("MISSION_CONTROL_ALLOWED_HOSTS", "").split(",") if name.strip())


def host_allowed(header, extra=ALLOWED_HOSTS):
    """Accept only Host values a private deployment answers to, so DNS rebinding cannot read the API."""
    host = (header or "").strip().lower()
    if host.startswith("["):
        host = host[1:].partition("]")[0]
    elif host.count(":") == 1:
        host = host.partition(":")[0]
    host = host.rstrip(".")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return (bool(host) and ":" not in host
                and ("." not in host or host.endswith(".ts.net") or host in extra))
    return ip.is_loopback or ip.is_private or ip.is_link_local or any(ip in net for net in TAILSCALE_NETWORKS)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DIST), **kwargs)

    def parse_request(self):
        if not super().parse_request():
            return False
        if host_allowed(self.headers.get("Host")):
            return True
        self.send_error(403, "Host not allowed")
        return False

    def do_GET(self):
        path = urlsplit(self.path).path.rstrip("/") or "/"
        if path == "/api/health":
            return self.send_json({"ok": True})
        if path == "/api/devices":
            try:
                return self.send_json(DEVICE_MONITOR.get(load_devices()))
            except ConfigurationError as error:
                return self.send_json({"error": str(error)}, status=503)
        if path == "/api/problems":
            try:
                return self.send_json(DEVICE_MONITOR.get_problems(load_devices()))
            except ConfigurationError as error:
                return self.send_json({"error": str(error)}, status=503)
        if path == "/api/live":
            try:
                return self.send_json(LIVE_MONITOR.get(load_devices()))
            except ConfigurationError as error:
                return self.send_json({"error": str(error)}, status=503)
        if path == "/api/monitor":
            state_path = os.environ.get("MISSION_CONTROL_MONITOR_STATE")
            if not state_path:
                return self.send_json({"error": "External monitoring is disabled"}, status=404)
            try:
                report = json.loads(Path(state_path).read_text())["report"]
                if report["schemaVersion"] != 1:
                    raise ValueError("Unsupported monitor report version")
                health = report["health"]
                age = time.time() - health["lastCompletedAt"]
                health["stale"] = age < -1 or age > health["staleAfterSeconds"]
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                return self.send_json({"error": "External monitoring data unavailable"}, status=503)
            return self.send_json(report)
        if path == "/api" or path.startswith("/api/"):
            return self.send_json({"error": "Not found"}, status=404)
        dist_root = DIST.resolve()
        candidate = (dist_root / path.lstrip("/")).resolve()
        if not candidate.is_relative_to(dist_root):
            if path.startswith("/assets/"):
                return self.send_error(404)
            self.path = "/index.html"
        elif not path.startswith("/assets/") and not candidate.is_file():
            self.path = "/index.html"
        return super().do_GET()

    def send_json(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        if getattr(self, "path", "").startswith("/api/live"):
            return
        super().log_message(format, *args)


class IPv6ThreadingHTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def server_class(host):
    """ThreadingHTTPServer binds IPv4 only, so an IPv6 literal needs an AF_INET6 server."""
    try:
        return IPv6ThreadingHTTPServer if ipaddress.ip_address(host).version == 6 else ThreadingHTTPServer
    except ValueError:
        return ThreadingHTTPServer


if __name__ == "__main__":
    host = os.environ.get("MISSION_CONTROL_DASHBOARD_HOST", os.environ.get("MISSION_CONTROL_HOST", "0.0.0.0")).strip() or "0.0.0.0"
    port = int(os.environ.get("MISSION_CONTROL_DASHBOARD_PORT", "8080"))
    print(f"Mission Control dashboard listening on {host}:{port}", flush=True)
    # systemd stops the service with SIGTERM; exiting through SystemExit runs the final history save.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    DEVICE_MONITOR.start()
    try:
        with server_class(host)((host, port), Handler) as server:
            server.serve_forever()
    finally:
        DEVICE_MONITOR.close()
