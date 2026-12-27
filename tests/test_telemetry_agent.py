from tests import safety  # noqa: F401; deny live I/O in targeted test runs

import contextlib
import http.client
import io
import json
import os
import socket
import subprocess
import tempfile
import time
import unittest
from collections import namedtuple
from pathlib import Path
from unittest.mock import Mock, patch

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


class StaticInfoTests(unittest.TestCase):
    def setUp(self):
        for cached in (telemetry_agent.cpu_details, telemetry_agent.os_name):
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)

    @patch.object(telemetry_agent.os, "cpu_count", return_value=2)
    @patch.object(telemetry_agent, "read")
    def test_cpu_and_os_details_are_read_once(self, read, _cpu_count):
        files = {"/proc/cpuinfo": "model name\t: Fixture CPU\nphysical id\t: 0\ncore id\t: 0\n\n",
                 "/etc/os-release": 'NAME="Fixture"\nPRETTY_NAME="Fixture OS 1"\n'}
        read.side_effect = files.__getitem__
        for _ in range(2):
            self.assertEqual(telemetry_agent.cpu_details(), ("Fixture CPU", "1C / 2T"))
            self.assertEqual(telemetry_agent.os_name(), "Fixture OS 1")
        self.assertEqual(read.call_count, 2)

    @patch.object(telemetry_agent.platform, "platform", return_value="Linux-fixture")
    @patch.object(telemetry_agent, "read", return_value='NAME="Fixture"\nPRETTY_NAME=""\n')
    def test_os_name_falls_back_to_the_platform_string(self, _read, _platform):
        self.assertEqual(telemetry_agent.os_name(), "Linux-fixture")


