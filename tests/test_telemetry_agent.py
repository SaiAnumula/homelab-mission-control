from tests import safety  # noqa: F401; deny live I/O in targeted test runs

import json
import os
import subprocess
import tempfile
import time
import unittest
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

from agent import telemetry_agent


Completed = namedtuple("Completed", "stdout returncode")
Usage = namedtuple("Usage", "total used free")


class TelemetryFormattingTests(unittest.TestCase):
    def test_installed_memory_uses_standard_capacity(self):
        self.assertEqual(telemetry_agent.installed_memory_label(int(31.2 * 2**30)), "32 GB")
        self.assertEqual(telemetry_agent.installed_memory_label(int(23.4 * 2**30)), "24 GB")

    def test_decimal_drive_capacities_match_marketed_sizes(self):
        self.assertEqual(telemetry_agent.decimal_capacity(2_000_398_934_016), "2 TB")
        self.assertEqual(telemetry_agent.decimal_capacity(128_035_676_160), "128 GB")

    def test_gpu_names_drop_vendor_noise(self):
        amd = "03:00.0 VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] Navi 48 [Radeon RX 9070/9070 XT/9070 GRE] [1002:7550]"
        nvidia = "01:00.0 VGA compatible controller: NVIDIA Corporation GB205 [GeForce RTX 5070] [10de:2f04]"
        intel = "00:02.0 VGA compatible controller [0300]: Intel Corporation Alder Lake-UP3 GT1 [UHD Graphics] [8086:46b3]"
        self.assertEqual(telemetry_agent.clean_gpu_name(amd), "Radeon RX 9070/9070 XT/9070 GRE")
        self.assertEqual(telemetry_agent.clean_gpu_name(nvidia), "GeForce RTX 5070")
        self.assertEqual(telemetry_agent.clean_gpu_name(intel), "UHD Graphics")


