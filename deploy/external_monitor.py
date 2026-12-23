#!/usr/bin/env python3
"""Probe hosts from an independent machine and record availability."""

import fcntl
import json
import logging
import math
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

if __package__:
    from .dashboard_server import NoRedirect, expected_offline, parse_offline_hours
else:
    from dashboard_server import NoRedirect, expected_offline, parse_offline_hours

LOG = logging.getLogger(__name__)
WINDOW = 86400
HISTORY_LIMIT = 200
QUEUE_LIMIT = 256
PROBE_WORKERS = 24
AGENT = "agent"
CONFIG_ERROR = 78
# Discord requires this format: https://docs.discord.com/developers/reference#user-agent
DISCORD_USER_AGENT = "DiscordBot (https://github.com/SaiAnumula/homelab-mission-control, 1.0.0)"


class InvalidState(ValueError):
    pass


def checked_url(value, schemes):
    if isinstance(value, str) and not any(c.isspace() or ord(c) < 32 for c in value):
        try:
            url = urlsplit(value)
            if (url.scheme in schemes and url.hostname and url.username is None
                    and url.password is None and url.port != 0 and not url.fragment):
                return value
        except ValueError:
            pass
    raise ValueError("Expected an HTTP endpoint without credentials or a fragment")


def config_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,47}", value):
        raise ValueError("Expected an ID of up to 48 letters, digits or hyphens")
    return value


def load_config(path):
    raw = json.loads(path.read_text())
    settings = {}
    for key, default, low, high in [
        ("intervalSeconds", 60, 15, 900), ("timeoutSeconds", 4, 1, 15),
        ("failureThreshold", 2, 1, 20), ("recoveryThreshold", 2, 1, 20),
        ("graceSeconds", 30, 0, 3600),
    ]:
        value = raw.get(key, default)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{key} must be an integer between {low} and {high}")
        settings[key] = value
    settings["timezone"] = ZoneInfo(raw.get("timezone", "UTC"))
    hosts = raw["hosts"]
    if not isinstance(hosts, list) or not 1 <= len(hosts) <= 64:
        raise ValueError("Configure between 1 and 64 hosts")
    settings["hosts"] = {}
    for host in hosts:
        host_id = config_id(host["id"])
        if host_id in settings["hosts"]:
            raise ValueError("Duplicate host ID")
        urls = {AGENT: checked_url(host["agentHealthUrl"], ("http", "https"))}
        services = host.get("services", {})
        if not isinstance(services, dict) or len(services) > 16 or AGENT in services:
            raise ValueError("Configure at most 16 additional services and reserve the agent ID")
        for service, url in services.items():
            urls[config_id(service)] = checked_url(url, ("http", "https"))
        hours = host.get("offlineHours")
        optional = host.get("expectedOffline", False)
        if (hours is not None and parse_offline_hours(hours) is None) or type(optional) is not bool:
            raise ValueError("Use HH:MM-HH:MM for offlineHours and a boolean for expectedOffline")
        settings["hosts"][host_id] = {"urls": urls, "hours": hours, "optional": optional}
    return settings


def request_status(request, timeout, read_body=False):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.headers, response.read(64) if read_body else b""
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.headers, b""
    except (OSError, ValueError, HTTPException):
        return None, {}, b""


def probe_endpoints(config):
    with ThreadPoolExecutor(max_workers=PROBE_WORKERS) as pool:
        jobs = {
            host: {service: pool.submit(request_status, url, config["timeoutSeconds"])
                   for service, url in spec["urls"].items()}
            for host, spec in config["hosts"].items()
        }
        return {host: {service: job.result()[0] for service, job in checks.items()}
                for host, checks in jobs.items()}


def longest_gap(config):
    """Return how many seconds apart two rounds can finish and still count as consecutive.

    Timeouts can make a round outlast the interval: one per batch of checks, then one
    each for the watchdog ping and the Discord request.
    """
    checks = sum(len(spec["urls"]) for spec in config["hosts"].values())
    slow_round = (math.ceil(checks / PROBE_WORKERS) + 2) * config["timeoutSeconds"]
    return 2 * max(config["intervalSeconds"], slow_round)