class StorageTests(unittest.TestCase):
    def setUp(self):
        telemetry_agent._HEALTH_CACHE = {}
        telemetry_agent._LSBLK_CACHE = None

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

    @patch.object(telemetry_agent, "drive_health", return_value="healthy")
    @patch.object(telemetry_agent.shutil, "disk_usage")
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/lsblk")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_lsblk_topology_is_reused_but_usage_stays_fresh(self, run, _which, usage, _health):
        run.return_value = Completed(json.dumps({"blockdevices": [
            {"name": "/dev/sda", "type": "disk", "size": 128_000_000_000, "model": "SSD", "mountpoints": ["/"]},
        ]}), 0)
        with patch.object(telemetry_agent.time, "monotonic", return_value=1000.0):
            usage.return_value = Usage(100, 10, 90)
            self.assertEqual(telemetry_agent.storage_details()[0]["usage"], 10)
        with patch.object(telemetry_agent.time, "monotonic", return_value=1000.0 + telemetry_agent.LSBLK_INTERVAL_SECONDS - 1):
            usage.return_value = Usage(100, 95, 5)
            self.assertEqual(telemetry_agent.storage_details()[0]["usage"], 95)
        self.assertEqual(run.call_count, 1)

        with patch.object(telemetry_agent.time, "monotonic", return_value=1000.0 + telemetry_agent.LSBLK_INTERVAL_SECONDS):
            telemetry_agent.storage_details()
        self.assertEqual(run.call_count, 2)

    @patch.object(telemetry_agent, "drive_health", return_value="healthy")
    @patch.object(telemetry_agent.shutil, "disk_usage", return_value=Usage(100, 10, 90))
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/lsblk")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_failed_lsblk_reports_no_drives_and_is_retried(self, run, _which, _usage, _health):
        for failure in (subprocess.TimeoutExpired(["lsblk"], 4), OSError("gone"), Completed("not json", 1),
                        Completed("[]", 0), Completed('{"blockdevices": []}', 1)):
            with self.subTest(failure=failure):
                run.side_effect = failure if isinstance(failure, Exception) else None
                run.return_value = failure
                self.assertEqual(telemetry_agent.storage_details(), [])
        run.side_effect = None
        run.return_value = Completed(json.dumps({"blockdevices": [
            {"name": "/dev/sda", "type": "disk", "size": 128_000_000_000, "mountpoints": ["/"]},
        ]}), 0)
        self.assertEqual([drive["name"] for drive in telemetry_agent.storage_details()], ["sda"])

    @patch.object(telemetry_agent.shutil, "disk_usage", return_value=Usage(100, 40, 60))
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/lsblk")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_host_without_physical_disks_reports_its_root_filesystem(self, run, _which, _usage):
        for devices in ([], [{"name": "/dev/loop0", "type": "loop"}, {"name": "/dev/zram0", "type": "disk"}]):
            with self.subTest(devices=devices):
                telemetry_agent._LSBLK_CACHE = None
                run.return_value = Completed(json.dumps({"blockdevices": devices}), 0)
                drive, = telemetry_agent.storage_details()
                self.assertEqual((drive["mount"], drive["usage"], drive["primary"]), ("/", 40, True))

    @patch.object(telemetry_agent, "drive_health", return_value="healthy")
    @patch.object(telemetry_agent.shutil, "disk_usage", return_value=Usage(100, 97, 3))
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/lsblk")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_writable_root_outside_the_listed_disks_is_reported(self, run, _which, _usage, _health):
        run.return_value = Completed(json.dumps({"blockdevices": [
            {"name": "/dev/sda", "type": "disk", "size": 1000, "mountpoints": [None]},
        ]}), 0)
        for flags, expected in ((0, [("/", "critical"), ("/dev/sda", None)]),
                                (os.ST_RDONLY, [("/dev/sda", None)])):
            with self.subTest(flags=flags), \
                    patch.object(telemetry_agent.os, "statvfs", return_value=Mock(f_flag=flags)):
                self.assertEqual([(drive["device"], drive["usage_status"])
                                  for drive in telemetry_agent.storage_details()], expected)

    @patch.object(telemetry_agent.shutil, "disk_usage", return_value=Usage(100, 97, 3))
    def test_early_root_fallbacks_skip_a_read_only_root(self, _usage):
        hosts = ((None, None), ("/usr/bin/lsblk", []),
                 ("/usr/bin/lsblk", [{"name": "/dev/loop0", "type": "loop"}, {"name": "/dev/zram0", "type": "disk"}]))
        for which, devices in hosts:
            for flags, expected in ((0, [("/", "critical")]), (os.ST_RDONLY, [])):
                with self.subTest(which=which, devices=devices, flags=flags), \
                        patch.object(telemetry_agent.shutil, "which", return_value=which), \
                        patch.object(telemetry_agent.subprocess, "run",
                                     return_value=Completed(json.dumps({"blockdevices": devices or []}), 0)), \
                        patch.object(telemetry_agent.os, "statvfs", return_value=Mock(f_flag=flags)):
                    telemetry_agent._LSBLK_CACHE = None
                    self.assertEqual([(drive["device"], drive["usage_status"])
                                      for drive in telemetry_agent.storage_details()], expected)

    @patch.object(telemetry_agent, "drive_health", return_value="healthy")
    @patch.object(telemetry_agent.shutil, "disk_usage", return_value=Usage(100, 10, 90))
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/lsblk")
    def test_invalid_utf8_in_command_output_keeps_the_drive(self, _which, _usage, _health):
        raw = (b'{"blockdevices": [{"name": "/dev/sda", "type": "disk", "size": 1000, '
               b'"model": "Disk\xff", "mountpoints": ["/"]}]}')

        def run(_command, **kwargs):
            return Completed(raw.decode("utf-8", kwargs.get("errors") or "strict"), 0)

        with patch.object(telemetry_agent.subprocess, "run", side_effect=run):
            self.assertEqual([drive["model"] for drive in telemetry_agent.storage_details()], ["Disk\ufffd"])

    @patch.object(telemetry_agent.shutil, "disk_usage", return_value=Usage(100_000_000_000, 90_000_000_000, 10_000_000_000))
    @patch.object(telemetry_agent.shutil, "which", return_value=None)
    def test_lsblk_fallback_drive_still_carries_usage_status(self, _which, _usage):
        drives = telemetry_agent.storage_details()
        self.assertEqual(drives[0]["usage"], 90)
        self.assertEqual(drives[0]["usage_status"], "critical")


