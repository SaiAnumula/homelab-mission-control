#!/usr/bin/env python3
"""Dependency-free Mission Control telemetry agent for Linux hosts."""

import errno
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

MAX_HEALTH_WORKERS = 8
AGENT_TOKEN = os.environ.get("MISSION_CONTROL_AGENT_TOKEN", "").strip()


def resolve_interval_seconds(name, raw, default, minimum):
    """Parse an interval override in seconds, warning and using the default if it is unusable.

    A bad value must not raise: this runs at import, and a crash there makes the
    service manager restart the agent in a loop.
    """
    if raw is None or str(raw).strip() == "":
        return default
    try:
        val = float(raw)
    except (TypeError, ValueError):
        val = None
    if val is None or not math.isfinite(val) or val < minimum:
        print(f"{name}={raw!r} is not a number of at least {minimum:g} seconds; using {default:g}",
              file=sys.stderr, flush=True)
        return default
    return val


# SMART health changes slowly, and probing it every round keeps disks from sleeping.
SMART_INTERVAL_SECONDS = resolve_interval_seconds(
    "MISSION_CONTROL_SMART_INTERVAL", os.environ.get("MISSION_CONTROL_SMART_INTERVAL"), 600.0, 60.0,
)
SMART_STANDBY_EXIT = 3  # smartctl exit status for a drive it skipped because it was asleep
# Disks and partitions rarely change, so lsblk's device tree is reused between rounds.
LSBLK_INTERVAL_SECONDS = 120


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


# Disk pressure ceilings match the remediation playbook: 80% warning, 90%
# critical, evaluated for the root filesystem and every other tracked mount.
DISK_WARNING_PCT, DISK_CRITICAL_PCT = resolve_disk_thresholds(
    os.environ.get("MISSION_CONTROL_DISK_WARNING_PCT"),
    os.environ.get("MISSION_CONTROL_DISK_CRITICAL_PCT"),
)
_PREV_IO_SAMPLE = None  # (timestamp, rx_bytes, tx_bytes, read_bytes, write_bytes)
_PREV_CPU_SAMPLE = None  # (timestamp, total_jiffies, idle_jiffies)
_HEALTH_CACHE = {}  # device path -> (checked_at, status)
_LSBLK_CACHE = None  # (checked_at, lsblk block devices)
# Collection rounds are at least 10 s apart, so a shorter journal interval changes nothing.
BTRFS_JOURNAL_INTERVAL_SECONDS = resolve_interval_seconds(
    "MISSION_CONTROL_BTRFS_JOURNAL_INTERVAL", os.environ.get("MISSION_CONTROL_BTRFS_JOURNAL_INTERVAL"), 60.0, 10.0,
)
_BTRFS_STATE_LOCK = threading.Lock()
_BTRFS_STATE = None  # mount -> {"errors": {...}, "last_error_at": str | None}
_BTRFS_JOURNAL_CACHE = None  # (checked_at_monotonic, {kernel_device_name: iso_timestamp})


def code_hash():
    """Return the start of this file's SHA-256, read once when the agent starts.

    Hashing at startup reports the code that is running, even if the file on
    disk is replaced later without a restart.
    """
    try:
        return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]
    except OSError:
        return None


AGENT_HASH = code_hash()


def read(path, default=""):
    try:
        return Path(path).read_text(errors="replace").strip()
    except (OSError, PermissionError):
        return default


def cpu_sample():
    """Return the machine's (total, idle) jiffies, or (0, 0) when unreadable."""
    return parse_proc_stat(read("/proc/stat")).get("cpu", (0, 0))


def cpu_usage():
    """Return average CPU use since the previous collection.

    Rounds are at least 10 s apart, so the delta covers the whole interval
    without blocking. The first round, or one after a long gap, falls back to
    a 120 ms live sample.
    """
    global _PREV_CPU_SAMPLE
    now = time.monotonic()
    total, idle = cpu_sample()
    previous = _PREV_CPU_SAMPLE
    if previous is None or not 0.5 <= now - previous[0] <= 60:
        previous = (now, total, idle)
        time.sleep(0.12)
        now = time.monotonic()
        total, idle = cpu_sample()
    _PREV_CPU_SAMPLE = (now, total, idle)
    elapsed = total - previous[1]
    return round(100 * (1 - ((idle - previous[2]) / elapsed))) if elapsed > 0 else 0


def meminfo():
    """Return /proc/meminfo values in bytes."""
    values = {}
    for line in read("/proc/meminfo").splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        parts = value.strip().split()
        if parts and parts[0].isdigit():
            values[key] = int(parts[0]) * 1024
    return values


def memory():
    values = meminfo()
    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable", 0)
    used_pct = round(100 * (total - available) / total) if total else 0
    return total, used_pct


def installed_memory_label(total_bytes):
    """Present Linux's slightly reduced MemTotal as installed RAM capacity."""
    gib = total_bytes / 1073741824
    standard_sizes = [1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384, 512, 768, 1024]
    nearest = min(standard_sizes, key=lambda size: abs(size - gib))
    value = nearest if abs(nearest - gib) / max(nearest, 1) <= 0.1 else round(gib)
    return f"{value} GB"


@cache
def cpu_details():
    model = "Unknown CPU"
    physical = set()
    current_physical = current_core = None
    for line in read("/proc/cpuinfo").splitlines() + [""]:
        if line.startswith("model name"):
            model = line.split(":", 1)[1].strip()
        elif line.startswith("physical id"):
            current_physical = line.split(":", 1)[1].strip()
        elif line.startswith("core id"):
            current_core = line.split(":", 1)[1].strip()
        elif not line and current_core is not None:
            physical.add((current_physical, current_core))
            current_physical = current_core = None
    threads = os.cpu_count() or 0
    cores = len(physical) or threads
    return model, f"{cores}C / {threads}T"