TRANSITION_KINDS = frozenset({"host_unreachable", "service_degradation", "recovered", "monitoring_removed"})


def _is_int(value):
    return type(value) is int


def _is_finite_number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _reject_json_constant(token):
    raise ValueError(f"Unsupported JSON constant: {token}")


def _is_str_list(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _valid_transition(change):
    if (not isinstance(change, dict)
            or not _is_int(change.get("at"))
            or not isinstance(change.get("kind"), str)
            or change["kind"] not in TRANSITION_KINDS
            or not _is_str_list(change.get("downServices"))
            or not _is_str_list(change.get("recoveredServices"))):
        return False
    if "removedServices" in change and not _is_str_list(change["removedServices"]):
        return False
    if "hostDowntimeSeconds" in change and (not _is_int(change["hostDowntimeSeconds"]) or change["hostDowntimeSeconds"] < 0):
        return False
    if change["kind"] == "host_unreachable":
        return _is_int(change.get("unreachableSince"))
    return "unreachableSince" not in change or _is_int(change["unreachableSince"])


def _valid_incident(incident, *, open_only=False):
    if (not isinstance(incident, dict)
            or not isinstance(incident.get("id"), str)
            or not isinstance(incident.get("hostId"), str)
            or not _is_int(incident.get("startedAt"))):
        return False
    ended_at = incident.get("endedAt")
    if open_only:
        if ended_at is not None:
            return False
    elif ended_at is not None and not _is_int(ended_at):
        return False
    transitions = incident.get("transitions")
    return isinstance(transitions, list) and bool(transitions) and all(_valid_transition(t) for t in transitions)


def _valid_host(host):
    if (not isinstance(host, dict)
            or type(host.get("scheduled")) is not bool
            or not isinstance(host.get("spans"), list)
            or not isinstance(host.get("pending"), dict)
            or "incident" not in host):
        return False
    for span in host["spans"]:
        if (not isinstance(span, list) or len(span) != 3
                or not _is_int(span[0]) or not _is_int(span[1]) or type(span[2]) is not bool):
            return False
    for key, run in host["pending"].items():
        if (not isinstance(key, str) or not isinstance(run, list) or len(run) != 2
                or not _is_int(run[0]) or not _is_int(run[1]) or run[1] < 0):
            return False
    if "passing" in host:
        passing = host["passing"]
        if not isinstance(passing, dict) or not all(
                isinstance(k, str) and _is_int(v) and v >= 0 for k, v in passing.items()):
            return False
    return host["incident"] is None or _valid_incident(host["incident"], open_only=True)


def load_state(path):
    try:
        state = json.loads(path.read_text(), parse_constant=_reject_json_constant)
    except FileNotFoundError:
        return {"schemaVersion": 1, "hosts": {}, "history": [], "outbox": [], "dropped": 0,
                "retryAt": 0, "watchdogAt": None, "discordAt": None}
    except (ValueError, RecursionError) as error:
        raise InvalidState("Malformed monitor state") from error
    if (not isinstance(state, dict)
            or not _is_int(state.get("schemaVersion")) or state["schemaVersion"] != 1
            or not isinstance(state.get("hosts"), dict)
            or not isinstance(state.get("history"), list)
            or not isinstance(state.get("outbox"), list)
            or not all(isinstance(item, dict) for item in state["outbox"])
            or not _is_int(state.get("dropped")) or state["dropped"] < 0
            or not _is_finite_number(state.get("retryAt"))
            or "watchdogAt" not in state or (state["watchdogAt"] is not None and not _is_int(state["watchdogAt"]))
            or "discordAt" not in state or (state["discordAt"] is not None and not _is_int(state["discordAt"]))):
        raise InvalidState("Unsupported or malformed monitor state")
    if "report" in state:
        report = state["report"]
        if not isinstance(report, dict):
            raise InvalidState("Malformed saved report")
        if "health" in report:
            health = report["health"]
            if (not isinstance(health, dict)
                    or ("lastCompletedAt" in health and health["lastCompletedAt"] is not None
                        and not _is_int(health["lastCompletedAt"]))):
                raise InvalidState("Malformed saved report health")
    if "sharedOutage" in state and state["sharedOutage"] is not None:
        group = state["sharedOutage"]
        if (not isinstance(group, dict)
                or not _is_str_list(group.get("hosts"))
                or not _is_int(group.get("startedAt"))
                or ("partialRounds" in group and (not _is_int(group["partialRounds"]) or group["partialRounds"] < 0))):
            raise InvalidState("Malformed saved shared outage")
    if not all(_valid_incident(incident) for incident in state["history"]):
        raise InvalidState("Malformed saved incident history")
    if not all(isinstance(host_id, str) and _valid_host(host) for host_id, host in state["hosts"].items()):
        raise InvalidState("Malformed saved host state")
    return state


def save_state(path, state):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
            tmp = Path(file.name)
            json.dump(state, file, separators=(",", ":"), allow_nan=False)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def update_uptime(host, now, previous_at, reachable, scheduled, continuous):
    spans = [span for span in host["spans"] if span[1] > now - WINDOW]
    if continuous and not scheduled and not host["scheduled"] and (not spans or previous_at >= spans[-1][1]):
        if spans and spans[-1][1] == previous_at and spans[-1][2] == reachable:
            spans[-1][1] = now
        else:
            spans.append([previous_at, now, reachable])
    host["spans"] = spans


def uptime(spans, now):
    up = down = 0
    for start, end, reachable in spans:
        duration = max(0, min(now, end) - max(now - WINDOW, start))
        if reachable:
            up += duration
        else:
            down += duration
    return {"upSeconds": up, "downSeconds": down, "observedSeconds": up + down,
            "percent": round(100 * up / (up + down), 2) if up + down else None}


def advance_incident(host, host_id, reachable, checks, failing, pending, now, ready, recovery_threshold):
    incident = host["incident"]
    previous = incident["transitions"][-1] if incident else None
    old_kind = previous["kind"] if previous else None
    old_services = set(previous["downServices"]) if previous else set()
    removed = old_services - checks.keys()
    passing = host["passing"]
    if reachable:
        if old_kind == "host_unreachable" and passing.get("", 0) < recovery_threshold:
            return None
        kind = "service_degradation"
        down = {service for service in failing
                if old_kind == "host_unreachable" or service in old_services or ready(pending[service])}
        down.update(service for service in (old_services & checks.keys()) - failing
                    if passing.get(service, 0) < recovery_threshold)
    elif old_kind == "host_unreachable" or ready(pending[""]):
        kind = "host_unreachable"
        down = failing
    else:
        return None
    if not down:
        if not incident:
            return None
        kind = "monitoring_removed" if removed and not (old_services & checks.keys()) else "recovered"
    if kind == old_kind and down == old_services:
        return None
    if incident is None:
        started = pending[""][0] if kind == "host_unreachable" else min(pending[s][0] for s in down)
        incident = host["incident"] = {"id": uuid4().hex, "hostId": host_id, "startedAt": started,
                                       "endedAt": None, "transitions": []}
    change = {"at": now, "kind": kind, "downServices": sorted(down),
              "recoveredServices": sorted(old_services - down - removed)}
    if removed:
        change["removedServices"] = sorted(removed)
    if old_kind == "host_unreachable" and reachable:
        change["hostDowntimeSeconds"] = max(0, now - previous["unreachableSince"])
    if kind == "host_unreachable":
        change["unreachableSince"] = previous["unreachableSince"] if old_kind == kind else pending[""][0]
    incident["transitions"].append(change)
    incident["transitions"] = incident["transitions"][-HISTORY_LIMIT:]
    if not down:
        incident["endedAt"] = now
    return incident


def discord_embed(title, description, color, at, footer=None):
    embed = {"title": title, "description": description, "color": color,
             "timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")}
    if footer:
        embed["footer"] = {"text": footer}
    return {"allowed_mentions": {"parse": []}, "embeds": [embed]}