class DiskUsageReservedBlocksTests(unittest.TestCase):
    def setUp(self):
        telemetry_agent._HEALTH_CACHE = {}
        telemetry_agent._LSBLK_CACHE = None

    @patch.object(telemetry_agent, "drive_health", return_value="healthy")
    @patch.object(telemetry_agent.shutil, "disk_usage")
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/lsblk")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_usage_matches_df_when_root_blocks_are_reserved(self, run, _which, usage, _health):
        run.return_value = Completed(json.dumps({"blockdevices": [
            {"name": "/dev/sda", "type": "disk", "size": 100_000_000_000, "mountpoints": ["/"]},
        ]}), 0)
        # 5 GB of the 100 GB total is reserved for root: neither used nor free.
        for used, free, expected_usage, expected_status in (
            (76_000_000_000, 19_000_000_000, 80, "warning"),
            (85_500_000_000, 9_500_000_000, 90, "critical"),
            (95_000_000_000, 0, 100, "critical"),
            (50_000_000_001, 49_999_999_999, 51, "ok"),
            (79_200_000_000, 20_800_000_000, 80, "warning"),
            (0, 0, 0, "ok"),
        ):
            with self.subTest(used=used, free=free):
                usage.return_value = Usage(100_000_000_000, used, free)
                drive = telemetry_agent.storage_details()[0]
                self.assertEqual((drive["usage"], drive["usage_status"]), (expected_usage, expected_status))

    @patch.object(telemetry_agent.shutil, "which", return_value=None)
    @patch.object(telemetry_agent.shutil, "disk_usage")
    def test_lsblk_fallback_uses_the_same_calculation(self, usage, _which):
        for totals, expected in ((Usage(100, 95, 0), 100), (Usage(100, 76, 19), 80), (Usage(0, 0, 0), 0)):
            with self.subTest(totals=totals):
                usage.return_value = totals
                self.assertEqual(telemetry_agent.storage_details()[0]["usage"], expected)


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
        telemetry_agent._LSBLK_CACHE = None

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
        self.assertEqual(telemetry_agent.btrfs_mounts(), [("/", "/dev/nvme0n1p2"), ("/mnt/my pool", "/dev/sdb1")])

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
        self.assertIsNone(telemetry_agent._track_btrfs_error_time("/", "/dev/sdz1", base, 5, now_iso="2026-12-07T05:00:00+00:00"))
        # Climbing counter records the detection timestamp and persists it.
        climbed = {**base, "corruption_errs": 6}
        self.assertEqual(
            telemetry_agent._track_btrfs_error_time("/", "/dev/sdz1", climbed, 6, now_iso="2026-12-07T05:10:00+00:00"),
            "2026-12-07T05:10:00+00:00",
        )
        # Reloading from disk preserves the recorded timestamp while counters stay steady.
        telemetry_agent._BTRFS_STATE = None
        self.assertEqual(
            telemetry_agent._track_btrfs_error_time("/", "/dev/sdz1", climbed, 6, now_iso="2026-12-07T05:20:00+00:00"),
            "2026-12-07T05:10:00+00:00",
        )
        # Resetting counters to zero clears last_error_at.
        clean = {**base, "corruption_errs": 0}
        self.assertIsNone(telemetry_agent._track_btrfs_error_time("/", "/dev/sdz1", clean, 0, now_iso="2026-12-07T05:30:00+00:00"))


def journal_line(message, realtime_us):
    return json.dumps({"MESSAGE": message, "__REALTIME_TIMESTAMP": str(realtime_us)})