def clean_gpu_name(raw_name):
    """Reduce verbose PCI descriptions to the useful consumer GPU model."""
    bracketed = re.findall(r"\[([^]]+)]", raw_name)
    for candidate in reversed(bracketed):
        if re.search(r"Radeon|GeForce|Arc\s|UHD Graphics|Iris|HD Graphics", candidate, re.IGNORECASE):
            return candidate
    cleaned = re.sub(r"^.*?(?:VGA compatible controller|3D controller)(?:\s*\[[^]]+])?:?\s*", "", raw_name)
    cleaned = re.sub(r"^(?:Advanced Micro Devices, Inc\.\s*)?\[AMD/ATI]\s*", "", cleaned)
    cleaned = re.sub(r"^NVIDIA Corporation\s*", "", cleaned)
    return cleaned.strip() or "Integrated / unavailable"


def nvidia_smi():
    """Return the first NVIDIA GPU's name, load and VRAM bytes from one nvidia-smi call.

    Returns {} without nvidia-smi or on failure; fields it cannot read are None.
    """
    if not shutil.which("nvidia-smi"):
        return {}
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, errors="replace", timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    lines = result.stdout.splitlines()
    if result.returncode != 0 or not lines:
        return {}
    # The name comes first and may itself contain commas.
    parts = [part.strip() for part in lines[0].rsplit(",", 3)]
    if len(parts) != 4:
        return {}

    def number(text):
        try:
            return float(text)
        except ValueError:
            return None  # "[N/A]" or "[Not Supported]"

    load, used, total = (number(part) for part in parts[1:])
    return {
        "name": parts[0] or None,
        "load": round(load) if load is not None else None,
        "vram_used": int(used * 1024 * 1024) if used is not None else None,
        "vram_total": int(total * 1024 * 1024) if total is not None else None,
    }


def gpu_metrics(nvidia=None):
    """Return (load_percent, vram_used_bytes, vram_total_bytes), each possibly None.

    If nvidia-smi reads a GPU, all three values are its own, to match the name
    gpu_details() reports. Otherwise they come from Linux sysfs (AMD). Pass an
    earlier nvidia_smi() result to reuse it.
    """
    if nvidia is None:
        nvidia = nvidia_smi()
    if nvidia:
        return nvidia["load"], nvidia["vram_used"], nvidia["vram_total"]
    load = None
    for metric in Path("/sys/class/drm").glob("card[0-9]*/device/gpu_busy_percent"):
        try:
            load = round(float(metric.read_text(errors="replace").strip()))
            break
        except OSError as error:
            if getattr(error, "errno", None) == errno.EBUSY:
                load = 0
                break
        except ValueError:
            pass
    used = total = None
    for card in Path("/sys/class/drm").glob("card[0-9]*/device"):
        used_p = card / "mem_info_vram_used"
        total_p = card / "mem_info_vram_total"
        if used_p.exists() and total_p.exists():
            try:
                card_used = int(used_p.read_text(errors="replace").strip())
                card_total = int(total_p.read_text(errors="replace").strip())
            except (OSError, ValueError):
                continue
            if card_total > 0:
                used, total = card_used, card_total
                break
    return load, used, total


def vram_percent(used, total):
    """Return VRAM use as a whole percentage, or None when either reading is missing."""
    return round(100 * used / total) if used is not None and total else None


def vram_capacity_label(used, total):
    """Return "used / total GB", only the total when use is unknown, or None without a total."""
    if not total:
        return None
    total_label = f"{total / 1073741824:.0f} GB"
    return total_label if used is None else f"{used / 1073741824:.1f} / {total_label}"


@cache
def pci_gpu_name():
    """Return the first display controller lspci lists, or None.

    The hardware cannot change while the agent runs, so the answer is cached.
    A failed lspci raises instead, which ``cache`` does not store, so the next
    round tries again.
    """
    if not shutil.which("lspci"):
        return None
    result = subprocess.run(["lspci", "-nn"], capture_output=True, text=True, errors="replace", timeout=3)
    for line in result.stdout.splitlines():
        if "VGA compatible controller" in line or "3D controller" in line:
            return clean_gpu_name(line)
    if result.returncode:
        raise OSError(f"lspci exited with status {result.returncode}")
    return None


def gpu_details():
    """Return (model, load_percent, vram_used_bytes, vram_total_bytes)."""
    configured_name = os.environ.get("MISSION_CONTROL_GPU_NAME", "").strip()
    nvidia = nvidia_smi()
    model = nvidia.get("name")
    if not model:
        try:
            model = pci_gpu_name()
        except (OSError, subprocess.TimeoutExpired):
            model = None
    return (configured_name or model or "Integrated / unavailable", *gpu_metrics(nvidia))


def decimal_capacity(size_bytes):
    if size_bytes >= 1_000_000_000_000:
        value, unit = size_bytes / 1_000_000_000_000, "TB"
    else:
        value, unit = size_bytes / 1_000_000_000, "GB"
    precision = 0 if value >= 10 or math.isclose(value, round(value), abs_tol=0.05) else 1
    return f"{value:.{precision}f} {unit}"


def drive_health(path):
    """Return a conservative SMART status without ever requiring elevated access.

    Health is best-effort: ``unavailable`` means the SMART result could not be
    read (not that the drive is failing). ``standby`` means smartctl skipped a
    sleeping drive instead of spinning it up. Genuine transport failures
    propagate to the caller so a concurrent collector can count them without
    killing the rest of the payload.
    """
    smartctl = shutil.which("smartctl")
    if not smartctl:
        return "unavailable"
    command = [smartctl, "-n", f"standby,{SMART_STANDBY_EXIT}", "-H", "-j", path]
    if os.environ.get("MISSION_CONTROL_SMARTCTL_SUDO", "").lower() in ("1", "true", "yes"):
        command = ["sudo", "-n", *command]
    try:
        result = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=4)
        payload = json.loads(result.stdout or "{}")
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"SMART health check timed out for {path}") from error
    except json.JSONDecodeError as error:
        raise RuntimeError(f"SMART health check returned invalid data for {path}") from error
    if result.returncode == SMART_STANDBY_EXIT:
        return "standby"
    if not isinstance(payload, dict):
        return "unavailable"
    passed = payload.get("smart_status", {}).get("passed")
    # smartctl ORs its failure bit (8) with command-error bits (1, 2, 4), so a
    # dying disk must be recognized before those bits mean "unavailable".
    if passed is False:
        return "failing"
    if result.returncode & 7:
        return "unavailable"
    critical = payload.get("nvme_smart_health_information_log", {}).get("critical_warning")
    if isinstance(critical, int) and not isinstance(critical, bool) and critical:
        return "warning"
    if passed is True or (type(critical) is int and critical == 0):
        return "healthy"
    return "unavailable"