class StorageTests(unittest.TestCase):
    def setUp(self):
        telemetry_agent._HEALTH_CACHE = {}

    def test_disk_usage_status_maps_to_the_playbook_ceilings(self):
        for usage, expected in ((None, None), (0, "ok"), (76, "ok"), (79, "ok"),
                                (80, "warning"), (89, "warning"), (90, "critical"),
                                (100, "critical")):
            with self.subTest(usage=usage):
                self.assertEqual(telemetry_agent.disk_usage_status(usage), expected)

    @patch.object(telemetry_agent, "drive_health", return_value="healthy")
    @patch.object(telemetry_agent.shutil, "disk_usage")
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/lsblk")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_storage_details_reports_disk_pressure_per_drive(self, run, _which, usage, _health):
        run.return_value = Completed(json.dumps({"blockdevices": [
            {"name": "/dev/sda", "type": "disk", "size": 128_000_000_000, "model": "Boot SSD", "mountpoints": [],
             "children": [{"name": "/dev/sda2", "type": "part", "size": 127_000_000_000, "mountpoints": ["/"]}]},
        ]}), 0)
        for used, expected in ((96_000_000_000, "ok"), (103_000_000_000, "warning"), (116_000_000_000, "critical")):
            with self.subTest(expected=expected):
                usage.return_value = Usage(128_000_000_000, used, 128_000_000_000 - used)
                drives = telemetry_agent.storage_details()
                self.assertEqual(drives[0]["usage_status"], expected)
        self.assertEqual(drives[0]["usage_status"], "critical")

    @patch.dict(os.environ, {"MISSION_CONTROL_SMARTCTL_SUDO": "1"})
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/sbin/smartctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_optional_smartctl_sudo_is_noninteractive_and_read_only(self, run, _which):
        run.return_value = Completed(json.dumps({"smart_status": {"passed": True}}), 0)

        self.assertEqual(telemetry_agent.drive_health("/dev/sda"), "healthy")
        self.assertEqual(run.call_args.args[0], ["sudo", "-n", "/usr/sbin/smartctl", "-n", "standby,3", "-H", "-j", "/dev/sda"])

    @patch.object(telemetry_agent, "drive_health", return_value="healthy")
    @patch.object(telemetry_agent.shutil, "disk_usage", return_value=Usage(128_000_000_000, 32_000_000_000, 96_000_000_000))
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/lsblk")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_root_disk_is_primary_and_other_disk_is_included(self, run, _which, _usage, _health):
        run.return_value = Completed(json.dumps({"blockdevices": [
            {"name": "/dev/sda", "type": "disk", "size": 128_000_000_000, "model": "Boot SSD", "mountpoints": [],
             "children": [{"name": "/dev/sda2", "type": "part", "size": 127_000_000_000, "mountpoints": ["/"]}]},
            {"name": "/dev/sdb", "type": "disk", "size": 2_000_000_000_000, "model": "Data HDD", "mountpoints": [],
             "children": [{"name": "/dev/sdb1", "type": "part", "size": 2_000_000_000_000, "mountpoints": ["/mnt/data"]}]},
            {"name": "/dev/zram0", "type": "disk", "size": 32_000_000_000, "model": None, "mountpoints": ["[SWAP]"]},
        ]}), 0)

        drives = telemetry_agent.storage_details()

        self.assertEqual([drive["name"] for drive in drives], ["sda", "sdb"])
        self.assertTrue(drives[0]["primary"])
        self.assertEqual(drives[1]["capacity"], "2 TB")
        self.assertEqual(drives[1]["mount"], "/mnt/data")
        self.assertEqual(drives[0]["usage_status"], "ok")

    @patch.object(telemetry_agent, "drive_health", return_value="healthy")
    @patch.object(telemetry_agent.shutil, "disk_usage")
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/lsblk")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_fullest_partition_on_a_disk_sets_its_usage(self, run, _which, usage, _health):
        run.return_value = Completed(json.dumps({"blockdevices": [
            {"name": "/dev/sda", "type": "disk", "size": 128_000_000_000, "model": "Boot SSD", "mountpoints": [],
             "children": [{"name": "/dev/sda2", "type": "part", "size": 32_000_000_000, "mountpoints": ["/"]},
                          {"name": "/dev/sda3", "type": "part", "size": 96_000_000_000, "mountpoints": ["/home"]}]},
        ]}), 0)
        usage.side_effect = lambda mount: {
            "/": Usage(32_000_000_000, 8_000_000_000, 24_000_000_000),
            "/home": Usage(96_000_000_000, 93_000_000_000, 3_000_000_000),
        }[mount]

        drive = telemetry_agent.storage_details()[0]

        self.assertTrue(drive["primary"])
        self.assertEqual((drive["mount"], drive["usage"], drive["usage_status"]), ("/home", 97, "critical"))
        self.assertEqual(drive["used_bytes"], 93_000_000_000)

    @patch.object(telemetry_agent, "drive_health", return_value="healthy")
    @patch.object(telemetry_agent.shutil, "disk_usage")
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/lsblk")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_root_usage_shown_when_no_partition_is_under_pressure(self, run, _which, usage, _health):
        run.return_value = Completed(json.dumps({"blockdevices": [
            {"name": "/dev/nvme0n1", "type": "disk", "size": 2_000_000_000_000, "model": "SSD", "mountpoints": [],
             "children": [{"name": "/dev/nvme0n1p1", "type": "part", "size": 1_000_000_000, "mountpoints": ["/boot/efi"]},
                          {"name": "/dev/nvme0n1p2", "type": "part", "size": 1_000_000_000_000, "mountpoints": ["/"]},
                          {"name": "/dev/nvme0n1p3", "type": "part", "size": 999_000_000_000, "mountpoints": ["/home"]}]},
        ]}), 0)
        usage.side_effect = lambda mount: {
            "/boot/efi": Usage(1_000_000_000, 950_000_000, 50_000_000),
            "/": Usage(1_000_000_000_000, 200_000_000_000, 800_000_000_000),
            "/home": Usage(999_000_000_000, 500_000_000_000, 499_000_000_000),
        }[mount]

        drive = telemetry_agent.storage_details()[0]

        self.assertEqual((drive["mount"], drive["usage"], drive["usage_status"]), ("/", 20, "ok"))

    @patch.object(telemetry_agent.shutil, "disk_usage", return_value=Usage(100_000_000_000, 90_000_000_000, 10_000_000_000))
    @patch.object(telemetry_agent.shutil, "which", return_value=None)
    def test_lsblk_fallback_drive_still_carries_usage_status(self, _which, _usage):
        drives = telemetry_agent.storage_details()
        self.assertEqual(drives[0]["usage"], 90)
        self.assertEqual(drives[0]["usage_status"], "critical")