class BtrfsJournalAttributionTests(unittest.TestCase):
    T1, T1_ISO = 1765000000000000, "2025-12-06T05:46:40+00:00"
    T2, T2_ISO = 1765000060000000, "2025-12-06T05:47:40+00:00"
    T3 = 1765000120000000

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

    def test_errors_are_attributed_to_the_device_the_kernel_names(self):
        stdout = "\n".join([
            journal_line("BTRFS warning (device sdz1): csum failed root 5 ino 257 off 0 csum 0x1 expected csum 0x2 mirror 1", self.T1),
            journal_line("BTRFS error (device sdy1 state EA): parent transid verify failed on 30408704 wanted 9 found 7", self.T2),
            journal_line("BTRFS: device fsid 0f0e devid 1 transid 9 /dev/sdx1 scanned by mount (812)", self.T3),
        ])
        self.assertEqual(telemetry_agent.parse_btrfs_journal(stdout), {"sdz1": self.T1_ISO, "sdy1": self.T2_ISO})

    def test_older_kernel_and_transaction_abort_formats_are_attributed(self):
        stdout = "\n".join([
            journal_line("BTRFS error (device sdz1: state EA): bdev /dev/sdz1 errs: wr 0, rd 0, flush 0, corrupt 6, gen 0", self.T1),
            journal_line("BTRFS: error (device sdy1 state A) in __btrfs_free_extent:3072: errno=-5 IO failure", self.T2),
        ])
        self.assertEqual(telemetry_agent.parse_btrfs_journal(stdout), {"sdz1": self.T1_ISO, "sdy1": self.T2_ISO})

    def test_mount_time_counter_summary_is_not_an_error(self):
        summary = "bdev /dev/sdz1 errs: wr 0, rd 0, flush 0, corrupt 5, gen 0"
        stdout = "\n".join([
            journal_line(f"BTRFS error (device sdz1): {summary}", self.T1),
            journal_line(f"BTRFS info (device sdz1): {summary}", self.T2),
            journal_line(f"BTRFS info (device sdy1): {summary}", self.T3),
        ])
        self.assertEqual(telemetry_agent.parse_btrfs_journal(stdout), {"sdz1": self.T1_ISO})

    def test_unusable_journal_entries_are_skipped(self):
        stdout = "\n".join([
            "not json",
            "[]",
            json.dumps({"MESSAGE": [66, 84, 82, 70, 83], "__REALTIME_TIMESTAMP": str(self.T2)}),
            json.dumps({"MESSAGE": "BTRFS error (device sdz1): bdev /dev/sdz1 errs: wr 1, rd 0, flush 0, corrupt 0, gen 0"}),
            journal_line("BTRFS error (device sdz1): csum failed", self.T1),
        ])
        self.assertEqual(telemetry_agent.parse_btrfs_journal(stdout), {"sdz1": self.T1_ISO})

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/journalctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_journal_is_read_once_per_interval_for_every_device(self, run, _which):
        run.return_value = Completed(journal_line("BTRFS error (device sdz1): csum failed", self.T1), 0)

        self.assertEqual(telemetry_agent._btrfs_last_journal_error_at("/dev/sdz1"), self.T1_ISO)
        self.assertIsNone(telemetry_agent._btrfs_last_journal_error_at("/dev/sdy1"))
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.kwargs.get("timeout"), 2)

    @patch.object(telemetry_agent.os.path, "realpath", return_value="/dev/dm-0")
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/journalctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_mapper_alias_resolves_to_the_kernel_device_name(self, run, _which, realpath):
        run.return_value = Completed(journal_line("BTRFS error (device dm-0): csum failed", self.T1), 0)

        self.assertEqual(telemetry_agent._btrfs_last_journal_error_at("/dev/mapper/pool"), self.T1_ISO)
        realpath.assert_called_once_with("/dev/mapper/pool")

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/journalctl")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_failed_journal_read_reports_no_time(self, run, _which):
        failures = (Completed("", 1), subprocess.TimeoutExpired(["journalctl"], 2), OSError("no journal"))
        run.side_effect = failures
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                telemetry_agent._BTRFS_JOURNAL_CACHE = None
                self.assertIsNone(telemetry_agent._btrfs_last_journal_error_at("/dev/sdz1"))
        self.assertEqual(run.call_count, 3)

    @patch.object(telemetry_agent.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}")
    @patch.object(telemetry_agent, "read", return_value=(
        "/dev/sdz1 /mnt/pool btrfs rw 0 0\n/dev/sdy1 /mnt/backup btrfs rw 0 0\n"))
    @patch.object(telemetry_agent.subprocess, "run")
    def test_one_filesystems_error_does_not_stamp_another(self, run, _read, _which):
        journal = journal_line("BTRFS error (device sdz1): csum failed", self.T1)

        def fake_run(argv, **_kwargs):
            if argv[0].endswith("journalctl"):
                return Completed(journal, 0)
            return Completed(f"[{'/dev/sdz1' if argv[-1] == '/mnt/pool' else '/dev/sdy1'}].corruption_errs  3\n", 0)

        run.side_effect = fake_run
        results = {item["mount"]: item["last_error_at"] for item in telemetry_agent.btrfs_device_stats()}

        self.assertEqual(results, {"/mnt/backup": None, "/mnt/pool": self.T1_ISO})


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
    def setUp(self):
        for cached in (telemetry_agent.temperature_sensors, telemetry_agent.pci_gpu_name):
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)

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
        temp_file.read_text.return_value = "47000"
        self.assertEqual(telemetry_agent.system_temperature(), 47)
        # Sensors are discovered once; later rounds only reread the same files.
        self.assertEqual(mock_glob.call_count, 2)

    def test_system_temperature_uses_only_cpu_sensors(self):
        nvme, cpu = ("nvme", {"temp1_input": "71000"}), ("k10temp", {"temp10_input": "39000", "temp1_input": "45000"})
        acpi, package = ("acpitz", "30000"), ("x86_pkg_temp", "52000")
        for zones, chips, expected in (([acpi, package], [nvme, cpu], 52),
                                       ([acpi, ("x86_pkg_temp", "bad")], [nvme, cpu], 45),
                                       ([acpi], [nvme], None)):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as folder:
                telemetry_agent.temperature_sensors.cache_clear()
                zone_paths, inputs = [], []
                for index, (z_type, reading) in enumerate(zones):
                    zone = Path(folder, f"thermal_zone{index}")
                    zone.mkdir()
                    (zone / "type").write_text(z_type)
                    (zone / "temp").write_text(reading)
                    zone_paths.append(zone)
                for index, (name, readings) in enumerate(chips):
                    chip = Path(folder, f"hwmon{index}")
                    chip.mkdir()
                    (chip / "name").write_text(name)
                    for file, reading in readings.items():
                        (chip / file).write_text(reading)
                        inputs.append(chip / file)
                with patch.object(telemetry_agent.Path, "glob", side_effect=[zone_paths, inputs]):
                    self.assertEqual(telemetry_agent.system_temperature(), expected)

    def test_invalid_utf8_in_a_sensor_file_reads_as_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            sensor = Path(folder, "temp")
            sensor.write_bytes(b"\xff\n")
            with patch.object(telemetry_agent, "temperature_sensors", return_value=(sensor,)):
                self.assertIsNone(telemetry_agent.system_temperature())
            self.assertEqual(telemetry_agent.read(sensor), "\ufffd")

    @patch.object(telemetry_agent, "nvidia_smi", return_value={})
    @patch.object(telemetry_agent, "gpu_metrics", return_value=(None, None, None))
    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/lspci")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_lspci_gpu_name_is_read_once_and_failures_are_retried(self, run, _which, _metrics, _nvidia):
        for failure in ({"side_effect": subprocess.TimeoutExpired(["lspci"], 3)},
                        {"side_effect": None, "return_value": Completed("", 1)}):
            run.configure_mock(**failure)
            self.assertEqual(telemetry_agent.gpu_details()[0], "Integrated / unavailable")
        run.return_value = Completed("03:00.0 VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] "
                                     "Navi 48 [Radeon RX 9070/9070 XT/9070 GRE] [1002:7550]\n", 0)
        for _ in range(2):
            self.assertEqual(telemetry_agent.gpu_details()[0], "Radeon RX 9070/9070 XT/9070 GRE")
        self.assertEqual(run.call_count, 3)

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

        _name, load, _used, _total = telemetry_agent.gpu_details()
        self.assertEqual(load, 0)

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/nvidia-smi")
    @patch.object(telemetry_agent.Path, "glob", return_value=[])
    @patch.object(telemetry_agent.subprocess, "run")
    def test_gpu_details_reads_nvidia_name_load_and_vram_in_one_call(self, run, _glob, _which):
        run.return_value = Completed("NVIDIA GeForce RTX 5070, 37, 2048, 12288\n", 0)
        self.assertEqual(telemetry_agent.gpu_details(),
                         ("NVIDIA GeForce RTX 5070", 37, 2048 * 2**20, 12288 * 2**20))
        self.assertEqual(run.call_count, 1)
        self.assertEqual(telemetry_agent.gpu_metrics(), (37, 2048 * 2**20, 12288 * 2**20))
        self.assertEqual(run.call_count, 2)

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/nvidia-smi")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_nvidia_smi_tolerates_unsupported_fields_and_failures(self, run, _which):
        run.return_value = Completed("Tesla, Inc. GPU, [N/A], 512, [Not Supported]\n", 0)
        self.assertEqual(telemetry_agent.nvidia_smi(),
                         {"name": "Tesla, Inc. GPU", "load": None, "vram_used": 512 * 2**20, "vram_total": None})
        for result in (Completed("", 0), Completed("GPU, 1, 2, 3\n", 9), Completed("garbage\n", 0)):
            with self.subTest(result=result):
                run.return_value = result
                self.assertEqual(telemetry_agent.nvidia_smi(), {})
        run.side_effect = subprocess.TimeoutExpired("nvidia-smi", 3)
        self.assertEqual(telemetry_agent.nvidia_smi(), {})

    def test_unknown_vram_use_leaves_the_rest_of_the_telemetry_intact(self):
        sample = {"at": 0.0, "cpu": {}, "processes": {}, "net": (0, 0), "disk": (0, 0)}
        for used, percent, label in ((None, None, "24 GB"), (0, 0, "0.0 / 24 GB"), (6 * 2**30, 25, "6.0 / 24 GB")):
            with self.subTest(used=used), \
                    patch.object(telemetry_agent, "gpu_details", return_value=("GPU", 5, used, 24 * 2**30)), \
                    patch.object(telemetry_agent, "gpu_metrics", return_value=(5, used, 24 * 2**30)), \
                    patch.object(telemetry_agent, "storage_details", return_value=[]), \
                    patch.object(telemetry_agent, "docker_installed", return_value=False), \
                    patch.object(telemetry_agent, "monitored_services", return_value=[]), \
                    patch.object(telemetry_agent, "btrfs_device_stats", return_value=None), \
                    patch.object(telemetry_agent, "cpu_usage", return_value=0), \
                    patch.object(telemetry_agent, "system_temperature", return_value=None):
                stats = telemetry_agent.stats()
                self.assertEqual((stats["usage"]["gpu_vram"], stats["specs"]["vram"]), (percent, label))
                self.assertEqual(telemetry_agent.live_payload(sample, {**sample, "at": 1.0})["gpu_vram"], percent)

    @patch.object(telemetry_agent.shutil, "which", return_value="/usr/bin/nvidia-smi")
    @patch.object(telemetry_agent.subprocess, "run")
    def test_gpu_metrics_prefers_the_nvidia_card_over_sysfs(self, run, _which):
        from unittest.mock import MagicMock
        busy = MagicMock()
        busy.read_text.return_value = "42"
        card = MagicMock()
        files = {"mem_info_vram_used": MagicMock(), "mem_info_vram_total": MagicMock()}
        files["mem_info_vram_used"].read_text.return_value = "1024"
        files["mem_info_vram_total"].read_text.return_value = "4096"
        card.__truediv__.side_effect = files.__getitem__
        for result, expected in ((Completed("RTX, 98, 2, 8\n", 0), (98, 2 * 2**20, 8 * 2**20)),
                                 (Completed("RTX, [N/A], 2, 8\n", 0), (None, 2 * 2**20, 8 * 2**20)),
                                 (Completed("", 9), (42, 1024, 4096))):
            with self.subTest(result=result), \
                    patch.object(telemetry_agent.Path, "glob", side_effect=[[busy], [card]]):
                run.return_value = result
                self.assertEqual(telemetry_agent.gpu_metrics(), expected)