def collect_drive_health(devices):
    """Return each disk's SMART health, probing only disks whose result is due.

    Health is the slow part of ``storage_details()``: each probe can burn its
    full four-second timeout, and a stalled disk in a large RAID used to
    stretch the whole stats round past the dashboard's own 4 s fetch timeout,
    which then marked the *healthy* node offline. Workers are capped like the
    dashboard aggregator so probe time stays bounded by the slowest disk, not
    the sum of all disks, and one bad probe is reported as ``unavailable``
    instead of tearing down the payload for every other drive.

    Each result is reused for ``SMART_INTERVAL_SECONDS``. A drive that is
    asleep keeps its last known result until a later probe finds it awake.
    """
    global _HEALTH_CACHE
    if not devices:
        return {}
    paths = [device.get("device", "") for device in devices]
    now = time.monotonic()
    cache = {path: _HEALTH_CACHE[path] for path in paths if path in _HEALTH_CACHE}
    due = [path for path in dict.fromkeys(paths)
           if path not in cache or now - cache[path][0] >= SMART_INTERVAL_SECONDS]
    if due:
        with ThreadPoolExecutor(max_workers=min(len(due), MAX_HEALTH_WORKERS)) as pool:
            futures = [pool.submit(drive_health, path) for path in due]
            for path, future in zip(due, futures):
                try:
                    status = future.result()
                except Exception:
                    status = "unavailable"
                if status == "standby":
                    status = cache[path][1] if path in cache else "unavailable"
                cache[path] = (now, status)
    _HEALTH_CACHE = cache
    return {path: cache[path][1] for path in paths}


def _walk_devices(devices):
    for device in devices:
        yield device
        yield from _walk_devices(device.get("children", []))


def disk_usage_status(usage):
    """Classify a drive's used percentage against the disk pressure ceilings.

    ``None`` means usage is unknown (an unmounted drive); it is never mapped
    onto a pass/fail class, mirroring how unknown SMART health stays
    ``unavailable`` instead of healthy.
    """
    if usage is None:
        return None
    if usage >= DISK_CRITICAL_PCT:
        return "critical"
    if usage >= DISK_WARNING_PCT:
        return "warning"
    return "ok"


def disk_usage_percent(totals):
    """Return the used percentage of a ``shutil.disk_usage`` result, as ``df`` reports it.

    Blocks reserved for root (about 5% on ext4) count in ``total`` but are
    neither ``used`` nor ``free``; leaving them out of the denominator makes a
    full disk read 100% instead of about 95%.
    """
    capacity = totals.used + totals.free
    return math.ceil(100 * totals.used / capacity) if capacity else 0


PRESSURE_RANK = {None: -1, "ok": 0, "warning": 1, "critical": 2}


def _is_boot_mount(mount):
    return mount in ("/boot", "/efi") or mount.startswith("/boot/")


def block_devices():
    """Return lsblk's device tree, reused for ``LSBLK_INTERVAL_SECONDS``.

    A failed lsblk returns None and is not cached, so the next round retries.
    Usage and SMART health are read fresh by the caller on their own schedules.
    """
    global _LSBLK_CACHE
    now = time.monotonic()
    if _LSBLK_CACHE is not None and now - _LSBLK_CACHE[0] < LSBLK_INTERVAL_SECONDS:
        return _LSBLK_CACHE[1]
    try:
        result = subprocess.run(
            ["lsblk", "--json", "--bytes", "--paths", "--output",
             "NAME,TYPE,SIZE,FSTYPE,MOUNTPOINTS,MODEL,TRAN"],
            capture_output=True, text=True, errors="replace", timeout=4,
        )
        payload = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None
    devices = payload.get("blockdevices") if isinstance(payload, dict) else None
    if not isinstance(devices, list) or (result.returncode and not devices):
        return None
    _LSBLK_CACHE = (now, devices)
    return devices


def root_filesystem_drive():
    """Describe the root filesystem as a drive, for hosts whose disks lsblk cannot list."""
    disk = shutil.disk_usage("/")
    usage = disk_usage_percent(disk)
    return {
        "name": "Root filesystem", "device": "/", "model": "",
        "capacity": decimal_capacity(disk.total), "size_bytes": disk.total,
        "mount": "/", "used_bytes": disk.used,
        "usage": usage, "usage_status": disk_usage_status(usage),
        "health": "unavailable", "primary": True,
    }


def root_filesystem_fallback():
    """Return the root filesystem as a drive, unless `/` is read-only."""
    # A read-only image root, as on ostree systems, is full by design.
    if os.statvfs("/").f_flag & os.ST_RDONLY:
        return []
    return [root_filesystem_drive()]