class DriveHealthTests(unittest.TestCase):
    """drive_health stays conservative: it never maps a transport failure
    onto a pass/fail status; real failures surface as errors the concurrent
    collector converts to ``unavailable``."""

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/sbin/smartctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_command_error_never_looks_healthy(self, run, _which):
        for code in (1, 2, 4, 7):
            with self.subTest(code=code):
                run.return_value = Completed(json.dumps({"smart_status": {"passed": True}}), code)
                self.assertEqual(telemetry_agent.drive_health("/dev/sda"), "unavailable")

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/sbin/smartctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_disk_failure_exit_flag_still_reports_failing(self, run, _which):
        # smartctl can set command-error bits alongside the failing-disk bit.
        for code in (8, 8 | 2, 8 | 4, 8 | 4 | 1):
            with self.subTest(code=code):
                run.return_value = Completed(json.dumps({"smart_status": {"passed": False}}), code)
                self.assertEqual(telemetry_agent.drive_health("/dev/sda"), "failing")

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/sbin/smartctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_false_or_null_nvme_warning_is_not_a_health_confirmation(self, run, _which):
        for payload in (None, [], {"nvme_smart_health_information_log": {"critical_warning": False}}):
            with self.subTest(payload=payload):
                run.return_value = Completed(json.dumps(payload), 0)
                self.assertEqual(telemetry_agent.drive_health("/dev/sda"), "unavailable")

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/sbin/smartctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_timeout_surfaces_as_an_error_not_a_status(self, run, _which):
        run.side_effect = subprocess.TimeoutExpired(["smartctl"], 4)
        with self.assertRaises(RuntimeError):
            telemetry_agent.drive_health("/dev/sda")

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/sbin/smartctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_invalid_json_surfaces_as_an_error_not_a_status(self, run, _which):
        run.return_value = Completed("this is not json", 0)
        with self.assertRaises(RuntimeError):
            telemetry_agent.drive_health("/dev/sda")

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/sbin/smartctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_unexpected_error_code_stays_unavailable(self, run, _which):
        run.return_value = Completed(json.dumps({}), 1)
        self.assertEqual(telemetry_agent.drive_health("/dev/sda"), "unavailable")

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/sbin/smartctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_sleeping_drive_is_skipped_not_woken(self, run, _which):
        run.return_value = Completed(json.dumps({}), 3)
        self.assertEqual(telemetry_agent.drive_health("/dev/sda"), "standby")
        self.assertEqual(run.call_args.args[0][1:3], ["-n", "standby,3"])


class HealthCacheTests(unittest.TestCase):
    def setUp(self):
        telemetry_agent._HEALTH_CACHE = {}

    @patch.object(telemetry_agent, "drive_health", return_value="healthy")
    def test_result_is_reused_until_the_interval_passes(self, probe):
        devices = [{"device": "/dev/sda"}]
        with patch.object(telemetry_agent.time, "monotonic", return_value=1000.0):
            telemetry_agent.collect_drive_health(devices)
        with patch.object(telemetry_agent.time, "monotonic", return_value=1000.0 + telemetry_agent.SMART_INTERVAL_SECONDS - 1):
            self.assertEqual(telemetry_agent.collect_drive_health(devices), {"/dev/sda": "healthy"})
        self.assertEqual(probe.call_count, 1)

        with patch.object(telemetry_agent.time, "monotonic", return_value=1000.0 + telemetry_agent.SMART_INTERVAL_SECONDS):
            telemetry_agent.collect_drive_health(devices)
        self.assertEqual(probe.call_count, 2)

    @patch.object(telemetry_agent, "drive_health")
    def test_sleeping_drive_keeps_its_last_result(self, probe):
        devices = [{"device": "/dev/sda"}]
        probe.return_value = "failing"
        with patch.object(telemetry_agent.time, "monotonic", return_value=1000.0):
            telemetry_agent.collect_drive_health(devices)
        probe.return_value = "standby"
        with patch.object(telemetry_agent.time, "monotonic", return_value=1000.0 + telemetry_agent.SMART_INTERVAL_SECONDS):
            self.assertEqual(telemetry_agent.collect_drive_health(devices), {"/dev/sda": "failing"})

    @patch.object(telemetry_agent, "drive_health", return_value="standby")
    def test_sleeping_drive_without_a_result_is_unavailable(self, _probe):
        self.assertEqual(telemetry_agent.collect_drive_health([{"device": "/dev/sda"}]), {"/dev/sda": "unavailable"})

    @patch.object(telemetry_agent, "drive_health", return_value="healthy")
    def test_new_drive_is_probed_while_others_use_the_cache(self, probe):
        with patch.object(telemetry_agent.time, "monotonic", return_value=1000.0):
            telemetry_agent.collect_drive_health([{"device": "/dev/sda"}])
            telemetry_agent.collect_drive_health([{"device": "/dev/sda"}, {"device": "/dev/sdb"}])
        self.assertEqual([call.args[0] for call in probe.call_args_list], ["/dev/sda", "/dev/sdb"])