def discord_message(incident, peers, other_count):
    change = incident["transitions"][-1]
    kind = change["kind"]
    elapsed = max(0, change["at"] - incident["startedAt"])
    if "hostDowntimeSeconds" in change:
        title = "Host reachable again"
    else:
        title = {"host_unreachable": "Host unreachable", "service_degradation": "Service degradation",
                 "recovered": "Incident resolved", "monitoring_removed": "Incident closed"}[kind]
    lines = [f"Incident elapsed: {elapsed}s"]
    for field, label in (("downServices", "Affected" if kind == "host_unreachable" else "Still degraded"),
                         ("recoveredServices", "Recovered")):
        if change[field]:
            lines.append(f"{label}: {', '.join(change[field])}")
    if "hostDowntimeSeconds" in change:
        lines.append(f"Host downtime: {change['hostDowntimeSeconds']}s")
        if not change["downServices"]:
            lines.append("Still degraded: none")
    if "removedServices" in change:
        lines.append(f"Checks removed: {', '.join(change['removedServices'])}")
    if kind == "host_unreachable":
        duration = max(0, change["at"] - change["unreachableSince"])
        lines.append(f"Host unreachable for: {duration}s")
        if peers:
            lines.append(f"Other hosts reachable ({len(peers)}/{other_count}): {', '.join(peers)[:750]}")
        elif other_count:
            lines.append(f"Other hosts reachable: 0/{other_count}. A shared network outage is possible.")
        else:
            lines.append("No other hosts were expected online.")
    color = {"host_unreachable": 0xc0392b, "service_degradation": 0xb9770e,
             "recovered": 0x278354, "monitoring_removed": 0x65717e}[kind]
    return discord_embed(f"{incident['hostId']} | {title}", "\n".join(lines), color,
                         change["at"], f"Incident {incident['id']}")