def storage_details():
    """Return physical disks, with the root filesystem's disk listed first.

    A host without lsblk or physical disks (a container, for example) reports
    its writable root filesystem instead, and one whose root matches no listed
    disk (ZFS, LXC) reports both unless `/` is read-only. A failed lsblk
    reports no drives, so a brief failure does not swap the drive list.
    """
    if not shutil.which("lsblk"):
        return root_filesystem_fallback()
    devices = block_devices()
    if devices is None:
        return []
    candidate_drives = []
    for disk in devices:
        if disk.get("type") != "disk" or disk.get("name", "").startswith(("/dev/loop", "/dev/zram")):
            continue
        descendants = list(_walk_devices(disk.get("children", [])))
        mountpoints = []
        for item in [disk, *descendants]:
            mountpoints.extend(mount for mount in (item.get("mountpoints") or []) if mount and mount != "[SWAP]")
        mountpoints = sorted(set(mountpoints), key=lambda mount: (mount != "/", len(mount), mount))
        candidate_drives.append({
            "name": Path(disk.get("name", "")).name, "device": disk.get("name", ""),
            "model": (disk.get("model") or "").strip(),
            "capacity": decimal_capacity(int(disk.get("size") or 0)),
            "size_bytes": int(disk.get("size") or 0),
            "mount": "/" if "/" in mountpoints else (mountpoints[0] if mountpoints else None),
            "primary": "/" in mountpoints, "mountpoints": mountpoints,
        })
    if not candidate_drives:
        return root_filesystem_fallback()
    health = collect_drive_health(candidate_drives)
    for candidate in candidate_drives:
        measured = []
        for mount in candidate.pop("mountpoints"):
            try:
                totals = shutil.disk_usage(mount)
            except OSError:
                continue
            usage = disk_usage_percent(totals)
            measured.append((mount, totals.used, usage, disk_usage_status(usage)))
        # Small fixed-size boot partitions sit near full by design; skip them
        # unless they are all the disk has.
        measured = [m for m in measured if not _is_boot_mount(m[0])] or measured
        # Show the main mount unless another partition is under more pressure:
        # a full /home must not hide behind a roomy /.
        shown = measured[0] if measured else (candidate["mount"], None, None, None)
        for entry in measured[1:]:
            if PRESSURE_RANK[entry[3]] > PRESSURE_RANK[shown[3]]:
                shown = entry
        candidate["mount"], candidate["used_bytes"], candidate["usage"], candidate["usage_status"] = shown
        candidate["health"] = health.get(candidate["device"], "unavailable")
    if not any(drive["primary"] for drive in candidate_drives):
        candidate_drives.extend(root_filesystem_fallback())
    return sorted(candidate_drives, key=lambda drive: (not drive["primary"], drive["name"]))


DOCKER_SOCKET = "/var/run/docker.sock"
DOCKER_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class UnixHTTPConnection(http.client.HTTPConnection):
    """HTTP over a Unix socket, which is how the Docker daemon listens locally."""

    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.socket_path = path

    def connect(self):
        # close() releases this socket even when connect() fails.
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.socket_path)


def docker_socket_path():
    host = os.environ.get("DOCKER_HOST", "").strip()
    if host.startswith("unix://"):
        return host.removeprefix("unix://") or DOCKER_SOCKET
    return DOCKER_SOCKET


def docker_installed():
    return bool(shutil.which("docker")) or os.path.exists(docker_socket_path())


def container_health(state, status):
    """Read health from Docker's status text, e.g. "Up 2 hours (healthy)"."""
    if "(healthy)" in status:
        return "healthy"
    if "(unhealthy)" in status:
        return "unhealthy"
    if "(health: starting)" in status:
        return "starting"
    # A running container Docker never probed (no HEALTHCHECK in its image)
    # must not read as verified-healthy; unknown stays visibly unverified
    # instead of degrading the device.
    return "no_healthcheck" if state == "running" else None


def docker_containers():
    """Return containers, or raise when an installed Docker cannot be read.

    A host without Docker is a supported configuration and yields an empty
    list. Docker that is installed but unreachable, slow or answering with
    malformed data raises ``RuntimeError`` with a fixed, sanitized message so
    the stats payload can distinguish a broken collector from an empty host
    instead of showing the same healthy green as a genuinely idle machine.
    The daemon's API is read straight from its socket, so no ``docker ps``
    process is spawned each round.
    """
    if not docker_installed():
        return []
    connection = UnixHTTPConnection(docker_socket_path(), timeout=4)
    try:
        connection.request("GET", "/containers/json?all=1")
        response = connection.getresponse()
        # An oversized answer is cut off here and then fails to parse.
        body = response.read(DOCKER_MAX_RESPONSE_BYTES)
    except TimeoutError as error:
        raise RuntimeError("Docker status check timed out") from error
    except (OSError, http.client.HTTPException) as error:
        raise RuntimeError("Docker status check failed") from error
    finally:
        connection.close()
    if response.status != 200:
        raise RuntimeError("Docker status check failed")
    try:
        items = json.loads(body)
    except ValueError as error:
        raise RuntimeError("Docker status check returned invalid data") from error
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise RuntimeError("Docker status check returned invalid data")
    containers = []
    for item in items:
        raw_names = item.get("Names")
        names = [str(name).removeprefix("/") for name in raw_names] if isinstance(raw_names, list) else []
        state = str(item.get("State") or "unknown").lower()
        status = str(item.get("Status") or "")
        containers.append({
            # Legacy --link aliases look like "other/alias"; docker ps hides them too.
            "name": next((name for name in names if "/" not in name), "unknown"),
            "state": state,
            "status": status,
            "health": container_health(state, status),
        })
    return containers


BTRFS_ERROR_KEYS = ("corruption_errs", "read_io_errs", "write_io_errs", "flush_io_errs", "generation_errs")
BTRFS_JOURNAL_PATTERN = r"btrfs.*(csum|corrupt|i/o error|read error|write error|flush error|generation|dev.*err)"
BTRFS_JOURNAL_LIMIT = 1000
# "BTRFS error (device sda1): ...", "(device sda1: state EA)" before 6.3,
# "(device sda1 state EA)" after, and "BTRFS: error (device sda1 state A) in func:..."
# from the transaction-abort path.
BTRFS_KERNEL_MESSAGE = re.compile(r"BTRFS:? (\w+) \(device ([^\s:)]+)[^)]*\)(?:: | in )(.*)", re.DOTALL)


def _btrfs_state_path():
    override = os.environ.get("MISSION_CONTROL_BTRFS_STATE_FILE", "").strip()
    if override:
        return Path(override)
    cache_home = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return cache_home / "mission-control" / "btrfs-state.json"