class ConcurrentHealthTests(unittest.TestCase):
    def setUp(self):
        telemetry_agent._HEALTH_CACHE = {}

    def _run_probe(self, command, **_kwargs):
        """Dispatch on a per-device plan: (sleep, "ok" | "stall" | "empty")."""
        device = command[-1]
        delay, action = self._plan[device]
        if delay:
            time.sleep(delay)
        if action == "stall":
            raise subprocess.TimeoutExpired(command, 4)
        if action == "empty":
            return Completed(json.dumps({}), 0)
        return Completed(json.dumps({"smart_status": {"passed": True}}), 0)

    def _plan_for(self, device, delay, action):
        self._plan[device] = (delay, action)

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/sbin/smartctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_health_checks_run_concurrently_not_sequentially(self, run, _which):
        """Total wall time must track the slowest single probe, not the sum
        of all probes, and one stalled probe stays isolated."""
        self._plan = {}
        self._plan_for("/dev/sda", 0.0, "ok")
        self._plan_for("/dev/sdb", 0.45, "ok")      # slow probe, succeeds
        self._plan_for("/dev/sdc", 0.45, "stall")   # slow probe, times out
        run.side_effect = self._run_probe
        devices = [{"device": f"/dev/sd{letter}"} for letter in "abc"]

        started = time.monotonic()
        results = telemetry_agent.collect_drive_health(devices)
        elapsed = time.monotonic() - started

        self.assertEqual(results, {
            "/dev/sda": "healthy",
            "/dev/sdb": "healthy",
            "/dev/sdc": "unavailable",  # stall must not raise out of the pool
        })
        # Sequential would take ~0.9s for the two slow probes alone.
        self.assertLess(elapsed, 0.7)

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/sbin/smartctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_empty_smart_payload_is_unavailable_not_failing(self, run, _which):
        """An all-zero/empty SMART body is indeterminate, so it must report
        ``unavailable`` rather than marking the drive healthy or failing."""
        self._plan = {"/dev/sda": (0.0, "empty")}
        run.side_effect = self._run_probe
        results = telemetry_agent.collect_drive_health([{"device": "/dev/sda"}])
        self.assertEqual(results, {"/dev/sda": "unavailable"})

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/sbin/smartctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_many_disks_round_stays_under_dashboard_fetch_timeout(self, run, _which):
        """The full storage_details round must clear the dashboard's four-second
        fetch timeout even when a dozen disks each burn their allowance."""
        self._plan = {}
        letters = "abcdefghijkl"
        for letter in letters:
            self._plan_for(f"/dev/sd{letter}", 1.2, "ok")
        blockdevices = []
        for letter in letters:
            blockdevices.append({
                "name": f"/dev/sd{letter}", "type": "disk", "size": 2_000_000_000_000,
                "model": letter.upper(), "mountpoints": [],
                "children": [{"name": f"/dev/sd{letter}1", "type": "part",
                              "size": 2_000_000_000_000,
                              "mountpoints": ["/"] if letter == letters[0] else []}],
            })

        def fake_run(command, **_kwargs):
            if command[0].endswith("lsblk"):
                return Completed(json.dumps({"blockdevices": blockdevices}), 0)
            return self._run_probe(command, **_kwargs)

        run.side_effect = fake_run
        started = time.monotonic()
        drives = telemetry_agent.storage_details()
        elapsed = time.monotonic() - started

        # One-by-one probing would burn ~14.4s of fake smartctl time across
        # twelve disks; concurrent must settle far inside the dashboard's
        # four-second fetch timeout.
        self.assertLess(elapsed, 4.0)
        self.assertEqual(len(drives), len(letters))
        self.assertTrue(all(d["health"] in ("healthy", "unavailable") for d in drives))
        self.assertFalse(any(d["health"] == "failing" for d in drives))