def queue_notifications(state, changed, expected, reachable, now, recovery_threshold):
    group = state.get("sharedOutage")
    if group is None and len(expected) > 1 and not reachable and expected == changed.keys():
        starts = [incident["transitions"][-1]["unreachableSince"] for incident in changed.values()]
        group = state["sharedOutage"] = {"hosts": sorted(expected), "startedAt": min(starts)}
        names = ", ".join(group["hosts"])
        state["outbox"].append(discord_embed(
            "Monitor-side or shared network outage", f"All {len(expected)} expected hosts are unreachable.\n{names}",
            0xc0392b, now))

    covered = set(group["hosts"]) if group else set()
    for host_id, incident in changed.items():
        if host_id not in covered:
            state["outbox"].append(discord_message(incident, sorted(reachable - {host_id}),
                                                    len(expected - {host_id})))
    if not group:
        return
    active = covered & expected
    recovered = sorted(host for host in active
                       if state["hosts"][host]["passing"].get("", 0) >= recovery_threshold)
    still_down = sorted(active - set(recovered))
    if still_down:
        if not recovered:
            group.pop("partialRounds", None)
            return
        # Allow one extra round for staggered recoveries before closing the shared group
        # and handing remaining unreachable hosts back to individual tracking.
        group["partialRounds"] = group.get("partialRounds", 0) + 1
        if group["partialRounds"] < 2:
            return
    lines = [f"Elapsed: {max(0, now - group['startedAt'])}s"]
    if recovered:
        lines.append(f"Reachable again: {', '.join(recovered)}")
    if still_down:
        lines.append(f"Still unreachable: {', '.join(still_down)[:700]}")
    if covered - active:
        lines.append(f"No longer expected online: {', '.join(sorted(covered - active))}")
    degraded = []
    for host in recovered:
        incident = state["hosts"][host]["incident"]
        if incident:
            checks = ', '.join(incident["transitions"][-1]["downServices"])
            degraded.append(f"{host} ({checks})")
    if degraded:
        lines.append(f"Still degraded: {', '.join(degraded)[:700]}")
    title = ("Shared outage partial recovery" if still_down else
             "Shared outage recovery" if recovered else "Shared outage monitoring ended")
    color = 0xb9770e if still_down else 0x278354
    state["outbox"].append(discord_embed(title, "\n".join(lines), color, now))
    # The closing message does not say these hosts are down, so alert if they still are
    # when they are next expected online.
    for host_id in covered - active:
        host = state["hosts"].get(host_id)
        if host and host["incident"] and host["incident"]["transitions"][-1]["kind"] == "host_unreachable":
            host["alertWhenExpected"] = True
    state["sharedOutage"] = None