class ContainerAndIoTests(unittest.TestCase):
    @patch.object(telemetry_agent.os.path, "exists")
    @patch.object(telemetry_agent.shutil, "which")
    def test_docker_counts_as_installed_with_either_the_cli_or_the_socket(self, which, exists):
        for cli, sock, expected in ((None, False, False), ("/usr/bin/docker", False, True), (None, True, True)):
            with self.subTest(cli=cli, sock=sock):
                which.return_value, exists.return_value = cli, sock
                self.assertEqual(telemetry_agent.docker_installed(), expected)
        exists.assert_called_with("/var/run/docker.sock")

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
    """Containers come from the daemon's socket; a broken collector must fail
    loudly, not read as zero containers."""

    def setUp(self):
        self.connection = Mock()
        self.respond(b"[]")
        self.UnixHTTPConnection = self.start(patch.object(telemetry_agent, "UnixHTTPConnection",
                                                          return_value=self.connection))
        self.docker_installed = self.start(patch.object(telemetry_agent, "docker_installed", return_value=True))

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def respond(self, body, status=200):
        self.connection.getresponse.return_value = Mock(status=status, read=Mock(return_value=body))

    def test_containers_are_read_from_the_socket_with_their_health(self):
        self.respond(json.dumps([
            {"Names": ["/web"], "State": "running", "Status": "Up 2 hours (healthy)"},
            {"Names": ["/db"], "State": "running", "Status": "Up 5 days (unhealthy)"},
            {"Names": ["/worker"], "State": "running", "Status": "Up 1 hour (health: starting)"},
            {"Names": ["/cache"], "State": "running", "Status": "Up 3 days"},
            {"Names": ["/web/db-alias", "/plex"], "State": "exited", "Status": "Exited (0) 3 minutes ago"},
            {"Names": [], "State": "created", "Status": "Created"},
        ]).encode())

        containers = telemetry_agent.docker_containers()

        self.assertEqual([(c["name"], c["state"], c["health"]) for c in containers], [
            ("web", "running", "healthy"),
            ("db", "running", "unhealthy"),
            ("worker", "running", "starting"),
            # A running container with no HEALTHCHECK is unverified, not healthy.
            ("cache", "running", "no_healthcheck"),
            # A stopped container's health is unknown rather than unverified.
            ("plex", "exited", None),
            ("unknown", "created", None),
        ])
        self.assertEqual(containers[0]["status"], "Up 2 hours (healthy)")
        self.UnixHTTPConnection.assert_called_once_with("/var/run/docker.sock", timeout=4)
        self.connection.request.assert_called_once_with("GET", "/containers/json?all=1")
        self.connection.close.assert_called_once()

    def test_host_without_docker_reports_an_empty_inventory(self):
        self.docker_installed.return_value = False
        self.assertEqual(telemetry_agent.docker_containers(), [])
        self.UnixHTTPConnection.assert_not_called()

    def test_healthy_daemon_with_zero_containers_is_not_an_error(self):
        self.assertEqual(telemetry_agent.docker_containers(), [])

    def test_daemon_error_status_raises_instead_of_returning_empty(self):
        self.respond(b'{"message": "private daemon detail"}', status=500)
        with self.assertRaises(RuntimeError) as raised:
            telemetry_agent.docker_containers()
        self.assertEqual(str(raised.exception), "Docker status check failed")

    def test_unreachable_or_hung_daemon_raises_a_sanitized_error(self):
        for error, message in ((TimeoutError("private timeout"), "Docker status check timed out"),
                               (ConnectionRefusedError("private /var/run/docker.sock"), "Docker status check failed"),
                               (PermissionError("private permission"), "Docker status check failed"),
                               (http.client.RemoteDisconnected("private"), "Docker status check failed")):
            with self.subTest(error=type(error).__name__):
                self.connection.request.side_effect = error
                with self.assertRaises(RuntimeError) as raised:
                    telemetry_agent.docker_containers()
                self.assertEqual(str(raised.exception), message)
        self.assertEqual(self.connection.close.call_count, 4)

    def test_malformed_output_raises_instead_of_returning_empty(self):
        for body in (b'[{"Names": ["/web"]', b'"not a list"', b'{"Names": []}', b"[1]", b"\xff"):
            with self.subTest(body=body):
                self.respond(body)
                with self.assertRaises(RuntimeError) as raised:
                    telemetry_agent.docker_containers()
                self.assertEqual(str(raised.exception), "Docker status check returned invalid data")

    def test_response_read_is_bounded(self):
        telemetry_agent.docker_containers()
        response = self.connection.getresponse.return_value
        response.read.assert_called_once_with(telemetry_agent.DOCKER_MAX_RESPONSE_BYTES)