class BtrfsDeviceStatsTests(unittest.TestCase):
    """The P5 signal: a filesystem whose corruption counters climb on an
    otherwise healthy disk. The collector must fail open and never require
    root, and a non-Btrfs host must carry no dead weight in the payload."""

    STATS_OUTPUT = (
        "[/dev/nvme0n1p2].write_io_errs:    0\n"
        "[/dev/nvme0n1p2].read_io_errs:     2\n"
        "[/dev/nvme0n1p2].flush_io_errs:    0\n"
        "[/dev/nvme0n1p2].corruption_errs:  5\n"
        "[/dev/nvme0n1p2].generation_errs:  0\n"
        "[/dev/sda1].write_io_errs:        1\n"
        "[/dev/sda1].read_io_errs:         0\n"
        "[/dev/sda1].flush_io_errs:        0\n"
        "[/dev/sda1].corruption_errs:      0\n"
        "[/dev/sda1].generation_errs:      0\n"
    )
    SUMMED = {"write_io_errs": 1, "read_io_errs": 2, "flush_io_errs": 0,
              "corruption_errs": 5, "generation_errs": 0}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_state_file = os.environ.get("MISSION_CONTROL_BTRFS_STATE_FILE")
        os.environ["MISSION_CONTROL_BTRFS_STATE_FILE"] = str(Path(self._tmp.name) / "btrfs-state.json")
        telemetry_agent._BTRFS_STATE = None
        telemetry_agent._BTRFS_JOURNAL_CACHE = None

    def tearDown(self):
        if self._old_state_file is None:
            os.environ.pop("MISSION_CONTROL_BTRFS_STATE_FILE", None)
        else:
            os.environ["MISSION_CONTROL_BTRFS_STATE_FILE"] = self._old_state_file
        telemetry_agent._BTRFS_STATE = None
        telemetry_agent._BTRFS_JOURNAL_CACHE = None
        self._tmp.cleanup()

    def test_parser_sums_known_counters_across_devices(self):
        self.assertEqual(telemetry_agent.parse_btrfs_device_stats(self.STATS_OUTPUT), self.SUMMED)

    def test_parser_reads_real_whitespace_separated_output(self):
        # Real `btrfs device stats` separates key and value with spaces, not a colon.
        real = (
            "[/dev/nvme0n1p2].write_io_errs    0\n"
            "[/dev/nvme0n1p2].read_io_errs     0\n"
            "[/dev/nvme0n1p2].flush_io_errs    0\n"
            "[/dev/nvme0n1p2].corruption_errs  5\n"
            "[/dev/nvme0n1p2].generation_errs  0\n"
        )
        self.assertEqual(
            telemetry_agent.parse_btrfs_device_stats(real),
            {"write_io_errs": 0, "read_io_errs": 0, "flush_io_errs": 0,
             "corruption_errs": 5, "generation_errs": 0})

    def test_parser_reports_unknown_output_as_unavailable(self):
        for stdout in ("", "not btrfs output\n", "[/dev/sda1].mystery_errs: 7\n",
                       "[/dev/sda1].corruption_errs: many\n",
                       "[/dev/sda1].corruption_errs5\n",
                       "[/dev/sda1].corruption_errs55\n"):
            with self.subTest(stdout=stdout):
                self.assertIsNone(telemetry_agent.parse_btrfs_device_stats(stdout))

    @patch.object(telemetry_agent, "read")
    def test_mounts_dedupe_subvolumes_and_prefer_root(self, read):
        read.return_value = (
            "/dev/nvme0n1p2 / btrfs rw,subvol=root 0 0\n"
            "/dev/nvme0n1p2 /home btrfs rw,subvol=@home 0 0\n"
            "/dev/sdb1 /mnt/my\\040pool btrfs rw 0 0\n"
            "/dev/sda2 / ext4 rw 0 0\n"
        )
        self.assertEqual(telemetry_agent.btrfs_mounts(), ["/", "/mnt/my pool"])

    @patch.object(telemetry_agent, "read", return_value="")
    def test_host_without_btrfs_reports_none(self, _read):
        self.assertIsNone(telemetry_agent.btrfs_device_stats())

    @patch.object(telemetry_agent, "_btrfs_last_journal_error_at", return_value=None)
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/btrfs")
    @patch.object(telemetry_agent, "read", return_value="/dev/nvme0n1p2 / btrfs rw 0 0\n")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_nonzero_counters_surface_as_errors(self, run, _read, _which, _journal):
        run.return_value = Completed(self.STATS_OUTPUT, 0)

        results = telemetry_agent.btrfs_device_stats()

        self.assertEqual(results, [
            {"mount": "/", "status": "errors", "errors": self.SUMMED, "total_errors": 8, "last_error_at": None},
        ])
        self.assertEqual(run.call_args.args[0], ["/usr/bin/btrfs", "device", "stats", "/"])

    @patch.object(telemetry_agent, "_btrfs_last_journal_error_at", return_value=None)
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/btrfs")
    @patch.object(telemetry_agent, "read", return_value="/dev/sda1 /mnt/pool btrfs rw 0 0\n")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_zero_counters_report_ok(self, run, _read, _which, _journal):
        run.return_value = Completed("[/dev/sda1].corruption_errs:  0\n[/dev/sda1].read_io_errs:  0\n", 0)

        self.assertEqual(telemetry_agent.btrfs_device_stats(), [
            {"mount": "/mnt/pool", "status": "ok", "errors": {
                "corruption_errs": 0, "read_io_errs": 0, "write_io_errs": 0,
                "flush_io_errs": 0, "generation_errs": 0}, "total_errors": 0, "last_error_at": None},
        ])

    @patch.object(telemetry_agent, "_btrfs_last_journal_error_at", return_value=None)
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/btrfs")
    @patch.object(telemetry_agent, "read", return_value="/dev/sda1 /mnt/pool btrfs rw 0 0\n")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_failures_report_unavailable_not_ok(self, run, _read, _which, _journal):
        for failure in (Completed("ERROR: cannot access mount", 1), Completed("", 0)):
            with self.subTest(failure="returncode"):
                run.return_value = failure
                self.assertEqual(telemetry_agent.btrfs_device_stats(), [
                    {"mount": "/mnt/pool", "status": "unavailable", "errors": None, "total_errors": None, "last_error_at": None},
                ])
        for failure in (subprocess.TimeoutExpired(["btrfs"], 3), OSError("private transport failure")):
            with self.subTest(failure=type(failure).__name__):
                run.side_effect = failure
                self.assertEqual(telemetry_agent.btrfs_device_stats(), [
                    {"mount": "/mnt/pool", "status": "unavailable", "errors": None, "total_errors": None, "last_error_at": None},
                ])
                self.assertEqual(run.call_args.kwargs.get("timeout"), 3)

    def test_disk_threshold_env_validation_falls_back_cleanly(self):
        self.assertEqual(telemetry_agent.resolve_disk_thresholds("75", "85"), (75.0, 85.0))
        for bad in (("abc", "90"), ("80", "nan"), ("90", "80"), ("85", "85"), ("0", "90"), ("80", "105")):
            with self.subTest(bad=bad):
                self.assertEqual(telemetry_agent.resolve_disk_thresholds(*bad), (80.0, 90.0))

    @patch.object(telemetry_agent, "_btrfs_last_journal_error_at", return_value=None)
    @patch.object(telemetry_agent.shutil, "which", return_value=None)
    @patch.object(telemetry_agent, "read", return_value="/dev/sda1 / btrfs rw 0 0\n")
    def test_missing_btrfs_binary_is_visibly_unavailable(self, _read, _which, _journal):
        self.assertEqual(telemetry_agent.btrfs_device_stats(), [
            {"mount": "/", "status": "unavailable", "errors": None, "total_errors": None, "last_error_at": None},
        ])

    @patch.object(telemetry_agent, "_btrfs_last_journal_error_at", return_value=None)
    def test_last_error_at_tracks_counter_increase_and_clears_on_reset(self, _journal):
        base = {"write_io_errs": 0, "read_io_errs": 0, "flush_io_errs": 0,
                "corruption_errs": 5, "generation_errs": 0}
        # First observation of pre-existing errors does not fabricate a timestamp.
        self.assertIsNone(telemetry_agent._track_btrfs_error_time("/", base, 5, now_iso="2026-12-07T05:00:00+00:00"))
        # Climbing counter records the detection timestamp and persists it.
        climbed = {**base, "corruption_errs": 6}
        self.assertEqual(
            telemetry_agent._track_btrfs_error_time("/", climbed, 6, now_iso="2026-12-07T05:10:00+00:00"),
            "2026-12-07T05:10:00+00:00",
        )
        # Reloading from disk preserves the recorded timestamp while counters stay steady.
        telemetry_agent._BTRFS_STATE = None
        self.assertEqual(
            telemetry_agent._track_btrfs_error_time("/", climbed, 6, now_iso="2026-12-07T05:20:00+00:00"),
            "2026-12-07T05:10:00+00:00",
        )
        # Resetting counters to zero clears last_error_at.
        clean = {**base, "corruption_errs": 0}
        self.assertIsNone(telemetry_agent._track_btrfs_error_time("/", clean, 0, now_iso="2026-12-07T05:30:00+00:00"))

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/journalctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_last_error_at_reads_journalctl_timestamp(self, run, _which):
        run.return_value = Completed('{"__REALTIME_TIMESTAMP": "1765000000000000"}\n', 0)
        ts = telemetry_agent._btrfs_last_journal_error_at()
        self.assertEqual(ts, "2025-12-06T05:46:40+00:00")