def record_round(state, config, observations, now, *, resumed, discord, watchdog):
    old_at = state.get("report", {}).get("health", {}).get("lastCompletedAt")
    interval = config["intervalSeconds"]
    continuous = resumed and old_at is not None and 0 < now - old_at <= longest_gap(config)
    if not continuous:
        for host in state["hosts"].values():
            host["pending"] = {}
            host["passing"] = {}
    moment = datetime.fromtimestamp(now, config["timezone"])
    scheduled = {key for key, spec in config["hosts"].items()
                 if spec["optional"] or expected_offline(spec["hours"], moment)}
    reachable = {key for key, checks in observations.items()
                 if any(status is not None for status in checks.values())}
    removed = state["hosts"].keys() - observations.keys()
    for key in removed:
        incident = state["hosts"].pop(key)["incident"]
        if incident:
            incident["endedAt"] = now
            incident["transitions"].append({"kind": "monitoring_removed", "at": now,
                                            "downServices": [], "recoveredServices": []})
            state["history"].append(incident)

    hosts = {}
    changed = {}
    recovery_threshold = config["recoveryThreshold"]
    for key, checks in observations.items():
        host = state["hosts"].setdefault(key, {"pending": {}, "incident": None, "spans": [],
                                              "scheduled": False})
        is_up, is_scheduled = key in reachable, key in scheduled
        update_uptime(host, now, old_at, is_up, is_scheduled, continuous)
        host["scheduled"] = is_scheduled
        failing = {service for service, code in checks.items() if code is None or not 200 <= code < 300}
        status = ("up" if not failing else "expected_offline" if is_scheduled else
                  "degraded" if is_up else "unreachable")
        hosts[key] = {"status": status, "reachable": is_up, "expectedOffline": is_scheduled,
                      "checks": checks, "uptime": uptime(host["spans"], now)}
        if is_scheduled:
            host["pending"] = {}
            host["passing"] = {}
            continue
        active_checks = failing if is_up else failing | {""}
        pending = {}
        for check in active_checks:
            since, count = host["pending"].get(check, (now, 0))
            pending[check] = [since, count + 1]
        host["pending"] = pending
        passed = checks.keys() - failing
        if is_up:
            passed.add("")
        previous_passes = host.get("passing", {})
        host["passing"] = {check: min(recovery_threshold, previous_passes.get(check, 0) + 1)
                           for check in passed}

        def ready(run):
            since, count = run
            return count >= config["failureThreshold"] and now - since >= config["graceSeconds"]

        incident = advance_incident(host, key, is_up, checks, failing, pending, now, ready, recovery_threshold)
        if incident is None and host.get("alertWhenExpected") and not is_up and ready(pending[""]):
            incident = host["incident"]
        if incident is None:
            continue
        host.pop("alertWhenExpected", None)
        if incident["endedAt"] is not None:
            state["history"].append(incident)
            host["incident"] = None
        changed[key] = incident

    if discord:
        queue_notifications(state, changed, observations.keys() - scheduled, reachable - scheduled,
                            now, recovery_threshold)
    else:
        state["sharedOutage"] = None

    excess = max(0, len(state["outbox"]) - QUEUE_LIMIT)
    if excess:
        del state["outbox"][:excess]
        state["dropped"] += excess
    state["history"] = state["history"][-HISTORY_LIMIT:]
    incidents = state["history"] + [entry["incident"] for entry in state["hosts"].values() if entry["incident"]]
    state["report"] = {"schemaVersion": 1, "health": {
        "lastCompletedAt": now, "staleAfterSeconds": 2 * interval, "intervalSeconds": interval,
        "watchdogConfigured": watchdog, "lastWatchdogSuccessAt": state["watchdogAt"],
        "discordConfigured": discord, "lastDiscordSuccessAt": state["discordAt"],
        "pendingNotifications": len(state["outbox"]), "droppedNotifications": state["dropped"],
    }, "windowSeconds": WINDOW, "hosts": hosts,
        "incidents": sorted(incidents, key=lambda incident: incident["startedAt"], reverse=True)}