def _load_btrfs_state():
    global _BTRFS_STATE
    if _BTRFS_STATE is not None:
        return _BTRFS_STATE
    state = {}
    try:
        raw = json.loads(_btrfs_state_path().read_text(errors="replace"))
        if isinstance(raw, dict):
            state = raw
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    _BTRFS_STATE = state
    return _BTRFS_STATE


def _save_btrfs_state(state):
    path = _btrfs_state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        os.replace(tmp, path)
    except OSError:
        pass


def parse_btrfs_journal(stdout):
    """Map kernel device names to the newest Btrfs error time in ``journalctl -o json`` output."""
    newest = {}
    for line in stdout.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        message = entry.get("MESSAGE")
        raw_us = str(entry.get("__REALTIME_TIMESTAMP", ""))
        match = BTRFS_KERNEL_MESSAGE.match(message) if isinstance(message, str) else None
        if not match or not raw_us.isdigit():
            continue
        level, device, text = match.groups()
        # Every mount repeats the lifetime counters at info level; the same line
        # at error level is printed when a counter actually climbs.
        if level == "info" and text.startswith("bdev ") and " errs: " in text:
            continue
        newest[device] = max(newest.get(device, 0), int(raw_us))
    return {
        device: datetime.fromtimestamp(raw_us / 1_000_000, tz=timezone.utc).isoformat()
        for device, raw_us in newest.items()
    }


def _btrfs_journal_errors():
    """Return the newest kernel-logged Btrfs error time per device, rechecked once per interval."""
    global _BTRFS_JOURNAL_CACHE
    now = time.monotonic()
    if _BTRFS_JOURNAL_CACHE is not None and now - _BTRFS_JOURNAL_CACHE[0] < BTRFS_JOURNAL_INTERVAL_SECONDS:
        return _BTRFS_JOURNAL_CACHE[1]
    binary = shutil.which("journalctl")
    errors = {}
    if binary:
        try:
            result = subprocess.run(
                [
                    binary, "-k", "--no-pager", "--case-sensitive=false",
                    "-g", BTRFS_JOURNAL_PATTERN, "-n", str(BTRFS_JOURNAL_LIMIT),
                    "--output=json", "--output-fields=MESSAGE",
                ],
                capture_output=True, text=True, errors="replace", timeout=2,
            )
            if result.returncode == 0:
                errors = parse_btrfs_journal(result.stdout)
        except (OSError, subprocess.TimeoutExpired, ValueError, OverflowError):
            errors = {}
    _BTRFS_JOURNAL_CACHE = (now, errors)
    return errors


def _btrfs_last_journal_error_at(device):
    """Return the ISO-8601 UTC time of the newest Btrfs error the kernel logged for ``device``, or None."""
    # The kernel names the block device ("dm-0"), not the /dev/mapper alias /proc/mounts shows.
    return _btrfs_journal_errors().get(os.path.basename(os.path.realpath(device)))