class ProcParsingTests(unittest.TestCase):
    @patch.object(telemetry_agent, "read", return_value="")
    def test_cpu_sample_empty_stat_returns_zero(self, _read):
        self.assertEqual(telemetry_agent.cpu_sample(), (0, 0))

    @patch.object(telemetry_agent.time, "sleep")
    @patch.object(telemetry_agent, "cpu_sample", return_value=(2000, 1250))
    def test_cpu_usage_uses_the_previous_collection_without_sleeping(self, _sample, sleep):
        telemetry_agent._PREV_CPU_SAMPLE = (time.monotonic() - 10, 1000, 1000)
        self.assertEqual(telemetry_agent.cpu_usage(), 75)
        sleep.assert_not_called()

    @patch.object(telemetry_agent.time, "sleep")
    @patch.object(telemetry_agent, "cpu_sample")
    def test_cpu_usage_takes_a_live_sample_after_a_long_gap(self, _sample, sleep):
        for previous in (None, (time.monotonic() - 120, 0, 0)):
            with self.subTest(previous=previous):
                _sample.side_effect = [(1000, 900), (1100, 950)]
                telemetry_agent._PREV_CPU_SAMPLE = previous
                self.assertEqual(telemetry_agent.cpu_usage(), 50)
        self.assertEqual(sleep.call_count, 2)

    @patch.object(telemetry_agent, "read", return_value="invalid line without colon\nMemTotal: 1024 kB\nMemAvailable: 512 kB")
    def test_memory_ignores_lines_without_colon(self, _read):
        total, used_pct = telemetry_agent.memory()
        self.assertEqual(total, 1024 * 1024)
        self.assertEqual(used_pct, 50)