def deliver(state, save, config, now, webhook, watchdog, request=request_status):
    timeout = config["timeoutSeconds"]
    health = state["report"]["health"]
    if watchdog:
        code, _, body = request(watchdog, timeout, read_body=True)
        if code is not None and 200 <= code < 300 and (
                urlsplit(watchdog).hostname != "hc-ping.com" or body.strip() == b"OK"):
            state["watchdogAt"] = health["lastWatchdogSuccessAt"] = now
            save()
        else:
            LOG.warning("Watchdog ping failed")
    if not webhook or now < state["retryAt"]:
        return
    for payload in state["outbox"][:8]:
        message = urllib.request.Request(webhook, data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json",
                                                  "User-Agent": DISCORD_USER_AGENT})
        code, headers, _ = request(message, timeout)
        if code is not None and 200 <= code < 300:
            del state["outbox"][0]
            state["discordAt"] = health["lastDiscordSuccessAt"] = now
            health["pendingNotifications"] = len(state["outbox"])
            state["retryAt"] = 0
            save()
        else:
            try:
                delay = float(headers.get("Retry-After", config["intervalSeconds"]))
            except (TypeError, ValueError):
                delay = config["intervalSeconds"]
            if not math.isfinite(delay) or delay < 0:
                delay = config["intervalSeconds"]
            state["retryAt"] = now + max(config["intervalSeconds"], delay)
            save()
            LOG.warning("Discord notification failed (HTTP status: %s)", code)
            break


def webhook_url(value):
    url = urlsplit(checked_url(value, ("https",)))
    query = [(k, v) for k, v in parse_qsl(url.query) if k != "wait"]
    return url._replace(query=urlencode([*query, ("wait", "true")])).geturl()


def run_round(state, path, config, webhook, watchdog, resumed):
    observations = probe_endpoints(config)
    now = int(time.time())
    record_round(state, config, observations, now, resumed=resumed,
                 discord=bool(webhook), watchdog=bool(watchdog))

    def save():
        save_state(path, state)

    save()
    deliver(state, save, config, now, webhook, watchdog)


def main():
    logging.basicConfig(level=logging.INFO)
    try:
        config = load_config(Path(os.environ["MISSION_CONTROL_MONITOR_CONFIG"]))
        path = Path(os.environ["MISSION_CONTROL_MONITOR_STATE"])
        webhook = os.environ.get("MISSION_CONTROL_DISCORD_WEBHOOK")
        watchdog = os.environ.get("MISSION_CONTROL_WATCHDOG_URL")
        webhook = webhook_url(webhook) if webhook else None
        watchdog = checked_url(watchdog, ("https",)) if watchdog else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        LOG.error("Invalid external monitor configuration or environment")
        return CONFIG_ERROR
    try:
        with path.with_suffix(path.suffix + ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = load_state(path)
            resumed = False
            while True:
                started = time.monotonic()
                run_round(state, path, config, webhook, watchdog, resumed)
                resumed = True
                time.sleep(max(0, config["intervalSeconds"] - (time.monotonic() - started)))
    except InvalidState:
        LOG.error("External monitor state is corrupt or incompatible")
        return CONFIG_ERROR
    except OSError:
        LOG.error("External monitor could not read, lock or persist its state")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