class IntervalResolutionTests(unittest.TestCase):
    def resolve(self, raw):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            value = telemetry_agent.resolve_interval_seconds("MISSION_CONTROL_TEST_INTERVAL", raw, 600.0, 60.0)
        return value, stderr.getvalue()

    def test_valid_values_are_used_without_a_warning(self):
        for raw, expected in (("60", 60.0), ("900", 900.0), (" 120.5 ", 120.5), (300, 300.0)):
            with self.subTest(raw=raw):
                self.assertEqual(self.resolve(raw), (expected, ""))

    def test_unset_or_blank_uses_the_default_silently(self):
        for raw in (None, "", "   "):
            with self.subTest(raw=raw):
                self.assertEqual(self.resolve(raw), (600.0, ""))

    def test_unusable_values_fall_back_with_one_warning(self):
        for raw in ("10m", "abc", "nan", "inf", "-inf", "0", "-5", "-0.0", "59.9"):
            with self.subTest(raw=raw):
                value, warning = self.resolve(raw)
                self.assertEqual(value, 600.0)
                self.assertEqual(warning.count("\n"), 1)
                self.assertIn("MISSION_CONTROL_TEST_INTERVAL", warning)
                self.assertIn(repr(raw), warning)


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


class ServerClassTests(unittest.TestCase):
    def test_ipv6_literals_bind_ipv6_and_everything_else_keeps_ipv4(self):
        for host in ("::1", "::", "fd7a:115c:a1e0::1"):
            with self.subTest(host=host):
                self.assertEqual(telemetry_agent.server_class(host).address_family, socket.AF_INET6)
        for host in ("0.0.0.0", "127.0.0.1", "100.64.0.1", "localhost", "node.example.ts.net"):
            with self.subTest(host=host):
                self.assertIs(telemetry_agent.server_class(host), telemetry_agent.ThreadingHTTPServer)


if __name__ == "__main__":
    unittest.main()