class ThermalAndGpuTests(unittest.TestCase):
    @patch.object(telemetry_agent.Path, "glob")
    def test_system_temperature_reads_millidegrees(self, mock_glob):
        from unittest.mock import MagicMock
        zone = MagicMock()
        type_file = MagicMock()
        type_file.exists.return_value = True
        type_file.read_text.return_value = "x86_pkg_temp"
        temp_file = MagicMock()
        temp_file.read_text.return_value = "45000"
        zone.__truediv__.side_effect = lambda name: type_file if name == "type" else temp_file
        mock_glob.return_value = [zone]

        self.assertEqual(telemetry_agent.system_temperature(), 45)

    @patch.object(telemetry_agent.shutil, "which", return_value=None)
    @patch.object(telemetry_agent.Path, "glob")
    def test_gpu_details_ebusy_returns_zero_load(self, mock_glob, _which):
        import errno
        from unittest.mock import MagicMock
        metric = MagicMock()
        err = OSError()
        err.errno = errno.EBUSY
        metric.read_text.side_effect = err
        mock_glob.return_value = [metric]

        _name, load = telemetry_agent.gpu_details()
        self.assertEqual(load, 0)


class ContainerAndIoTests(unittest.TestCase):
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/docker")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_docker_containers_parses_health(self, mock_run, _which):
        mock_run.return_value = Completed(
            '{"Names": "web", "State": "running", "Status": "Up 2 hours (healthy)"}\n'
            '{"Names": "db", "State": "running", "Status": "Up 5 days (unhealthy)"}\n'
            '{"Names": "worker", "State": "running", "Status": "Up 1 hour (health: starting)"}\n'
            '{"Names": "cache", "State": "running", "Status": "Up 3 days"}\n'
            '{"Names": "plex", "State": "exited", "Status": "Exited (0) 3 minutes ago"}\n',
            0,
        )
        containers = telemetry_agent.docker_containers()
        self.assertEqual(len(containers), 5)
        self.assertEqual(containers[0]["health"], "healthy")
        self.assertEqual(containers[1]["health"], "unhealthy")
        self.assertEqual(containers[2]["health"], "starting")
        # A running container with no HEALTHCHECK is unverified, not healthy.
        self.assertEqual(containers[3]["health"], "no_healthcheck")
        # A stopped container's health is unknown rather than unverified.
        self.assertIsNone(containers[4]["health"])

    def test_format_rate(self):
        self.assertEqual(telemetry_agent.format_rate(500), "500 B/s")
        self.assertEqual(telemetry_agent.format_rate(15_000), "15 KB/s")
        self.assertEqual(telemetry_agent.format_rate(2_500_000), "2.5 MB/s")
        self.assertEqual(telemetry_agent.format_rate(1_500_000_000), "1.5 GB/s")

    def test_io_rates_computes_delta(self):
        telemetry_agent._PREV_IO_SAMPLE = (time.monotonic() - 1.0, 1000, 2000, 3000, 4000)
        with patch.object(telemetry_agent, "sample_net_bytes", return_value=(2000, 4000)), \
             patch.object(telemetry_agent, "sample_disk_bytes", return_value=(5000, 7000)):
            rx, tx, r, w = telemetry_agent.io_rates()
            self.assertIn("B/s", rx)
            self.assertIn("B/s", tx)