def _iso_to_epoch(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _track_btrfs_error_time(mount, device, errors, total, now_iso=None):
    """Track when a Btrfs mount's error counters last climbed or logged an error."""
    with _BTRFS_STATE_LOCK:
        state = _load_btrfs_state()
        prev = state.get(mount) if isinstance(state.get(mount), dict) else None
        if errors is None:
            return prev.get("last_error_at") if prev else None
        if total == 0:
            next_entry = {"errors": dict(errors), "last_error_at": None}
            if prev != next_entry:
                state[mount] = next_entry
                _save_btrfs_state(state)
            return None

        last_error_at = prev.get("last_error_at") if prev else None
        prev_errors = prev.get("errors") if prev else None
        if isinstance(prev_errors, dict) and any(
            errors.get(key, 0) > prev_errors.get(key, 0) for key in BTRFS_ERROR_KEYS
        ):
            last_error_at = now_iso or datetime.now(timezone.utc).isoformat()

        journal_ts = _btrfs_last_journal_error_at(device)
        journal_epoch = _iso_to_epoch(journal_ts)
        last_epoch = _iso_to_epoch(last_error_at)
        if journal_epoch is not None and (last_epoch is None or journal_epoch > last_epoch):
            last_error_at = journal_ts

        next_entry = {"errors": dict(errors), "last_error_at": last_error_at}
        if prev != next_entry:
            state[mount] = next_entry
            _save_btrfs_state(state)
        return last_error_at


def _unescape_mount(path):
    """Decode the octal escapes /proc/mounts uses for special characters."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), path)


def btrfs_mounts():
    """Return one ``(mount point, device)`` pair per Btrfs device, root filesystem first.

    Subvolume mounts of one device report identical device stats, so only the
    first mount point of each device is kept and probed.
    """
    mounts = {}
    for line in read("/proc/mounts").splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[2] == "btrfs" and parts[0] not in mounts:
            mounts[parts[0]] = _unescape_mount(parts[1])
    return sorted(
        ((mount, device) for device, mount in mounts.items()),
        key=lambda pair: (pair[0] != "/", pair[0]),
    )


def parse_btrfs_device_stats(stdout):
    """Sum the known device-stat counters across every device of one mount.

    Returns ``None`` when the output holds none of the expected counters, so
    malformed or empty output reads as unavailable instead of a clean zero.
    """
    totals = dict.fromkeys(BTRFS_ERROR_KEYS, 0)
    seen = False
    for line in stdout.splitlines():
        match = re.match(r"\[[^]]+\]\.(\w+)(?:\s+|:\s*)(\d+)$", line.strip())
        if match and match.group(1) in totals:
            totals[match.group(1)] += int(match.group(2))
            seen = True
    return totals if seen else None


def btrfs_device_stats():
    """Return per-mount Btrfs error counters, or None without Btrfs mounts.

    ``btrfs device stats`` reads cached kernel counters through an ioctl, so
    the collector never requires root, and it never raises: a missing binary,
    an unreadable mount, a timeout or malformed output reports ``unavailable``
    for that mount instead of failing the stats round. Probes run concurrently
    so one hung mount cannot stretch the round, and a host without Btrfs
    reports ``None`` so non-Btrfs machines carry no dead weight in the
    payload. SMART reports a dying disk; these counters report a filesystem
    whose errors are climbing on an otherwise healthy disk.
    """
    mounts = btrfs_mounts()
    if not mounts:
        return None
    binary = shutil.which("btrfs")

    def probe(mount):
        if not binary:
            return None
        try:
            result = subprocess.run(
                [binary, "device", "stats", mount],
                capture_output=True, text=True, errors="replace", timeout=3,
            )
            if result.returncode:
                return None
            return parse_btrfs_device_stats(result.stdout)
        except (OSError, subprocess.TimeoutExpired):
            return None

    with ThreadPoolExecutor(max_workers=min(len(mounts), MAX_HEALTH_WORKERS)) as pool:
        probes = list(pool.map(probe, (mount for mount, _device in mounts)))
    results = []
    for (mount, device), errors in zip(mounts, probes):
        total = None if errors is None else sum(errors.values())
        last_error_at = _track_btrfs_error_time(mount, device, errors, total)
        results.append({
            "mount": mount,
            "status": "unavailable" if total is None else ("errors" if total else "ok"),
            "errors": errors,
            "total_errors": total,
            "last_error_at": last_error_at,
        })
    return results


def _sysfs_degrees(path):
    """Read a sysfs temperature (millidegrees, or degrees on some drivers) as
    whole degrees Celsius, or None when unreadable or implausible."""
    try:
        raw = path.read_text(errors="replace").strip()
    except OSError:
        return None
    if not raw.lstrip("-").isdigit():
        return None
    value = int(raw)
    degrees = round(value / 1000) if abs(value) > 200 else value
    return degrees if 0 <= degrees <= 135 else None


CPU_HWMON_DRIVERS = frozenset({"coretemp", "k8temp", "k10temp", "zenpower", "via_cputemp"})


@cache
def temperature_sensors():
    """Return sysfs temperature files in the order they should be tried.

    CPU-like thermal zones come first, then hwmon inputs from CPU drivers. Other
    sensors, such as an SSD, Wi-Fi card or motherboard, are left out.
    Sensors are fixed once drivers load, so discovery runs once instead of
    globbing sysfs on every one-second live round.
    """
    zones = []
    for zone in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
        type_path = zone / "type"
        try:
            z_type = type_path.read_text(errors="replace").strip().lower() if type_path.exists() else ""
        except OSError:
            continue
        if any(k in z_type for k in ("pkg", "core", "cpu", "k10", "soc")):
            zones.append(zone / "temp")
    inputs = []
    for path in Path("/sys/class/hwmon").glob("hwmon*/temp*_input"):
        try:
            driver = (path.parent / "name").read_text(errors="replace").strip()
        except OSError:
            continue
        if driver in CPU_HWMON_DRIVERS:
            inputs.append(path)
    # temp1 is the package or control temperature; length first puts it ahead of temp10.
    inputs.sort(key=lambda path: (path.parent.name, len(path.name), path.name))
    return (*zones, *inputs)


def system_temperature():
    """Return CPU/package temperature in degrees Celsius, or None."""
    for path in temperature_sensors():
        degrees = _sysfs_degrees(path)
        if degrees is not None:
            return degrees
    return None


def format_rate(bytes_per_sec):
    if bytes_per_sec >= 1_000_000_000:
        return f"{bytes_per_sec / 1_000_000_000:.1f} GB/s"
    if bytes_per_sec >= 1_000_000:
        return f"{bytes_per_sec / 1_000_000:.1f} MB/s"
    if bytes_per_sec >= 1_000:
        return f"{bytes_per_sec / 1_000:.0f} KB/s"
    return f"{int(bytes_per_sec)} B/s"


def sample_net_bytes():
    rx, tx = 0, 0
    for line in read("/proc/net/dev").splitlines():
        if ":" not in line:
            continue
        iface, data = line.split(":", 1)
        name = iface.strip()
        if name.startswith(("lo", "docker", "veth", "br-")):
            continue
        parts = data.split()
        if len(parts) >= 9:
            try:
                rx += int(parts[0])
                tx += int(parts[8])
            except ValueError:
                pass
    return rx, tx


def sample_disk_bytes():
    read_b, write_b = 0, 0
    for line in read("/proc/diskstats").splitlines():
        parts = line.split()
        if len(parts) >= 14:
            dev = parts[2]
            if (dev.startswith(("sd", "vd", "hd")) and dev[-1].isalpha()) or (dev.startswith("nvme") and "p" not in dev) or (dev.startswith("mmcblk") and "p" not in dev):
                try:
                    read_b += int(parts[5]) * 512
                    write_b += int(parts[9]) * 512
                except ValueError:
                    pass
    return read_b, write_b


def io_rates():
    global _PREV_IO_SAMPLE
    now = time.monotonic()
    cur_rx, cur_tx = sample_net_bytes()
    cur_dr, cur_dw = sample_disk_bytes()
    if _PREV_IO_SAMPLE is not None:
        prev_time, prev_rx, prev_tx, prev_dr, prev_dw = _PREV_IO_SAMPLE
        elapsed = now - prev_time
        if 0.5 <= elapsed <= 60:
            _PREV_IO_SAMPLE = (now, cur_rx, cur_tx, cur_dr, cur_dw)
            return (
                format_rate(max(0, (cur_rx - prev_rx) / elapsed)),
                format_rate(max(0, (cur_tx - prev_tx) / elapsed)),
                format_rate(max(0, (cur_dr - prev_dr) / elapsed)),
                format_rate(max(0, (cur_dw - prev_dw) / elapsed)),
            )
    _PREV_IO_SAMPLE = (now, cur_rx, cur_tx, cur_dr, cur_dw)
    return ("0 B/s", "0 B/s", "0 B/s", "0 B/s")


def monitored_services():
    """Read service states concurrently; a failed check stays visibly unknown."""
    configured = os.environ.get("MISSION_CONTROL_SERVICES")
    # Nobody asked for the default unit, so a machine without systemd is not a failed check.
    if configured is None and not os.path.isdir("/run/systemd/system"):
        return []
    names = list(dict.fromkeys(item.strip() for item in (
        "palworld.service" if configured is None else configured
    ).split(",") if item.strip()))

    def check(name):
        fallback = {"id": name, "name": name.removesuffix(".service").title(),
                    "state": "unknown", "detail": "check unavailable"}
        try:
            result = subprocess.run(
                ["systemctl", "show", "--property=LoadState,ActiveState,SubState,Description", "--", name],
                capture_output=True, text=True, errors="replace", timeout=3,
            )
            if result.returncode:
                return fallback
            fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
            if fields.get("LoadState") == "not-found":
                return None
            if fields.get("LoadState") != "loaded":
                return fallback
            return {"id": name, "name": fields.get("Description") or fallback["name"],
                    "state": fields.get("ActiveState", "unknown"),
                    "detail": fields.get("SubState", "unknown")}
        except FileNotFoundError:
            return None if configured is None else fallback
        except (OSError, subprocess.TimeoutExpired):
            return fallback

    if not names:
        return []
    with ThreadPoolExecutor(max_workers=min(len(names), 8)) as pool:
        return [service for service in pool.map(check, names) if service is not None]


LIVE_TTL_SECONDS = 0.75
MAX_LIVE_PROCESSES = 8


def parse_proc_stat(text):
    """Return {"cpu": (total, idle), "cpu0": ...} jiffy counters from /proc/stat."""
    counters = {}
    for line in text.splitlines():
        if not line.startswith("cpu"):
            continue
        parts = line.split()
        # user..steal only: guest time is already counted inside user.
        fields = [int(value) for value in parts[1:9] if value.isdigit()]
        if len(fields) >= 4:
            counters[parts[0]] = (sum(fields), fields[3] + (fields[4] if len(fields) > 4 else 0))
    return counters


def busy_percent(before, after):
    total = after[0] - before[0]
    idle = after[1] - before[1]
    return round(min(100, max(0, 100 * (1 - idle / total)))) if total > 0 else 0


def sample_processes():
    """Return {pid: (name_bytes, cpu_jiffies, rss_pages)} for every readable process.

    Names stay undecoded: only the few ranked by top_processes() are decoded.
    """
    processes = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return processes
    for pid in entries:
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/stat", "rb") as handle:
                raw = handle.read()
        except OSError:
            continue
        # The command name may itself contain spaces and parentheses.
        start, end = raw.find(b"("), raw.rfind(b")")
        fields = raw[end + 2:].split() if 0 <= start < end else []
        if len(fields) < 22:
            continue
        try:
            processes[int(pid)] = (raw[start + 1:end], int(fields[11]) + int(fields[12]), int(fields[21]))
        except ValueError:
            continue
    return processes


def load_average():
    parts = read("/proc/loadavg").split()[:3]
    try:
        return [float(value) for value in parts] if len(parts) == 3 else None
    except ValueError:
        return None


def top_processes(previous, current, total_jiffies, memory_total, page_size):
    """Rank processes by CPU share of the whole machine since the previous sample."""
    ranked = []
    if total_jiffies <= 0:
        return ranked
    for pid, (name, jiffies, rss) in current.items():
        before = previous.get(pid)
        # A reused PID under another name is a different process.
        if before is None or before[0] != name or jiffies <= before[1]:
            continue
        ranked.append({
            "pid": pid,
            "name": name.decode(errors="replace")[:64],
            # Process counters are read a few ms after /proc/stat, so a fully busy
            # process can briefly measure above the whole machine.
            "cpu": min(100.0, round(100 * (jiffies - before[1]) / total_jiffies, 1)),
            "memory": round(100 * rss * page_size / memory_total, 1) if memory_total else None,
        })
    ranked.sort(key=lambda item: item["cpu"], reverse=True)
    return ranked[:MAX_LIVE_PROCESSES]


def live_sample(clock=time.monotonic):
    return {
        "at": clock(),
        "cpu": parse_proc_stat(read("/proc/stat")),
        "processes": sample_processes(),
        "net": sample_net_bytes(),
        "disk": sample_disk_bytes(),
    }


def live_payload(previous, current):
    elapsed = current["at"] - previous["at"]
    cpu_before, cpu_after = previous["cpu"], current["cpu"]
    core_names = sorted((name for name in cpu_after if name != "cpu" and name in cpu_before),
                        key=lambda name: int(name[3:]) if name[3:].isdigit() else 0)
    has_total = "cpu" in cpu_before and "cpu" in cpu_after
    total_jiffies = cpu_after["cpu"][0] - cpu_before["cpu"][0] if has_total else 0
    mem = meminfo()
    memory_total = mem.get("MemTotal", 0)
    memory_used = memory_total - mem.get("MemAvailable", 0) if memory_total else None
    swap_total = mem.get("SwapTotal", 0)
    gpu_load, vram_used, vram_total = gpu_metrics()

    def rate(key, index):
        return max(0, round((current[key][index] - previous[key][index]) / elapsed)) if elapsed > 0 else 0

    return {
        "online": True,
        "collectedAt": datetime.now(timezone.utc).isoformat(),
        "cpu": busy_percent(cpu_before["cpu"], cpu_after["cpu"]) if has_total else None,
        "cores": [busy_percent(cpu_before[name], cpu_after[name]) for name in core_names],
        "load": load_average(),
        "memory": round(100 * memory_used / memory_total) if memory_total else None,
        "memory_used": memory_used,
        "memory_total": memory_total or None,
        "swap": round(100 * (swap_total - mem.get("SwapFree", 0)) / swap_total) if swap_total else None,
        "gpu": gpu_load,
        "gpu_vram": vram_percent(vram_used, vram_total),
        "temperature": system_temperature(),
        "net_rx": rate("net", 0),
        "net_tx": rate("net", 1),
        "disk_read": rate("disk", 0),
        "disk_write": rate("disk", 1),
        "processes": top_processes(previous["processes"], current["processes"], total_jiffies,
                                   memory_total, os.sysconf("SC_PAGE_SIZE")),
    }


class LiveSampler:
    """Fast metrics as rates since the previous round, shared by every client."""
    def __init__(self, sample=live_sample, clock=time.monotonic, sleep=time.sleep):
        self._lock = threading.Lock()
        self._sample = sample
        self._clock = clock
        self._sleep = sleep
        self._previous = None
        self._payload = None
        self._expires = 0

    def get(self):
        with self._lock:
            if self._payload is not None and self._clock() < self._expires:
                return self._payload
            try:
                current = self._sample()
                previous = self._previous
                # Without a recent baseline, take a short one so the first answer has real rates.
                if previous is None or not 0.2 <= current["at"] - previous["at"] <= 30:
                    previous = current
                    self._sleep(0.25)
                    current = self._sample()
                self._previous = current
                self._payload = (live_payload(previous, current), 200)
            except Exception:
                self._payload = ({"online": False, "error": "Live telemetry unavailable"}, 503)
            self._expires = self._clock() + LIVE_TTL_SECONDS
            return self._payload


@cache
def os_name():
    """Return /etc/os-release's PRETTY_NAME, falling back to the kernel platform string."""
    for line in read("/etc/os-release").splitlines():
        key, _, value = line.partition("=")
        if key == "PRETTY_NAME" and value.strip('"'):
            return value.strip('"')
    return platform.platform()


def stats():
    total_memory, memory_pct = memory()
    drives = storage_details()
    primary_drive = next((drive for drive in drives if drive["primary"]), drives[0] if drives else None)
    cpu_model, cores = cpu_details()
    gpu_model, gpu_load, vram_used, vram_total = gpu_details()
    net_rx, net_tx, disk_r, disk_w = io_rates()
    # A failing Docker collector must be visible, not read as zero containers.
    containers = []
    docker_status = "ok" if docker_installed() else "absent"
    docker_error = None
    if docker_status != "absent":
        try:
            containers = docker_containers()
        except RuntimeError as error:
            docker_status = "error"
            docker_error = str(error)
    uptime_raw = read("/proc/uptime", "0").split()
    uptime = float(uptime_raw[0]) if uptime_raw else 0.0
    payload = {
        "online": True,
        "collectedAt": datetime.now(timezone.utc).isoformat(),
        "agent_hash": AGENT_HASH,
        "os": os_name(),
        "uptime": uptime,
        "specs": {
            "cpu": cpu_model,
            "cores": cores,
            "memory": installed_memory_label(total_memory),
            "disk": primary_drive["capacity"] if primary_drive else "Unavailable",
            "gpu": gpu_model,
            "vram": vram_capacity_label(vram_used, vram_total),
        },
        "usage": {
            "cpu": cpu_usage(),
            "memory": memory_pct,
            "disk": primary_drive["usage"] if primary_drive else None,
            "gpu": gpu_load,
            "gpu_vram": vram_percent(vram_used, vram_total),
            "temperature": system_temperature(),
            "net_rx_rate": net_rx,
            "net_tx_rate": net_tx,
            "disk_read_rate": disk_r,
            "disk_write_rate": disk_w,
        },
        "drives": drives,
        "containers": containers,
        "docker_status": docker_status,
        "services": monitored_services(),
        "btrfs": btrfs_device_stats(),
    }
    if docker_error:
        payload["error"] = docker_error
    return payload


class StatsCache:
    """Share one read-only collection round across concurrent dashboard clients."""
    def __init__(self):
        self._lock = threading.Lock()
        self._payload = None
        self._expires = 0

    def get(self):
        with self._lock:
            now = time.monotonic()
            if self._payload is not None and now < self._expires:
                return self._payload
            # Cache failures briefly too, preventing retry storms on an unhealthy host.
            try:
                payload, status = stats(), 200
            except Exception:
                payload, status = {"online": False, "error": "Telemetry collection unavailable"}, 503
            self._payload = (payload, status)
            self._expires = time.monotonic() + 10
            return self._payload


STATS_CACHE = StatsCache()
LIVE_SAMPLER = LiveSampler()


def authorized(header):
    if not AGENT_TOKEN:
        return True
    # Compared as bytes: compare_digest rejects non-ASCII str, and header values are client-chosen.
    return hmac.compare_digest((header or "").encode(), f"Bearer {AGENT_TOKEN}".encode())


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path.rstrip("/") or "/"
        routes = {
            "/api/health": lambda: ({"ok": True}, 200),
            "/api/agent/stats": STATS_CACHE.get,
            "/api/agent/live": LIVE_SAMPLER.get,
        }
        if path not in routes:
            self.send_error(404)
            return
        # Health stays open: it reveals nothing and lets the dashboard tell a reachable agent from a dead one.
        if path == "/api/health" or authorized(self.headers.get("Authorization")):
            payload, status = routes[path]()
        else:
            payload, status = {"online": False, "error": "Unauthorized"}, 401
        body = json.dumps(payload).encode()
        self.send_response(status)
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        if getattr(self, "path", "").startswith("/api/agent/live"):
            return
        print(f"{self.address_string()} - {fmt % args}")


class IPv6ThreadingHTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def server_class(host):
    """ThreadingHTTPServer binds IPv4 only, so an IPv6 literal needs an AF_INET6 server."""
    try:
        return IPv6ThreadingHTTPServer if ipaddress.ip_address(host).version == 6 else ThreadingHTTPServer
    except ValueError:
        return ThreadingHTTPServer


if __name__ == "__main__":
    host = os.environ.get("MISSION_CONTROL_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port = int(os.environ.get("MISSION_CONTROL_PORT", "4242"))
    print(f"Mission Control agent listening on {host}:{port}", flush=True)
    server_class(host)((host, port), Handler).serve_forever()