class DockerCollectorStatusTests(unittest.TestCase):
    """A broken Docker collector must fail loudly, not read as zero containers."""

    @patch.object(telemetry_agent.shutil, "which", return_value=None)
    @patch.object(telemetry_agent.subprocess, "run")
    def test_host_without_docker_reports_an_empty_inventory(self, run, _which):
        self.assertEqual(telemetry_agent.docker_containers(), [])
        run.assert_not_called()

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/docker")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_healthy_daemon_with_zero_containers_is_not_an_error(self, run, _which):
        run.return_value = Completed("", 0)
        self.assertEqual(telemetry_agent.docker_containers(), [])

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/docker")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_daemon_failure_raises_instead_of_returning_empty(self, run, _which):
        run.return_value = Completed("Cannot connect to the Docker daemon at unix:///private/socket", 1)
        with self.assertRaises(RuntimeError) as raised:
            telemetry_agent.docker_containers()
        self.assertIn("Docker status check failed", str(raised.exception))
        self.assertNotIn("private", str(raised.exception))

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/docker")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_timeout_and_transport_failures_raise(self, run, _which):
        for error in (subprocess.TimeoutExpired(["docker"], 4), OSError("private spawn failure")):
            with self.subTest(error=type(error).__name__):
                run.side_effect = error
                with self.assertRaises(RuntimeError) as raised:
                    telemetry_agent.docker_containers()
                self.assertIn("Docker status check", str(raised.exception))
                self.assertNotIn("private", str(raised.exception))

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/docker")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_malformed_output_raises_instead_of_returning_empty(self, run, _which):
        for stdout in ('{"Names": "web"\n', '"not an object"\n'):
            with self.subTest(stdout=stdout):
                run.return_value = Completed(stdout, 0)
                with self.assertRaises(RuntimeError) as raised:
                    telemetry_agent.docker_containers()
                self.assertIn("Docker status check returned invalid data", str(raised.exception))


class AgentHandlerRoutingTests(unittest.TestCase):
    def test_do_get_query_string_routing(self):
        import io
        from unittest.mock import Mock
        handler = object.__new__(telemetry_agent.Handler)
        handler.path = "/api/health?v=123"
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.wfile = io.BytesIO()
        handler.do_GET()
        handler.send_response.assert_called_once_with(200)
        self.assertEqual(json.loads(handler.wfile.getvalue()), {"ok": True})


if __name__ == "__main__":
    unittest.main()
