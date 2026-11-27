#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import io
import struct
import tarfile
import hashlib
import os
import shutil
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_test_provenance(path: Path, release_scope: str) -> None:
    path.write_text(json.dumps({
        "release_id": "radar-puffin-v0.1.0",
        "release_scope": release_scope,
        "sources": {
            name: {"repository": f"https://github.com/example/{name}", "commit": digit * 40}
            for name, digit in {
                "product": "1", "kernel": "2", "tooling": "3", "ui": "4"
            }.items()
        },
    }))


PREPARE_RELEASE = load_module("prepare_release", ROOT / "tools/prepare-release.py")
LIDAR_RULES = load_module(
    "lidar_release_rules", ROOT / "tools/lidar_release_rules.py"
)
PUBLIC_METADATA = load_module(
    "check_public_metadata", ROOT / "tools/check-public-metadata.py"
)
INSTALLER = load_module("libreecho_install", ROOT / "tools/libreecho-install.py")


def fake_executable(root: Path, name: str) -> Path:
    path = root / name
    path.write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    path.chmod(0o755)
    return path


AMONET_RECORD = {"archive": "amonet-radar-v1.0.0.zip", "archive_size": 58531162,
                 "archive_sha256": "ecdb07bc05a508532e5ffed77121592d492b1a91572839e0f17545421f398f1a"}

class OneShotFastbootTests(unittest.TestCase):
    def test_prepare_fastboot_tools_stages_complete_toolset(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fastboot = fake_executable(root, "fastboot")
            fake_executable(root, "mke2fs")
            dumpe2fs = fake_executable(root, "dumpe2fs")
            with mock.patch.object(INSTALLER, "_find_dumpe2fs", return_value=dumpe2fs):
                staged = INSTALLER.prepare_fastboot_tools(str(fastboot), root / "cache")
            staged_path = Path(staged)
            self.assertEqual(staged_path.parent, root / "cache" / "host-tools")
            for name in ("fastboot", "mke2fs", "dumpe2fs"):
                self.assertTrue((staged_path.parent / name).is_file())
            result = subprocess.run([staged, "--version"], text=True, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0)

    def test_prepare_fastboot_tools_fails_before_device_when_helper_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fastboot = fake_executable(root, "fastboot")
            with mock.patch.object(INSTALLER, "_find_mke2fs", return_value=None), \
                 mock.patch.object(INSTALLER, "_find_dumpe2fs", return_value=None), \
                 mock.patch.object(INSTALLER, "_install_host_format_tools") as installer:
                with self.assertRaisesRegex(INSTALLER.InstallerError, "--install-host-deps"):
                    INSTALLER.prepare_fastboot_tools(str(fastboot), root / "cache")
            installer.assert_not_called()

    def test_prepare_fastboot_tools_can_request_missing_dependency_install(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fastboot = fake_executable(root, "fastboot")
            mke2fs = fake_executable(root, "mke2fs")
            dumpe2fs = fake_executable(root, "dumpe2fs")
            with mock.patch.object(INSTALLER, "_find_mke2fs", side_effect=[None, mke2fs]), \
                 mock.patch.object(INSTALLER, "_find_dumpe2fs", side_effect=[None, dumpe2fs]), \
                 mock.patch.object(INSTALLER, "_install_host_format_tools") as installer:
                staged = INSTALLER.prepare_fastboot_tools(
                    str(fastboot), root / "cache", install_host_deps=True
                )
        installer.assert_called_once_with()
        self.assertTrue(staged.endswith("/host-tools/fastboot"))

    def test_state_accepts_legacy_without_userdata_marker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            path.write_text(json.dumps({
                "phase": "READBACK_VERIFIED",
                "release": "radar-puffin-v0.13.7",
                "bundle_sha256": "a" * 64,
            }))
            state = INSTALLER._read_state(path)
        self.assertFalse(state.get("userdata_formatted", False))

    def test_state_accepts_userdata_format_marker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            path.write_text(json.dumps({
                "phase": "READBACK_VERIFIED",
                "release": "radar-puffin-v0.13.7",
                "bundle_sha256": "a" * 64,
                "userdata_formatted": True,
            }))
            state = INSTALLER._read_state(path)
        self.assertTrue(state["userdata_formatted"])

    def test_fastboot_partition_size_parses_hex_prefix(self) -> None:
        result = subprocess.CompletedProcess(
            ["fastboot"], 0, "", "partition-size:userdata: 0x41380000\n"
        )
        with mock.patch.object(INSTALLER, "_run_command", return_value=result):
            self.assertEqual(
                INSTALLER._fastboot_partition_size("fastboot", "SERIAL", "userdata"),
                INSTALLER.USERDATA_BYTES,
            )

    def _getvar_fixture(self, sizes, kaeru: str = "stock", calls: list | None = None):
        def run(argv, timeout, *, check=True):
            if calls is not None:
                calls.append(list(argv))
            if argv[-2:] == ["oem", "kaeru-version"]:
                return {"stock": subprocess.CompletedProcess(argv, 1, "", "FAILED (remote: 'unknown command')\n"),
                        "kaeru": subprocess.CompletedProcess(argv, 0, "", "(bootloader) kaeru-v2\nOKAY\n"),
                        "silent": subprocess.CompletedProcess(argv, 0, "", "")}[kaeru]
            name = argv[-1].split(":", 1)[1]
            value = sizes.get(name, "")
            return subprocess.CompletedProcess(
                argv, 0, "", f"partition-size:{name}: {value}\nFinished. Total time: 0.004s\n")
        return run

    def test_fastboot_partition_size_empty_reply_is_absent_not_parsed_from_next_line(self) -> None:
        with mock.patch.object(INSTALLER, "_run_command", side_effect=self._getvar_fixture({})):
            self.assertIsNone(INSTALLER._fastboot_partition_size("fastboot", "SERIAL", "boot_a_x"))

    def test_payload_geometry_legacy_amonet_layout_unchanged(self) -> None:
        sizes = {"boot_a_x": "1000000", "boot_b_x": "1000000", "boot_a": "6e00000", "boot_b": "6e00000"}
        for target in (None, "radar_puffin", "biscuit"):
            with self.subTest(target=target), \
                 mock.patch.object(INSTALLER, "_run_command", side_effect=self._getvar_fixture(sizes)):
                self.assertEqual(INSTALLER._verify_fastboot_payload_geometry("fastboot", "SERIAL", target), "amonet")

    def test_payload_geometry_accepts_pinned_kaeru_layout(self) -> None:
        # Measured on a Kaeru v2 Radar: no _x stores; boot_a/boot_b are the 16 MiB stores.
        sizes = {"boot_a": "1000000", "boot_b": "1000000"}
        calls: list = []
        with mock.patch.object(INSTALLER, "_run_command", side_effect=self._getvar_fixture(sizes, "kaeru", calls)):
            self.assertEqual(INSTALLER._verify_fastboot_payload_geometry("fastboot", "SERIAL"), "pinned")
        self.assertFalse(any("oem" in c for c in calls), calls)  # the pinned path is not probed

    def test_payload_geometry_refuses_kaeru_on_legacy_x_layout(self) -> None:
        # Issue #378: Kaeru chain + legacy `_x` GPT. Kaeru has no `_x` redirect, so
        # flash boot_a would land in the p17 wrapper. Refuse with the board's kit command.
        sizes = {"boot_a_x": "1000000", "boot_b_x": "1000000", "boot_a": "6e00000", "boot_b": "6e00000"}
        for target, board in (("radar_puffin", "Echo 2nd Gen (radar_puffin)"), ("biscuit", "Echo Dot (biscuit)")):
            calls: list = []
            with self.subTest(target=target), \
                 mock.patch.object(INSTALLER, "_run_command", side_effect=self._getvar_fixture(sizes, "kaeru", calls)):
                with self.assertRaises(INSTALLER.InstallerError) as raised:
                    INSTALLER._verify_fastboot_payload_geometry("fastboot", "SERIAL", target)
                message = str(raised.exception)
                self.assertTrue(message.startswith(f"{board} runs the Kaeru chain"), message)
                for text in ("Nothing was written", "migrate.sh -s SERIAL --gpt-fix --dry-run",
                             "migrate.sh -s SERIAL --gpt-fix --verify", "--reinstall", "Echo Dot (biscuit)"):
                    self.assertIn(text, message)
                self.assertFalse(any("flash" in c for c in calls), calls)
        with mock.patch.object(INSTALLER, "_run_command", side_effect=self._getvar_fixture(sizes, "silent")):
            with self.assertRaisesRegex(INSTALLER.InstallerError, "could not be determined.*nothing was written"):
                INSTALLER._verify_fastboot_payload_geometry("fastboot", "SERIAL", "biscuit")

    def test_payload_geometry_rejects_mixed_or_wrapper_layouts(self) -> None:
        for sizes in (
            {"boot_a": "6e00000", "boot_b": "6e00000"},          # wrapper without redirect stores
            {"boot_a_x": "1000000", "boot_b_x": "1000000", "boot_a": "1000000", "boot_b": "1000000"},
            {"boot_a_x": "1000000", "boot_a": "1000000", "boot_b": "1000000"},  # half legacy
            {"boot_a_x": "f", "boot_b_x": "f", "boot_a": "1000000", "boot_b": "1000000"},
            {"boot_a": "1000000"},
        ):
            with self.subTest(sizes=sizes), \
                 mock.patch.object(INSTALLER, "_run_command", side_effect=self._getvar_fixture(sizes)):
                with self.assertRaises(INSTALLER.InstallerError):
                    INSTALLER._verify_fastboot_payload_geometry("fastboot", "SERIAL")

    def test_readback_accepts_either_store_name_only_on_store_node(self) -> None:
        digest = "ab" * 32
        for partname, ok in (("boot_a_x", True), ("boot_a", True), ("boot_b", False), ("expdb", False)):
            def run(argv, timeout, *, check=True, partname=partname):
                if argv[-1].endswith("/uevent"):
                    return subprocess.CompletedProcess(argv, 0, f"PARTN=10\nPARTNAME={partname}\n", "")
                return subprocess.CompletedProcess(argv, 0, f"{digest}  /dev/mmcblk0p10\n", "")
            with self.subTest(partname=partname), mock.patch.object(INSTALLER, "_run_command", side_effect=run):
                if ok:
                    INSTALLER.verify_adb_payload_readback("adb", "SERIAL", "a", digest)
                else:
                    with self.assertRaisesRegex(INSTALLER.InstallerError, "identity mismatch"):
                        INSTALLER.verify_adb_payload_readback("adb", "SERIAL", "a", digest)

    def test_readback_mismatch_on_legacy_x_store_points_to_gpt_fix(self) -> None:
        for partname, hint in (("boot_a_x", True), ("boot_a", False)):
            def run(argv, timeout, *, check=True, partname=partname):
                if argv[-1].endswith("/uevent"):
                    return subprocess.CompletedProcess(argv, 0, f"PARTN=10\nPARTNAME={partname}\n", "")
                return subprocess.CompletedProcess(argv, 0, f"{'cd' * 32}  /dev/mmcblk0p10\n", "")
            with self.subTest(partname=partname), mock.patch.object(INSTALLER, "_run_command", side_effect=run):
                with self.assertRaises(INSTALLER.InstallerError) as raised:
                    INSTALLER.verify_adb_payload_readback("adb", "SERIAL", "a", "ab" * 32)
                message = str(raised.exception)
                self.assertTrue(message.startswith(f"{partname} readback hash mismatch"), message)
                self.assertEqual("--gpt-fix" in message, hint, message)
                if hint:  # names the Dot as supported (not the kit's full migration, which refuses it)
                    for text in ("--gpt-fix --dry-run", "Echo Dot (biscuit)", "never run the kit's full boot-chain migration"):
                        self.assertIn(text, message)
                    # Issue #325: the kit ends in Kaeru fastboot; --reinstall runs from there and
                    # nothing reboots the old OS (#327 next steps).
                    self.assertIn("./migrate.sh -s SERIAL --gpt-fix --verify", message)
                    self.assertIn("--reinstall and a new --install-id from fastboot", message)
                    self.assertIn("#327", message)
                    self.assertNotIn("reboot, then", message)
                    self.assertNotRegex(message, r"(?i)\breboot\b[^.]*then[^.]*--reinstall")

    def test_radar_kaeru_gpt_fix_converts_legacy_x_layout(self) -> None:
        import struct, zlib
        kit = ROOT / "tools" / "radar-kaeru-migration"
        ss, nent, esize, disk = 512, 128, 128, 7634944
        alt, last = disk - 1, disk - 34
        layout = [  # name, start, sectors (radar_puffin `_x` contract)
            ("kb", 2048, 2048), ("dkb", 4096, 2048), ("lk_a", 32768, 2048), ("tee1", 49152, 10240),
            ("lk_b", 65536, 2048), ("tee2", 81920, 10240), ("expdb", 98304, 20480), ("misc", 118784, 1025),
            ("persist", 131072, 32768), ("boot_a_x", 163840, 32768), ("boot_b_x", 196608, 32768),
            ("recovery", 229376, 32768), ("system_a", 294912, 1572864), ("system_b", 1867776, 1572864),
            ("cache", 3440640, 1605632), ("userdata", 5046272, 2137088),
            ("boot_a", 7183360, 225280), ("boot_b", 7408640, 225280),
        ]

        def table(rows):
            raw = b"".join(
                struct.pack("<16s16sQQQ72s", b"T" * 16, bytes([i + 1]) * 16, start, start + n - 1, 0,
                            name.encode("utf-16le").ljust(72, b"\0"))
                for i, (name, start, n) in enumerate(rows))
            return raw.ljust(nent * esize, b"\0")

        def header(my, other, ent_lba, raw):
            h = bytearray(b"EFI PART" + struct.pack("<IIIIQQQQ16sQIII", 0x10000, 92, 0, 0, my, other, 34, last,
                                                    b"G" * 16, ent_lba, nent, esize, zlib.crc32(raw)))
            h[16:20] = struct.pack("<I", zlib.crc32(bytes(h)))
            return bytes(h).ljust(ss, b"\0")

        def gpt(rows):
            raw = table(rows)
            return (b"\0" * ss + header(1, alt, 2, raw) + raw,
                    raw + header(alt, 1, alt - 32, raw))

        legacy = gpt(layout)
        plain_rows = [(n[:-2] if n.endswith("_x") else n, s, c) for n, s, c in layout[:16]]
        expected = gpt(plain_rows)
        with tempfile.TemporaryDirectory() as temporary:
            tmp = Path(temporary)
            for name, data in zip(("p", "b", "ep", "eb"), legacy + expected):
                (tmp / name).write_bytes(data)
            run = lambda *a: subprocess.run([sys.executable, str(kit / "gpt-fix.py"), *map(str, a)],
                                            capture_output=True, text=True)
            done = run(tmp / "p", tmp / "b", tmp / "op", tmp / "ob")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual((tmp / "op").read_bytes(), expected[0])
            self.assertEqual((tmp / "ob").read_bytes(), expected[1])
            self.assertEqual(run(tmp / "ep", tmp / "eb", tmp / "x1", tmp / "x2").returncode, 3)  # already plain
            bad = bytearray(legacy[0]); bad[2 * ss + 40] ^= 1
            (tmp / "bad").write_bytes(bytes(bad))
            refused = run(tmp / "bad", tmp / "b", tmp / "x1", tmp / "x2")
            self.assertEqual(refused.returncode, 2)
            self.assertFalse((tmp / "x1").exists())
            # Old-chain radar units on the legacy biscuit GPT carry 2153472 userdata
            # sectors (#303); the wrappers move up by the 16384-sector difference.
            shift = 2153472 - 2137088
            biscuit = [(n, s + (shift if n in ("boot_a", "boot_b") else 0),
                        2153472 if n == "userdata" else c) for n, s, c in layout]
            biscuit_plain = [(n[:-2] if n.endswith("_x") else n, s, c) for n, s, c in biscuit[:16]]
            for name, data in zip(("bp", "bb", "bep", "beb"), gpt(biscuit) + gpt(biscuit_plain)):
                (tmp / name).write_bytes(data)
            done = run(tmp / "bp", tmp / "bb", tmp / "bop", tmp / "bob")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual((tmp / "bop").read_bytes(), (tmp / "bep").read_bytes())
            self.assertEqual((tmp / "bob").read_bytes(), (tmp / "beb").read_bytes())
            odd = [(n, s + (8192 if n in ("boot_a", "boot_b") else 0),
                    2145280 if n == "userdata" else c) for n, s, c in layout]
            for name, data in zip(("op2", "ob2"), gpt(odd)):
                (tmp / name).write_bytes(data)
            refused = run(tmp / "op2", tmp / "ob2", tmp / "x3", tmp / "x4")
            self.assertEqual(refused.returncode, 2)
            self.assertIn("not a legacy contract", refused.stdout)
            self.assertFalse((tmp / "x3").exists())
        pinned = (kit / "MANIFEST.sha256").read_text(encoding="ascii")
        self.assertIn(hashlib.sha256((kit / "gpt-fix.py").read_bytes()).hexdigest() + "  gpt-fix.py", pinned)
        script = (kit / "migrate.sh").read_text(encoding="utf-8")
        for flag in ("--gpt-fix", "--gpt-restore", "--no-gpt-fix"):
            self.assertIn(flag, script)
        self.assertNotIn('stage/$img.img', script)

    def test_radar_kaeru_migrate_geometry_gate_accepts_both_legacy_userdata_sizes(self) -> None:
        kit = ROOT / "tools" / "radar-kaeru-migration"
        head = ("1024 mmcblk0p3\n5120 mmcblk0p4\n1024 mmcblk0p5\n5120 mmcblk0p6\n"
                "10240 mmcblk0p7\n16384 mmcblk0p10\n16384 mmcblk0p11\n")
        fake_adb = """#!/bin/sh
[ "$1" = -s ] && shift 2
case "$1" in
  get-state) echo device ;;
  shell) case "$2" in
      *mmcblk0p7*bs=64*) printf '%0128d' 0 ;;
      *image-profile*) printf 'profile=ota\\ntarget=absent\\nrequest=none\\ninit_markers=4\\nkmarker_dmesg=0\\nkmarker_syms=0\\n' ;;
      *PARTNAME=expdb*) echo /sys/class/block/mmcblk0p7/uevent ;;
      *PARTNAME=misc*) echo /sys/class/block/mmcblk0p8/uevent ;;
      *strings*) echo biscuit ;;
      *proc/partitions*) cat "$FAKE_GEO" ;;
    esac ;;
  *) exit 1 ;;
esac
"""
        for p16, accepted in ((1068544, True), (1076736, True), (1072640, False)):
            with self.subTest(p16=p16), tempfile.TemporaryDirectory() as temporary:
                tmp = Path(temporary)
                shutil.copytree(kit, tmp / "kit")
                (tmp / "bin").mkdir()
                (tmp / "bin" / "adb").write_text(fake_adb, encoding="ascii")
                (tmp / "bin" / "adb").chmod(0o755)
                (tmp / "geo").write_text(f"{head}{p16} mmcblk0p16\n", encoding="ascii")
                env = dict(os.environ, PATH=f"{tmp / 'bin'}:{os.environ['PATH']}", FAKE_GEO=str(tmp / "geo"))
                result = subprocess.run(["bash", str(tmp / "kit" / "migrate.sh"), "-s", "TEST", "--dry-run"],
                                        capture_output=True, text=True, env=env, timeout=60)
                self.assertNotEqual(result.returncode, 0)  # the fake adb cannot pull backups
                self.assertIn("old chain", result.stdout)
                self.assertEqual("layout is not the legacy _x radar contract" in result.stdout,
                                 not accepted, result.stdout)
                if accepted:
                    self.assertIn("ABORT: pull backup", result.stdout)

    def test_userdata_geometry_accepts_both_reviewed_biscuit_variants(self) -> None:
        self.assertEqual(
            INSTALLER.USERDATA_SUPPORTED_BYTES,
            frozenset({0x41380000, 0x41B80000}),
        )
        for size in INSTALLER.USERDATA_SUPPORTED_BYTES:
            with self.subTest(size=f"{size:#x}"):
                INSTALLER._validate_userdata_partition_size(size)

    def test_userdata_geometry_accepts_any_size_from_the_reviewed_floor(self) -> None:
        # Issues #230/#257: Kaeru leaves each board's stock GPT userdata, which is
        # not 4 KiB aligned; the filesystem covers the aligned prefix only. The
        # size is a floor plus a sane cap, matching the Platform image, which
        # identifies the partition by PARTNAME and the LIBREECHO_DATA label.
        self.assertEqual(INSTALLER.USERDATA_RADAR_STOCK_BYTES, 0x4EFFBE00)
        self.assertEqual(INSTALLER.USERDATA_BISCUIT_STOCK_BYTES, 0x4F7FBE00)
        self.assertEqual(INSTALLER.USERDATA_MIN_BYTES, 2137088 * 512)
        cases = {
            "radar_puffin": (0x4EFFBE00, 0x4EFFB000),
            "biscuit": (0x4F7FBE00, 0x4F7FB000),
        }
        for target, (stock, aligned) in cases.items():
            with self.subTest(target=target):
                for board in ("radar_puffin", "biscuit", None):
                    self.assertEqual(INSTALLER._validate_userdata_partition_size(stock, board), aligned)
                self.assertEqual(INSTALLER._validate_userdata_partition_size(stock + 4096, target), aligned + 4096)
                for legacy in INSTALLER.USERDATA_SUPPORTED_BYTES:
                    self.assertEqual(INSTALLER._validate_userdata_partition_size(legacy, target), legacy)
        for bad in (0, 4096, INSTALLER.USERDATA_MIN_BYTES - 512, INSTALLER.USERDATA_MAX_BYTES + 4096):
            with self.subTest(bad=hex(bad)), \
                 self.assertRaisesRegex(INSTALLER.InstallerError, "userdata partition size unsupported"):
                INSTALLER._validate_userdata_partition_size(bad, "radar_puffin")

    def test_userdata_format_rejects_unexpected_partition_size(self) -> None:
        with mock.patch.object(INSTALLER, "verify_fastboot_product"), \
             mock.patch.object(INSTALLER, "_fastboot_partition_size", return_value=INSTALLER.USERDATA_BYTES - 512), \
             mock.patch.object(INSTALLER, "_run_command") as command:
            with self.assertRaisesRegex(INSTALLER.InstallerError, "userdata partition size unsupported"):
                INSTALLER.format_userdata_in_fastboot("fastboot", "SERIAL", 120)
        command.assert_not_called()

    def test_userdata_format_avoids_fastboot_internal_formatter(self) -> None:
        source = (ROOT / "tools/libreecho-install.py").read_text(encoding="utf-8")
        self.assertIn('"flash", "userdata", str(sparse)', source)
        self.assertEqual(
            INSTALLER.USERDATA_EXT4_DISABLED_FEATURES,
            ("^64bit", "^metadata_csum", "^metadata_csum_seed"),
        )
        self.assertEqual(INSTALLER.USERDATA_EXT4_OPTIONAL_DISABLES, ("^orphan_file",))
        self.assertIn('"-O", features,', source)

    def test_adb_diagnostics_capture_read_only_command_bundle(self) -> None:
        calls = []
        result = subprocess.CompletedProcess(["adb"], 0, "diagnostic output\n", "")

        def fake_run(argv, timeout, *, check=True):
            calls.append((argv, timeout, check))
            return result

        with mock.patch.object(INSTALLER, "_run_command", side_effect=fake_run), \
             mock.patch.object(INSTALLER, "_append_log") as log:
            INSTALLER.collect_adb_diagnostics("adb", "SERIAL", 30, "test")
        remote = [call[0][4:] for call in calls]
        self.assertIn(["id"], remote)
        self.assertIn(["cat", "/proc/mounts"], remote)
        self.assertIn(["blkid", "/dev/mmcblk0p16"], remote)
        self.assertIn(["dmesg"], remote)
        self.assertTrue(any("ADB_DIAGNOSTICS begin" in str(call.args[0]) for call in log.call_args_list))
        self.assertTrue(any("ADB_DIAGNOSTICS end" in str(call.args[0]) for call in log.call_args_list))

    def test_wait_for_transport_does_not_artificially_cap_slow_probe(self) -> None:
        result = subprocess.CompletedProcess(["probe"], 0, "device\n", "")
        with mock.patch.object(INSTALLER.subprocess, "run", return_value=result) as run:
            INSTALLER.wait_for_transport(["probe"], "device", 60, "ADB")
        self.assertGreater(run.call_args.kwargs["timeout"], 10)

    def test_first_boot_adb_wait_allows_slow_boot_and_explains_resume(self) -> None:
        # Platform#232: a slow first boot outlived the 180 s ADB wait with no hint to resume.
        with mock.patch.object(INSTALLER, "wait_for_transport") as wait:
            INSTALLER.wait_for_first_boot_adb("adb", "SER", 180, "radar-puffin-v0.14.0", "both")
        self.assertEqual(wait.call_args.args[2], INSTALLER.FIRST_BOOT_ADB_TIMEOUT)
        self.assertGreaterEqual(INSTALLER.FIRST_BOOT_ADB_TIMEOUT, 300)
        with mock.patch.object(INSTALLER, "wait_for_transport") as wait:
            INSTALLER.wait_for_first_boot_adb("adb", "SER", 900, "radar-puffin-v0.14.0", "both")
        self.assertEqual(wait.call_args.args[2], 900)  # an explicit longer --adb-timeout is honoured
        failure = INSTALLER.InstallerError("timed out waiting for ADB")
        with mock.patch.object(INSTALLER, "wait_for_transport", side_effect=failure), \
                self.assertRaises(INSTALLER.InstallerError) as raised:
            INSTALLER.wait_for_first_boot_adb("adb", "SER", 180, "radar-puffin-v0.14.0", "a")
        message = str(raised.exception)
        self.assertIn("timed out waiting for ADB", message)
        self.assertIn("BOOT_WRITTEN", message)
        self.assertIn("./run-one-shot.sh radar-puffin-v0.14.0 --continue --fastboot-serial SER "
                      "--slots a --execute-hardware", message)

    def test_post_flash_adb_waits_use_first_boot_wait(self) -> None:
        source = (ROOT / "tools/libreecho-install.py").read_text(encoding="utf-8")
        self.assertEqual(source.count("wait_for_first_boot_adb("), 4)  # definition + three post-flash waits

    def test_source_announces_fastboot_and_payload_boundaries(self) -> None:
        source = (ROOT / "tools/libreecho-install.py").read_text(encoding="utf-8")
        for marker in (
            "FASTBOOT STAGE: waiting for the unlocked fastboot device.",
            "FASTBOOT STAGE: detected device",
            "FASTBOOT STAGE: userdata filesystem format complete.",
            "FASTBOOT STAGE: flashing verified boot payload to boot_",
            "PAYLOAD STAGE: beginning verified feature payload staging.",
        ):
            self.assertIn(marker, source)

    def test_feature_stager_syncs_committed_files_before_removing_marker(self) -> None:
        stager = INSTALLER.ROOT_FEATURE_STAGER
        move = stager.index('$BB mv "$DEST/staging/payload.squashfs.new" "$DEST/payload.squashfs"')
        manifest = stager.index('$BB mv "$DEST/staging/manifest.json.new" "$DEST/manifest.json"', move)
        first_sync = stager.index("$BB sync", manifest)
        cleanup = stager.index('$BB rmdir "$DEST/staging"', manifest)
        second_sync = stager.index("$BB sync", cleanup)
        self.assertLess(move, manifest)
        self.assertLess(manifest, first_sync)
        self.assertLess(first_sync, cleanup)
        self.assertLess(cleanup, second_sync)
        self.assertIn(
            "|| { echo FEATURE_STAGE_COMMIT_SYNC_FAILED; exit 1; }",
            stager[first_sync:first_sync + 100],
        )
        self.assertIn(
            "|| { echo FEATURE_STAGE_STAGING_CLEANUP_FAILED; exit 1; }",
            stager[cleanup:cleanup + 100],
        )
        self.assertIn(
            "|| { echo FEATURE_STAGE_MARKER_SYNC_FAILED; exit 1; }",
            stager[second_sync:second_sync + 100],
        )


KAERU_KIT = ROOT / "tools" / "radar-kaeru-migration"
# radar_puffin legacy `_x` contract: name, first sector, sectors.
RADAR_X_LAYOUT = (
    ("kb", 2048, 2048), ("dkb", 4096, 2048), ("lk_a", 32768, 2048), ("tee1", 49152, 10240),
    ("lk_b", 65536, 2048), ("tee2", 81920, 10240), ("expdb", 98304, 20480), ("misc", 118784, 1025),
    ("persist", 131072, 32768), ("boot_a_x", 163840, 32768), ("boot_b_x", 196608, 32768),
    ("recovery", 229376, 32768), ("system_a", 294912, 1572864), ("system_b", 1867776, 1572864),
    ("cache", 3440640, 1605632), ("userdata", 5046272, 2137088),
    ("boot_a", 7183360, 225280), ("boot_b", 7408640, 225280),
)
RADAR_DISK_SECTORS = 7634944
# Echo Dot already on the Kaeru chain with the legacy `_x` table (issue #378): the
# field table has exactly the radar `_x` shape. The second variant carries the other
# legacy userdata size (2153472); its starts are synthetic (system_a moved down by
# 32768 sectors so the wrappers still fit the 3817472 KiB disk).
BISCUIT_X_LAYOUT = RADAR_X_LAYOUT
_DOWN = 32768
BISCUIT_X_LAYOUT_UD2153472 = tuple(
    (n, s if s < 294912 else s - _DOWN, 2153472 if n == "userdata" else c) for n, s, c in RADAR_X_LAYOUT[:16]
) + (("boot_a", 5013504 + 2153472, 225280), ("boot_b", 5013504 + 2153472 + 225280, 225280))


def plain_rows(rows):
    """What gpt-fix.py makes of an `_x` table: stores renamed, wrappers dropped."""
    return tuple((n[:-2] if n.endswith("_x") else n, s, c) for n, s, c in rows if n not in ("boot_a", "boot_b"))


def radar_gpt_images(rows, disk: int = RADAR_DISK_SECTORS) -> tuple[bytes, bytes]:
    """Primary (34 sectors) and backup (33 sectors) GPT for `rows`."""
    import zlib
    ss, nent, esize = 512, 128, 128
    alt, last = disk - 1, disk - 34
    raw = b"".join(
        struct.pack("<16s16sQQQ72s", b"T" * 16, bytes([i + 1]) * 16, start, start + n - 1, 0,
                    name.encode("utf-16le").ljust(72, b"\0"))
        for i, (name, start, n) in enumerate(rows)).ljust(nent * esize, b"\0")

    def header(my, other, ent_lba):
        h = bytearray(b"EFI PART" + struct.pack("<IIIIQQQQ16sQIII", 0x10000, 92, 0, 0, my, other, 34, last,
                                                b"G" * 16, ent_lba, nent, esize, zlib.crc32(raw)))
        h[16:20] = struct.pack("<I", zlib.crc32(bytes(h)))
        return bytes(h).ljust(ss, b"\0")

    return b"\0" * ss + header(1, alt, 2) + raw, raw + header(alt, 1, alt - 32)


# Host-side fake adb: runs each `adb shell` command for real with /dev, /sys, /proc,
# /tmp, /data, /etc and /init mapped into a file-backed device tree, and logs every
# invocation in order so tests can check what the kit did and when.
FAKE_ADB = r'''
import json, os, re, shutil, subprocess, sys
F = os.environ["FAKE_DEVICE"]
args = sys.argv[1:]
if args[:1] == ["-s"]:
    args = args[2:]
with open(os.path.join(F, "adb.log"), "a") as log:
    log.write(json.dumps(args) + "\n")
def rw(text):
    text = re.sub(r"(?<![\w.$/-])/(dev|sys|proc|tmp|data|etc)(?=/)", lambda m: F + "/" + m.group(1), text)
    return re.sub(r"(?<![\w./-])/init\b", F + "/init", text)
offline = os.path.exists(os.path.join(F, "fastboot-mode"))
cmd = args[0] if args else ""
if cmd == "--version":
    print("Android Debug Bridge version fake")
elif offline:
    sys.stderr.write("error: device not found\n"); sys.exit(1)
elif cmd == "get-state":
    print("device")
elif cmd == "push":
    shutil.copyfile(args[1], rw(args[2]))
elif cmd == "pull":
    shutil.copyfile(rw(args[1]), args[2])
elif cmd == "shell":
    env = dict(os.environ, PATH=os.path.join(F, "devbin") + ":" + os.environ["PATH"])
    done = subprocess.run(["sh", "-c", rw(" ".join(args[1:]))], capture_output=True, env=env)
    sys.stdout.buffer.write(done.stdout.replace(F.encode(), b""))
    sys.exit(done.returncode)
else:
    sys.exit(1)
'''
FAKE_FASTBOOT = r'''
import json, os, sys
F = os.environ["FAKE_DEVICE"]
args = sys.argv[1:]
with open(os.path.join(F, "fastboot.log"), "a") as log:
    log.write(json.dumps(args) + "\n")
if args[:1] == ["-s"]:
    args = args[2:]
infastboot = os.path.exists(os.path.join(F, "fastboot-mode"))
if args[:1] == ["--version"]:
    print("fastboot version fake")
elif args[:1] == ["devices"]:
    if infastboot:
        print("TEST\tfastboot")
elif args[:1] == ["getvar"] and infastboot:
    product_file = os.path.join(F, "product")
    product = open(product_file).read().strip() if os.path.exists(product_file) else "RADAR"
    value = {"product": product, "unlock_status": "true"}.get(args[1], "fake")
    sys.stderr.write(f"{args[1]}: {value}\nFinished. Total time: 0.001s\n")
else:
    sys.exit(1)
'''
FAKE_DEVBIN = {
    "blockdev": '#!/bin/sh\ncase "$1" in\n --getsz) echo $(( $(stat -c%s "$2") / 512 ));;\n'
                ' --setro) : > "$2.ro";;\n --getro) if [ -e "$2.ro" ]; then echo 1; else echo 0; fi;;\nesac\n',
    "mknod": '#!/bin/sh\nln -sf "$FAKE_DEVICE/dev/mmcblk0boot0" "$1"\n',
    "reboot": '#!/bin/sh\necho "reboot $*" >> "$FAKE_DEVICE/events"\n: > "$FAKE_DEVICE/fastboot-mode"\n',
    "dmesg": '#!/bin/sh\ncat "$FAKE_DEVICE/dmesg"\n',
    "sync": "#!/bin/sh\n:\n",
    "strings": "#!/bin/sh\ngrep -a -o '[[:print:]]\\{4,\\}' \"$1\"\n",
}
MISC_BCB = b"\x00ABB\x01\x7f\x7e"


class LidarInstallerGateTests(unittest.TestCase):
    """Lidar through the existing identity, pin, geometry, state and readback gates."""

    def _fastboot(self, product="LIDAR", kaeru=None, unlock="true", sizes=None, calls=None):
        sizes = sizes or {}

        def run(argv, timeout, *, check=True):
            if calls is not None:
                calls.append(list(argv))
            if argv[-2:] == ["oem", "kaeru-version"]:
                if kaeru == "kaeru":
                    return subprocess.CompletedProcess(argv, 0, "", "(bootloader) kaeru-v2\nOKAY\n")
                if kaeru == "silent":
                    return subprocess.CompletedProcess(argv, 0, "", "")
                return subprocess.CompletedProcess(argv, 1, "", "FAILED (remote: 'unknown command')\n")
            if argv[-1] == "product":
                return subprocess.CompletedProcess(argv, 0, "", f"product: {product}\n")
            if argv[-1] == "unlock_status":
                return subprocess.CompletedProcess(argv, 0, "", f"unlock_status: {unlock}\n")
            name = argv[-1].split(":", 1)[1]
            value = sizes.get(name, "")
            return subprocess.CompletedProcess(argv, 0, "", f"partition-size:{name}: {value}\nFinished. Total time: 0.001s\n")

        return run

    def test_lidar_identity_is_lidar_only_from_the_descriptor(self):
        self.assertEqual(INSTALLER.TARGET_INDEX["lidar"], {
            "release_slug": "lidar", "fastboot_products": ["LIDAR"],
            "soc": "mt8167", "arch": "arm64", "hw_profile": "lidar@1",
            "boot_slots": ["boot_a", "boot_b"],
        })
        with mock.patch.object(INSTALLER, "_run_command", side_effect=self._fastboot()):
            self.assertEqual(INSTALLER.verify_fastboot_product("fastboot", "SERIAL"), "lidar")
            self.assertEqual(INSTALLER.verify_fastboot_product("fastboot", "SERIAL", "lidar"), "lidar")
            with self.assertRaises(INSTALLER.InstallerError):
                INSTALLER.verify_fastboot_product("fastboot", "SERIAL", "radar_puffin")
        with mock.patch.object(INSTALLER, "_run_command", side_effect=self._fastboot(product="RADAR")):
            with self.assertRaises(INSTALLER.InstallerError):
                INSTALLER.verify_fastboot_product("fastboot", "SERIAL", "lidar")

    def test_lidar_pin_accepts_only_an_already_converted_kaeru_unit(self):
        calls: list = []
        with mock.patch.object(INSTALLER, "_run_command", side_effect=self._fastboot(kaeru="kaeru", unlock="false", calls=calls)):
            self.assertIsNone(INSTALLER.plan_fastbrick("fastboot", "SERIAL", "lidar", None, ROOT))
        self.assertFalse(any("flash" in call for call in calls), calls)
        with mock.patch.object(INSTALLER, "_run_command", side_effect=self._fastboot(kaeru=None, calls=calls)):
            with self.assertRaisesRegex(INSTALLER.InstallerError, "already run Kaeru"):
                INSTALLER.plan_fastbrick("fastboot", "SERIAL", "lidar", None, ROOT)
        with mock.patch.object(INSTALLER, "_run_command", side_effect=self._fastboot(kaeru="silent", calls=calls)):
            with self.assertRaisesRegex(INSTALLER.InstallerError, "could not be determined"):
                INSTALLER.plan_fastbrick("fastboot", "SERIAL", "lidar", None, ROOT)
        self.assertFalse(any("flash" in call for call in calls), calls)
        # Lidar has no Amonet ZIP pin at all; its chain is owner-built.
        self.assertNotIn("lidar", INSTALLER.AMONET_PINS)

    def test_lidar_userdata_accepts_each_units_stock_geometry(self):
        self.assertEqual(INSTALLER.USERDATA_LIDAR_STOCK_BYTES, 9647071 * 512)
        # The reviewed unit and the unit in #10 (9974751 sectors, 4 MiB boot areas).
        for sectors in (9647071, 9974751):
            with self.subTest(sectors=sectors):
                size = sectors * 512
                self.assertEqual(INSTALLER._validate_userdata_partition_size(size, "lidar"), size - size % 4096)
        # Any live GPT size inside the shared bounds is accepted, rounded down to
        # the 4 KiB ext4 size, as Radar and Biscuit already do.
        odd = 4939300352 + 512
        self.assertEqual(INSTALLER._validate_userdata_partition_size(odd, "lidar"), odd - odd % 4096)
        for wrong in (INSTALLER.USERDATA_MIN_BYTES - 512, INSTALLER.USERDATA_MAX_BYTES + 4096):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(INSTALLER.InstallerError, "userdata partition size unsupported"):
                INSTALLER._validate_userdata_partition_size(wrong, "lidar")
        # Radar and Biscuit keep their floor-plus-cap contract and legacy variants.
        self.assertEqual(INSTALLER._validate_userdata_partition_size(INSTALLER.USERDATA_RADAR_STOCK_BYTES + 4096, "radar_puffin"),
                         0x4EFFC000)
        for legacy in INSTALLER.USERDATA_SUPPORTED_BYTES:
            self.assertEqual(INSTALLER._validate_userdata_partition_size(legacy, "biscuit"), legacy)

    def test_boot_contract_is_selected_per_target(self):
        def image(bootopt):
            data = bytearray(INSTALLER.BOOT_BYTES)
            data[:8] = b"ANDROID!"
            struct.pack_into("<I", data, 8, 1)
            data[64:64 + len(bootopt)] = bootopt
            return bytes(data)

        cases = (
            ("lidar-arm64", INSTALLER.BOOTOPT_LIDAR, "lidar", True),
            ("lidar-armv7", INSTALLER.BOOTOPT, "lidar", False),
            ("radar-armv7", INSTALLER.BOOTOPT, "radar_puffin", True),
            ("biscuit-arm64", INSTALLER.BOOTOPT_LIDAR, "biscuit", False),
        )
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "boot.img"
            for name, bootopt, target, accepted in cases:
                with self.subTest(name=name):
                    data = image(bootopt)
                    path.write_bytes(data)
                    digest = hashlib.sha256(data).hexdigest()
                    if accepted:
                        INSTALLER.validate_public_boot_image(path, digest, target)
                    else:
                        with self.assertRaisesRegex(INSTALLER.InstallerError, "boot contract"):
                            INSTALLER.validate_public_boot_image(path, digest, target)

    def test_lidar_payload_geometry_is_the_pinned_slot_layout(self):
        pinned = {"boot_a": "1000000", "boot_b": "1000000"}
        with mock.patch.object(INSTALLER, "_run_command", side_effect=self._fastboot(sizes=pinned)):
            self.assertEqual(INSTALLER._verify_fastboot_payload_geometry("fastboot", "SERIAL", "lidar"), "pinned")
        legacy = {"boot_a_x": "1000000", "boot_b_x": "1000000", "boot_a": "6e00000", "boot_b": "6e00000"}
        with mock.patch.object(INSTALLER, "_run_command", side_effect=self._fastboot(sizes=legacy)):
            with self.assertRaisesRegex(INSTALLER.InstallerError, "lidar"):
                INSTALLER._verify_fastboot_payload_geometry("fastboot", "SERIAL", "lidar")
        with mock.patch.object(INSTALLER, "_run_command", side_effect=self._fastboot(sizes={"boot_a": "1000000", "boot_b": "6e00000"})):
            with self.assertRaises(INSTALLER.InstallerError):
                INSTALLER._verify_fastboot_payload_geometry("fastboot", "SERIAL", "lidar")

    def test_lidar_readback_uses_boot_a_and_boot_b_names(self):
        digest = "ab" * 32

        def run_for(partname):
            def run(argv, timeout, *, check=True):
                if argv[-1].endswith("/uevent"):
                    return subprocess.CompletedProcess(argv, 0, f"PARTN=10\nPARTNAME={partname}\n", "")
                return subprocess.CompletedProcess(argv, 0, f"{digest}  /dev/mmcblk0p10\n", "")
            return run

        with mock.patch.object(INSTALLER, "_run_command", side_effect=run_for("boot_a")):
            INSTALLER.verify_adb_payload_readback("adb", "SERIAL", "a", digest, 60, "lidar")
        for name in ("boot_a_x", "boot_b", "expdb"):
            with self.subTest(name=name), mock.patch.object(INSTALLER, "_run_command", side_effect=run_for(name)):
                with self.assertRaisesRegex(INSTALLER.InstallerError, "identity mismatch"):
                    INSTALLER.verify_adb_payload_readback("adb", "SERIAL", "a", digest, 60, "lidar")
        # Radar keeps accepting either store name.
        with mock.patch.object(INSTALLER, "_run_command", side_effect=run_for("boot_a_x")):
            INSTALLER.verify_adb_payload_readback("adb", "SERIAL", "a", digest, 60, "radar_puffin")

    def test_lidar_expdb_generation_gate(self):
        v2 = b"\x88\x16\x88\x58\xd0\x40\x03\x00LK\x00\x00\x00\x00\x00\x00"
        self.assertEqual(INSTALLER.check_expdb_chain_generation(v2), "kaeru-v2")
        for prefix in (b"FASTBOOT_PLEASE\0", b"\0" * 16, None, v2[:8]):
            with self.subTest(prefix=prefix), \
                    self.assertRaises(INSTALLER.InstallerError):
                INSTALLER.check_expdb_chain_generation(prefix)
        ok = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(INSTALLER, "_run_command", return_value=ok) as run, \
             mock.patch.object(INSTALLER, "_read_lidar_fastboot_range", return_value=v2) as read:
            self.assertEqual(INSTALLER.require_lidar_expdb_generation("fastboot", "SERIAL"), "kaeru-v2")
        read.assert_called_once_with("expdb", 0, 16, "SERIAL")
        self.assertEqual(run.call_args[0][0][-2:], ["oem", "fetch-enable"])
        with mock.patch.object(INSTALLER, "_run_command",
                               return_value=subprocess.CompletedProcess([], 0, "", "")), \
             mock.patch.object(INSTALLER, "_read_lidar_fastboot_range",
                               return_value=b"FASTBOOT_PLEASE\0"):
            with self.assertRaisesRegex(INSTALLER.InstallerError, "already broken"):
                INSTALLER.require_lidar_expdb_generation("fastboot", "SERIAL")

    def test_lidar_expdb_read_is_bound_to_the_selected_fastboot_serial(self):
        class Device:
            def __init__(self, serial):
                self.serial_number = serial

        first, second = Device("SER-A"), Device("SER-B")
        self.assertIs(INSTALLER._select_lidar_fastboot_device([first], "SER-A"), first)
        self.assertIs(INSTALLER._select_lidar_fastboot_device([first, second], "SER-B"), second)
        with self.assertRaisesRegex(INSTALLER.InstallerError, "pass --fastboot-serial"):
            INSTALLER._select_lidar_fastboot_device([first, second], "auto")
        with self.assertRaisesRegex(INSTALLER.InstallerError, "no single"):
            INSTALLER._select_lidar_fastboot_device([first, second], "SER-C")
        with self.assertRaisesRegex(INSTALLER.InstallerError, "no single"):
            INSTALLER._select_lidar_fastboot_device([first, Device("SER-A")], "SER-A")

    def test_every_lidar_flash_runs_the_chain_gate_first(self):
        boot = ROOT / "boot.img"
        with mock.patch.object(INSTALLER, "require_lidar_expdb_generation") as gate, \
             mock.patch.object(INSTALLER, "_run_command") as run:
            INSTALLER._flash_fastboot_partition("fastboot", "SERIAL", "boot_a", boot, 30, "lidar")
        gate.assert_called_once_with("fastboot", "SERIAL")
        self.assertIn("flash", run.call_args[0][0])
        with mock.patch.object(INSTALLER, "require_lidar_expdb_generation",
                               side_effect=INSTALLER.InstallerError("expdb mismatch")), \
             mock.patch.object(INSTALLER, "_run_command") as run:
            with self.assertRaisesRegex(INSTALLER.InstallerError, "expdb mismatch"):
                INSTALLER._flash_fastboot_partition("fastboot", "SERIAL", "boot_a", boot, 30, "lidar")
        run.assert_not_called()
        # Radar keeps its existing write path: no expdb read and the same command.
        with mock.patch.object(INSTALLER, "require_lidar_expdb_generation") as gate, \
             mock.patch.object(INSTALLER, "_run_command") as run:
            INSTALLER._flash_fastboot_partition("fastboot", "SERIAL", "boot_a", boot, 30, "radar_puffin")
        gate.assert_not_called()
        run.assert_called_once()

    def test_lidar_userdata_format_is_gated_before_device_commands(self):
        with mock.patch.object(INSTALLER, "require_lidar_expdb_generation",
                               side_effect=INSTALLER.InstallerError("expdb unreadable")), \
             mock.patch.object(INSTALLER, "_run_command") as run, \
             mock.patch.object(INSTALLER, "_run_command_with_heartbeat") as heartbeat:
            with self.assertRaisesRegex(INSTALLER.InstallerError, "expdb unreadable"):
                INSTALLER.format_userdata_in_fastboot("fastboot", "SERIAL", 30, "lidar")
        run.assert_not_called()
        heartbeat.assert_not_called()

    def test_lidar_ota_plan_uses_the_descriptor_identity(self):
        plan = INSTALLER._target_ota_plan("lidar", "libreecho-v0.1.0")
        self.assertEqual(plan["board"], "lidar")
        self.assertEqual(plan["soc"], "mt8167")
        self.assertEqual(plan["architecture"], "armv7")
        self.assertEqual(plan["format"], "libreecho-ota-v3")
        self.assertEqual(plan["release"], "libreecho-v0.1.0")
        self.assertEqual((plan["manifest_version"], plan["minimum_updater_schema"]), (1, 3))
        self.assertEqual(INSTALLER.TARGET_INDEX["lidar"]["arch"], "arm64")
        # Radar and Biscuit plans are unchanged.
        self.assertEqual(INSTALLER._target_ota_plan("radar_puffin", "radar-puffin-v0.14.0")["soc"], "mt8163")

    def test_lidar_state_board_is_accepted_and_unknown_targets_are_not(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            value = {"phase": "RELEASE_READY", "release": "radar-puffin-v0.1.0", "bundle_sha256": "a" * 64, "board": "lidar"}
            path.write_text(json.dumps(value))
            self.assertEqual(INSTALLER._read_state(path)["board"], "lidar")
            path.write_text(json.dumps({**value, "board": "kaeru"}))
            with self.assertRaisesRegex(INSTALLER.InstallerError, "target"):
                INSTALLER._read_state(path)


class LidarChainInstallerTests(unittest.TestCase):
    """Native Lidar tags, the owner-built chain directory, and the BROM stage."""

    PRELOADER = b"P" * 64

    def _chain(self, root, *, omit=None, empty=None):
        chain = root / "chain"
        (chain / "modules").mkdir(parents=True)
        (chain / "brom-payload" / "build" / "mt8167").mkdir(parents=True)
        files = {
            "preloader.img": self.PRELOADER,
            "lidar-kaeru.bin": b"K" * 32,
            "tee-payload.bin": b"T" * 48,
            "modules/lidar_chain.py": b"#!/usr/bin/env python3\n",
            "modules/lidar_brom.py": b"#!/usr/bin/env python3\n",
            "brom-payload/build/mt8167/payload.bin": b"B" * 16,
        }
        for name, data in files.items():
            if name == omit:
                continue
            (chain / name).write_bytes(b"" if name == empty else data)
        return chain

    def _validate(self, chain):
        with mock.patch.object(INSTALLER, "LIDAR_PRELOADER_SHA256",
                               hashlib.sha256(self.PRELOADER).hexdigest()):
            return INSTALLER.validate_lidar_chain(chain)

    def test_native_lidar_tag_keeps_its_prefix(self):
        self.assertEqual(INSTALLER.target_asset_prefix("libreecho-v1.2.3", "lidar"),
                         "libreecho-lidar-v1.2.3")
        self.assertEqual(INSTALLER.target_asset_prefix("libreecho-nightly-abc123", "lidar"),
                         "libreecho-lidar-nightly-abc123")
        self.assertEqual(INSTALLER.target_asset_prefix("libreecho-build-abc123", "lidar"),
                         "libreecho-lidar-build-abc123")
        self.assertEqual(INSTALLER.target_asset_prefix("radar-puffin-v1.2.3"),
                         "libreecho-radar-puffin-v1.2.3")
        self.assertEqual(INSTALLER.target_asset_prefix("radar-puffin-v1.2.3", "biscuit"),
                         "libreecho-biscuit-v1.2.3")
        self.assertNotIn("lidar", INSTALLER.AMONET_PINS)

    def test_complete_chain_directory_is_accepted(self):
        with tempfile.TemporaryDirectory() as temporary:
            chain = self._chain(Path(temporary))
            self.assertEqual(self._validate(chain), chain)

    def test_missing_empty_or_foreign_preloader_is_refused(self):
        cases = {
            "missing": ({"omit": "lidar-kaeru.bin"}, "unsafe or missing regular file"),
            "empty": ({"empty": "tee-payload.bin"}, "is empty"),
            "no-writer": ({"omit": "modules/lidar_chain.py"}, "unsafe or missing regular file"),
        }
        for label, (kwargs, expected) in cases.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as temporary:
                chain = self._chain(Path(temporary), **kwargs)
                with mock.patch.object(INSTALLER, "LIDAR_PRELOADER_SHA256",
                                       hashlib.sha256(self.PRELOADER).hexdigest()):
                    with self.assertRaisesRegex(INSTALLER.InstallerError, expected):
                        INSTALLER.validate_lidar_chain(chain)
        with tempfile.TemporaryDirectory() as temporary:
            chain = self._chain(Path(temporary))
            with self.assertRaisesRegex(INSTALLER.InstallerError, "is not the pinned 2019 build"):
                INSTALLER.validate_lidar_chain(chain)

    def test_bootrom_step_runs_the_writer_with_explicit_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            chain = self._chain(Path(temporary))
            backup = chain / "backup"
            done = subprocess.CompletedProcess(
                ["python3"], 0, "writing expdb, tee1, BOOT0\nAMONET LIDAR CHAIN WRITTEN\n", "")
            with mock.patch.object(INSTALLER, "require_host_commands"), \
                 mock.patch.object(INSTALLER, "sys") as fake_sys, \
                 mock.patch.object(INSTALLER, "_run_command", return_value=done) as run:
                fake_sys.stdin.isatty.return_value = False
                INSTALLER.run_lidar_bootrom_step(chain, backup_dir=backup)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0], [
                "python3", str(chain / "modules" / "lidar_chain.py"),
                "--preloader", str(chain / "preloader.img"),
                "--kaeru", str(chain / "lidar-kaeru.bin"),
                "--tee", str(chain / "tee-payload.bin"),
                "--backup", str(backup),
                "--drill-report", str(backup / INSTALLER.LIDAR_DRILL_REPORT),
                "--yes",
            ])
            self.assertEqual(run.call_args.kwargs["cwd"], chain)
            self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_bootrom_step_without_the_final_marker_is_refused(self):
        for stdout in ("writing expdb, tee1, BOOT0\n",
                       "AMONET LIDAR CHAIN WRITTEN\nverify failed\n"):
            with self.subTest(stdout=stdout), tempfile.TemporaryDirectory() as temporary:
                chain = self._chain(Path(temporary))
                done = subprocess.CompletedProcess(["python3"], 0, stdout, "")
                with mock.patch.object(INSTALLER, "require_host_commands"), \
                     mock.patch.object(INSTALLER, "sys") as fake_sys, \
                     mock.patch.object(INSTALLER, "_run_command", return_value=done):
                    fake_sys.stdin.isatty.return_value = False
                    with self.assertRaisesRegex(INSTALLER.InstallerError, "did not finish with"):
                        INSTALLER.run_lidar_bootrom_step(
                            chain, backup_dir=chain / "backup")

    def test_install_lidar_chain_validates_then_runs_and_requires_kaeru_lidar(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            chain = root / "chain"
            backup = root / "backup"
            with mock.patch.object(INSTALLER, "validate_lidar_chain", return_value=chain) as validate, \
                 mock.patch.object(INSTALLER, "run_lidar_bootrom_step") as bootrom, \
                 mock.patch.object(INSTALLER, "wait_for_fastboot_serial",
                                   return_value="SERIAL") as wait, \
                 mock.patch.object(INSTALLER, "verify_fastboot_product") as product:
                self.assertEqual(
                    INSTALLER.install_lidar_chain(
                        chain, backup_dir=backup, fastboot_bin="fastboot",
                        fastboot_serial="auto", fastboot_timeout=5),
                    "SERIAL",
                )
            validate.assert_called_once_with(chain)
            bootrom.assert_called_once_with(chain, backup_dir=backup, timeout=1200)
            self.assertEqual(wait.call_args.args[:3], ("fastboot", "auto", 5))
            product.assert_called_once_with("fastboot", "SERIAL", "lidar")

    def test_stock_lidar_refuses_without_the_chain_build(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            release = root / "release"
            release.mkdir()
            manifest = {"boot": {"name": "boot.img", "sha256": "a" * 64}}
            bundle = release / "bundle.tar"
            bundle.write_bytes(b"bundle")
            with mock.patch.object(INSTALLER, "adb_forward_command"), \
                 mock.patch.object(INSTALLER, "require_host_commands"), \
                 mock.patch.object(INSTALLER, "prepare_fastboot_tools", return_value="fastboot"), \
                 mock.patch.object(INSTALLER, "_require_lidar_pyusb"), \
                 mock.patch.object(INSTALLER, "lidar_bootchain_required", return_value=True), \
                 mock.patch.object(INSTALLER, "_prepare", return_value=(manifest, bundle)), \
                 mock.patch.object(INSTALLER, "validate_public_boot_image"):
                with self.assertRaisesRegex(INSTALLER.InstallerError,
                                            "--build-lidar-chain"):
                    INSTALLER.one_shot(
                        release, None, cache_root=root / "cache", state_root=root / "state",
                        install_id="test", release_tag="libreecho-v0.1.0", fastboot_bin="fastboot",
                        adb_bin="adb", fastboot_serial="auto", execute_hardware=True,
                        open_browser=False, target="lidar",
                        allow_unaccepted_target=True,
                    )

    def test_kaeru_lidar_skips_the_boot_chain_steps(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            release = root / "release"
            release.mkdir()
            manifest = {"boot": {"name": "boot.img", "sha256": "a" * 64}}
            bundle = release / "bundle.tar"
            bundle.write_bytes(b"bundle")
            with mock.patch.object(INSTALLER, "adb_forward_command"), \
                 mock.patch.object(INSTALLER, "require_host_commands"), \
                 mock.patch.object(INSTALLER, "prepare_fastboot_tools", return_value="fastboot"), \
                 mock.patch.object(INSTALLER, "_require_lidar_pyusb"), \
                 mock.patch.object(INSTALLER, "lidar_bootchain_required", return_value=False), \
                 mock.patch.object(INSTALLER, "install_lidar_chain") as chain, \
                 mock.patch.object(INSTALLER, "_prepare", return_value=(manifest, bundle)), \
                 mock.patch.object(INSTALLER, "validate_public_boot_image"), \
                 mock.patch.object(INSTALLER, "select_fastboot_serial", return_value="SERIAL"), \
                 mock.patch.object(INSTALLER, "verify_fastboot_product"), \
                 mock.patch.object(INSTALLER, "plan_fastbrick", return_value=None), \
                 mock.patch.object(INSTALLER, "wait_for_fastboot_serial", return_value="SERIAL"), \
                 mock.patch.object(INSTALLER, "_verify_fastboot_payload_geometry",
                                   side_effect=INSTALLER.InstallerError("stop after the chain decision")):
                with self.assertRaisesRegex(INSTALLER.InstallerError, "stop after the chain decision"):
                    INSTALLER.one_shot(
                        release, None, cache_root=root / "cache", state_root=root / "state",
                        install_id="test", release_tag="libreecho-v0.1.0", fastboot_bin="fastboot",
                        adb_bin="adb", fastboot_serial="auto", execute_hardware=True,
                        open_browser=False, target="lidar",
                        allow_unaccepted_target=True,
                    )
            chain.assert_not_called()

    def test_stock_lidar_is_detected_from_brom_or_a_refused_kaeru_probe(self):
        with mock.patch.object(INSTALLER, "fastboot_devices", return_value=[]), \
             mock.patch.object(INSTALLER, "lidar_brom_present", return_value=True):
            self.assertTrue(INSTALLER.lidar_bootchain_required("fastboot", "auto"))
        with mock.patch.object(INSTALLER, "fastboot_devices", return_value=[]), \
             mock.patch.object(INSTALLER, "lidar_brom_present", return_value=False):
            self.assertFalse(INSTALLER.lidar_bootchain_required("fastboot", "auto"))
        with mock.patch.object(INSTALLER, "fastboot_devices", return_value=["SERIAL"]), \
             mock.patch.object(INSTALLER, "select_fastboot_serial", return_value="SERIAL"), \
             mock.patch.object(INSTALLER, "identify_kaeru", return_value=None):
            self.assertTrue(INSTALLER.lidar_bootchain_required("fastboot", "auto"))
        with mock.patch.object(INSTALLER, "fastboot_devices", return_value=["SERIAL"]), \
             mock.patch.object(INSTALLER, "select_fastboot_serial", return_value="SERIAL"), \
             mock.patch.object(INSTALLER, "identify_kaeru", return_value="kaeru-v2"):
            self.assertFalse(INSTALLER.lidar_bootchain_required("fastboot", "auto"))


class LidarChainBuildTests(unittest.TestCase):
    """Building Kaeru and Koboreru here from the unit's own donors."""

    def test_toolchain_gate_names_the_pinned_arm_gnu_programs(self):
        with mock.patch.object(INSTALLER.shutil, "which", return_value="/usr/bin/tool"):
            INSTALLER.require_lidar_chain_toolchain()
        with mock.patch.object(INSTALLER.shutil, "which",
                               side_effect=lambda name: None if name == "arm-none-eabi-gcc" else "/usr/bin/tool"):
            with self.assertRaisesRegex(INSTALLER.InstallerError,
                                        "Arm GNU Toolchain 15.2.Rel1.*arm-none-eabi-gcc"):
                INSTALLER.require_lidar_chain_toolchain()
        with mock.patch.object(INSTALLER.shutil, "which",
                               side_effect=lambda name: None if name == "git" else "/usr/bin/tool"):
            with self.assertRaisesRegex(INSTALLER.InstallerError, "Missing: git"):
                INSTALLER.require_lidar_chain_toolchain()

    def test_pinned_source_is_checked_out_at_the_pinned_commit(self):
        commit = INSTALLER.LIDAR_CHAIN_SOURCES["kaeru"]["commit"]

        def run(argv, timeout, *, check=True, cwd=None, stdin=None, env=None):
            stdout = commit + "\n" if argv[-2:] == ["rev-parse", "HEAD"] else ""
            return subprocess.CompletedProcess(argv, 0, stdout, "")

        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(INSTALLER, "_run_command", side_effect=run) as command:
            destination = Path(temporary) / "kaeru"
            self.assertEqual(INSTALLER._fetch_lidar_source("kaeru", destination), destination)
            calls = [call.args[0] for call in command.call_args_list]
        self.assertIn(["git", "-C", str(destination), "remote", "add", "origin",
                       INSTALLER.LIDAR_CHAIN_SOURCES["kaeru"]["url"]], calls)
        self.assertIn(["git", "-C", str(destination), "checkout", "--quiet",
                       "--detach", commit], calls)

        def wrong_head(argv, timeout, *, check=True, cwd=None, stdin=None, env=None):
            return subprocess.CompletedProcess(argv, 0, "f" * 40 + "\n", "")

        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(INSTALLER, "_run_command", side_effect=wrong_head):
            with self.assertRaisesRegex(INSTALLER.InstallerError, "expected"):
                INSTALLER._fetch_lidar_source("kaeru", Path(temporary) / "kaeru")

    def test_chain_sources_and_requirements_are_mirrored_and_hash_pinned(self):
        for name, spec in INSTALLER.LIDAR_CHAIN_SOURCES.items():
            self.assertTrue(
                spec["url"].startswith("https://github.com/aslater3/"),
                f"{name} URL must point to aslater3 mirror: {spec['url']}",
            )
            self.assertRegex(spec["commit"], r"^[0-9a-f]{40}$")
        self.assertIn("liblk", INSTALLER.LIDAR_CHAIN_SOURCES)
        for req in INSTALLER.LIDAR_CHAIN_REQUIREMENTS:
            self.assertIn("--hash=sha256:", req)

        with tempfile.TemporaryDirectory() as temporary:
            build_root = Path(temporary)
            purelib = build_root / "purelib"
            liblk_checkout = build_root / "liblk-src"
            (liblk_checkout / "liblk").mkdir(parents=True)
            (liblk_checkout / "liblk" / "__init__.py").write_text("# liblk\n")
            calls = []

            def fake_run(argv, timeout, *, check=True, cwd=None, stdin=None, env=None):
                calls.append(argv)
                if len(argv) >= 4 and argv[1:3] == ["-m", "venv"]:
                    Path(argv[3]).mkdir(parents=True, exist_ok=True)
                if len(argv) >= 2 and argv[1] == "-c":
                    return subprocess.CompletedProcess(argv, 0, str(purelib) + "\n", "")
                return subprocess.CompletedProcess(argv, 0, "", "")

            with mock.patch.object(INSTALLER, "_run_command", side_effect=fake_run), \
                 mock.patch.object(INSTALLER, "_fetch_lidar_source",
                                    return_value=liblk_checkout) as fetch_mock:
                venv = INSTALLER.lidar_chain_venv(build_root)

            fetch_mock.assert_called_once()
            self.assertEqual(fetch_mock.call_args.args[0], "liblk")
            pip_calls = [c for c in calls if "pip" in c]
            self.assertEqual(len(pip_calls), 1)
            self.assertIn("--require-hashes", pip_calls[0])
            self.assertIn("--no-deps", pip_calls[0])
            self.assertTrue((purelib / "liblk" / "__init__.py").is_file())
            self.assertTrue((venv / "libreecho-requirements.txt").is_file())

    def _build(self, root, *, boot0):
        chain = root / "chain"
        (chain / "build").mkdir(parents=True)
        backup = root / "backup"
        backup.mkdir()
        (backup / "backup-manifest.json").write_text("{}")
        (backup / "lk_a.bin").write_bytes(b"LK")
        (backup / "tee1.bin").write_bytes(b"TEE")
        (backup / "boot0.bin").write_bytes(boot0)
        (backup / "boot1.bin").write_bytes(b"BOOT1")
        records = {
            "lk_a": {"file": "lk_a.bin", "size": 2, "sha256": hashlib.sha256(b"LK").hexdigest()},
            "tee1": {"file": "tee1.bin", "size": 3, "sha256": hashlib.sha256(b"TEE").hexdigest()},
            "boot0": {"file": "boot0.bin", "size": len(boot0),
                      "sha256": hashlib.sha256(boot0).hexdigest()},
            "boot1": {"file": "boot1.bin", "size": 5,
                      "sha256": hashlib.sha256(b"BOOT1").hexdigest()},
        }

        def source(name, destination, *, timeout=600):
            destination.mkdir(parents=True)
            return destination

        def run(argv, timeout, *, check=True, cwd=None, stdin=None, env=None):
            if argv[:2] == ["bash", "build.sh"]:
                output = chain / "build" / "kaeru" / "lidar-kaeru.bin" \
                    if Path(cwd).name == "kaeru" else \
                    chain / "build" / "amonet-koboreru" / "tee-payload-lidar.img"
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(b"patched")
            return subprocess.CompletedProcess(argv, 0, "", "")

        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(INSTALLER, "require_lidar_chain_toolchain"))
        stack.enter_context(mock.patch.object(INSTALLER, "require_backup_outside_checkout",
                                              side_effect=lambda path: Path(path)))
        verify = stack.enter_context(mock.patch.object(
            INSTALLER, "lidar_verify_backup", return_value=records))
        stack.enter_context(mock.patch.object(INSTALLER, "lidar_chain_venv",
                                              return_value=chain / "venv"))
        stack.enter_context(mock.patch.object(INSTALLER, "_fetch_lidar_source",
                                              side_effect=source))
        stack.enter_context(mock.patch.object(INSTALLER, "_run_command", side_effect=run))
        return chain, backup, verify, stack

    def test_images_are_patched_from_the_units_own_donors(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            boot0 = b"PRELOADER"
            chain, backup, verify, stack = self._build(root, boot0=boot0)
            with stack, mock.patch.object(
                    INSTALLER, "LIDAR_PRELOADER_SHA256",
                    hashlib.sha256(boot0).hexdigest()):
                self.assertEqual(INSTALLER.lidar_build_chain_images(chain, backup), chain)
            verify.assert_called_once_with(backup, backup / "backup-manifest.json")
            self.assertEqual((chain / "lidar-kaeru.bin").read_bytes(), b"patched")
            self.assertEqual((chain / "tee-payload.bin").read_bytes(), b"patched")
            self.assertEqual((chain / "preloader.img").read_bytes(), boot0)
            self.assertEqual(
                (chain / "build" / "amonet-koboreru" / "tees" / "tee_lidar.img").read_bytes(),
                b"TEE")

    def test_an_unknown_preloader_generation_is_refused_after_the_image_build(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            chain, backup, _verify, stack = self._build(root, boot0=b"2023")
            with stack, mock.patch.object(INSTALLER, "LIDAR_PRELOADER_SHA256",
                                          hashlib.sha256(b"2019").hexdigest()):
                with self.assertRaisesRegex(INSTALLER.InstallerError,
                                            "not the pinned 2019 build"):
                    INSTALLER.lidar_build_chain_images(chain, backup)
            self.assertFalse((chain / "preloader.img").exists())


class LidarDonorTableTests(unittest.TestCase):
    """release/lidar-donors.json is the reviewed donor allowlist, embedded in the installer."""

    def test_table_matches_the_installer_and_names_each_firmware(self) -> None:
        table = json.loads((ROOT / "release/lidar-donors.json").read_text(encoding="utf-8"))
        self.assertEqual(table["schema"], "libreecho-lidar-donors-v1")
        self.assertTrue(table["report"].startswith("https://"))
        self.assertEqual(set(table["donors"]), set(INSTALLER.LIDAR_DONOR_AREAS))
        embedded = {area: {entry["sha256"]: entry["firmware"] for entry in entries}
                    for area, entries in table["donors"].items()}
        self.assertEqual(embedded, INSTALLER.LIDAR_DONORS)
        for area, entries in embedded.items():
            self.assertTrue(entries, f"{area} has no reviewed donor")
            for digest, firmware in entries.items():
                self.assertRegex(digest, r"^[0-9a-f]{64}$")
                self.assertTrue(firmware.strip(), f"{area} {digest} names no firmware")

    def test_unknown_donor_refusal_names_the_report_path(self) -> None:
        records = {area: {"sha256": "0" * 64} for area in INSTALLER.LIDAR_DONOR_AREAS}
        with self.assertRaisesRegex(INSTALLER.InstallerError,
                                    "not a reviewed build.*lh.*report|not a reviewed build"):
            INSTALLER.lidar_require_reviewed_donors(records)
        with self.assertRaises(INSTALLER.InstallerError) as caught:
            INSTALLER.lidar_require_reviewed_donors(records)
        self.assertIn(INSTALLER.LIDAR_DONOR_REPORT, str(caught.exception))


class LidarBackupDrillTests(unittest.TestCase):
    """The stock-unit gate: backup with a manifest, a restore drill, and the order.

    The BROM tool is faked in memory: reads return the recorded area, writes
    splice the bytes in, so a drill has to read back exactly what the backup
    holds. boot1 must never be written.
    """

    IDENTITY = {"hwcode": 0x8167, "flash_bytes": INSTALLER.LIDAR_FLASH_BYTES,
                "boot_area_bytes": INSTALLER.LIDAR_BOOT_AREA_BYTES,
                "sector_bytes": 512}

    class _Brom:
        def __init__(self):
            self.areas = {name: bytes([index + 1]) * size
                          for index, (name, size) in enumerate(INSTALLER.LIDAR_BACKUP_SET)}
            gpt = bytearray(self.areas["gpt"])
            gpt[:8] = b"EFI PART"
            struct.pack_into("<I", gpt, 12, 92)
            gpt[56:72] = bytes(range(16))
            self.areas["gpt"] = bytes(gpt)
            self.writes: list[tuple[str, int, int]] = []
            self.reads: list[str] = []
            self.flaky: str | None = None
            self.mismatch: str | None = None
            self._served: dict[str, int] = {}

        def read(self, chain_dir, name, size, *, timeout=0):
            self.reads.append(name)
            self._served[name] = self._served.get(name, 0) + 1
            data = self.areas[name]
            if self.flaky == name and self._served[name] == 2:
                return bytes([data[0] ^ 0xFF]) + data[1:]
            if self.mismatch == name and any(written == name for written, _, _ in self.writes):
                return bytes([data[0] ^ 0xFF]) + data[1:]
            return data[:size]

        def write(self, chain_dir, name, offset, data, *, timeout=0, restore=False):
            if name in INSTALLER.LIDAR_CONDITIONAL_WRITE and not restore:
                raise AssertionError(f"{name} must not be written here")
            area = bytearray(self.areas[name])
            area[offset:offset + len(data)] = data
            self.areas[name] = bytes(area)
            self.writes.append((name, offset, len(data)))

    def _patch(self, stack, brom):
        stack.enter_context(mock.patch.object(INSTALLER, "require_host_commands"))
        stack.enter_context(mock.patch.object(INSTALLER, "lidar_brom_identity",
                                              return_value=dict(self.IDENTITY)))
        stack.enter_context(mock.patch.object(INSTALLER, "lidar_brom_read", side_effect=brom.read))
        stack.enter_context(mock.patch.object(INSTALLER, "lidar_brom_write", side_effect=brom.write))
        # The synthetic areas are not real stock builds; allowlist their
        # digests so these tests exercise the accepted path. The shipped table
        # and the refusal are covered below.
        stack.enter_context(mock.patch.object(
            INSTALLER, "LIDAR_DONORS",
            {area: {hashlib.sha256(brom.areas[area]).hexdigest(): "test firmware"}
             for area in INSTALLER.LIDAR_DONOR_AREAS}))

    def test_backup_writes_a_manifest_and_the_drill_restores_every_area(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backup = root / "backup"
            brom = self._Brom()
            with contextlib.ExitStack() as stack:
                self._patch(stack, brom)
                manifest = INSTALLER.lidar_backup(root / "chain", backup)
                records = INSTALLER.lidar_verify_backup(backup, manifest)
                report_path = INSTALLER.lidar_drill(
                    root / "chain", backup, manifest, backup / "drill-report.json")
            self.assertEqual(set(records), {name for name, _ in INSTALLER.LIDAR_BACKUP_SET})
            manifest_json = json.loads(manifest.read_text())
            self.assertEqual(manifest_json["schema"], "libreecho-lidar-lab-backup-v1")
            self.assertEqual(manifest_json["device"], {
                "hwcode": "0x8167", "flash_bytes": INSTALLER.LIDAR_FLASH_BYTES,
                "boot_area_bytes": INSTALLER.LIDAR_BOOT_AREA_BYTES})
            self.assertEqual(manifest_json["unit"],
                             {"gpt_disk_guid": bytes(range(16)).hex()})
            sizes = dict(INSTALLER.LIDAR_BACKUP_SET)
            for name, record in records.items():
                self.assertEqual(record["size"], sizes[name])
                self.assertEqual(record["sha256"],
                                 hashlib.sha256((backup / record["file"]).read_bytes()).hexdigest())
            self.assertEqual(
                [(name, offset) for name, offset, _ in brom.writes],
                [("gpt", 0), ("gpt_backup", 0), ("expdb", 0), ("tee1", 0),
                 ("boot0", INSTALLER.LIDAR_SECTOR_BYTES), ("boot0", 0)])
            report = json.loads(report_path.read_text())
            self.assertTrue(report["ok"])
            self.assertEqual(report["boot1"], "verified-unchanged")
            self.assertNotIn("boot1", {name for name, _, _ in brom.writes})

    def test_unreviewed_donor_is_refused_before_any_write(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            brom = self._Brom()
            with contextlib.ExitStack() as stack:
                self._patch(stack, brom)
                # Empty allowlist: either area's digest is enough to refuse.
                stack.enter_context(mock.patch.object(
                    INSTALLER, "LIDAR_DONORS",
                    {area: {} for area in INSTALLER.LIDAR_DONOR_AREAS}))
                with self.assertRaisesRegex(INSTALLER.InstallerError,
                                            "not a reviewed build"):
                    INSTALLER.lidar_backup(root / "chain", root / "backup")
            self.assertEqual(brom.writes, [])
            self.assertFalse((root / "backup" / "backup-manifest.json").exists())

    def test_reused_backup_with_an_unreviewed_donor_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backup = root / "backup"
            brom = self._Brom()
            with contextlib.ExitStack() as stack:
                self._patch(stack, brom)
                manifest = INSTALLER.lidar_backup(root / "chain", backup)
            with mock.patch.object(INSTALLER, "LIDAR_DONORS",
                                   {area: {} for area in INSTALLER.LIDAR_DONOR_AREAS}), \
                 self.assertRaisesRegex(INSTALLER.InstallerError, "not a reviewed build"):
                INSTALLER.lidar_verify_backup(backup, manifest)

    def test_missing_or_mismatched_backup_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backup = root / "backup"
            brom = self._Brom()
            with contextlib.ExitStack() as stack:
                self._patch(stack, brom)
                manifest = INSTALLER.lidar_backup(root / "chain", backup)
            (backup / "tee1.bin").unlink()
            with self.assertRaisesRegex(INSTALLER.InstallerError, "not usable"):
                INSTALLER.lidar_verify_backup(backup, manifest)
            (backup / "tee1.bin").write_bytes(b"\0" * dict(INSTALLER.LIDAR_BACKUP_SET)["tee1"])
            with self.assertRaisesRegex(INSTALLER.InstallerError, "manifest pins"):
                INSTALLER.lidar_verify_backup(backup, manifest)
            with self.assertRaisesRegex(INSTALLER.InstallerError, "not usable"):
                INSTALLER.lidar_drill(root / "chain", backup, manifest,
                                      backup / "drill-report.json")

    def test_drill_refuses_a_readback_mismatch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backup = root / "backup"
            brom = self._Brom()
            with contextlib.ExitStack() as stack:
                self._patch(stack, brom)
                manifest = INSTALLER.lidar_backup(root / "chain", backup)
                brom.mismatch = "tee1"
                with self.assertRaisesRegex(INSTALLER.InstallerError,
                                            "drill tee1: readback does not match"):
                    INSTALLER.lidar_drill(root / "chain", backup, manifest,
                                          backup / "drill-report.json")
            self.assertFalse((backup / "drill-report.json").exists())

    def test_backup_refuses_a_flaky_second_read_and_kaeru_expdb(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            brom = self._Brom()
            with contextlib.ExitStack() as stack:
                self._patch(stack, brom)
                brom.flaky = "lk_a"
                with self.assertRaisesRegex(INSTALLER.InstallerError, "not trustworthy"):
                    INSTALLER.lidar_backup(root / "chain", root / "backup")
                brom.flaky = None
                brom.areas["expdb"] = INSTALLER.LIDAR_KAERU_EXPDB_MAGIC + bytes(
                    dict(INSTALLER.LIDAR_BACKUP_SET)["expdb"] - 4)
                with self.assertRaisesRegex(INSTALLER.InstallerError, "already runs Kaeru"):
                    INSTALLER.lidar_backup(root / "chain", root / "backup2")

    def test_existing_manifest_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with contextlib.ExitStack() as stack:
                brom = self._Brom()
                self._patch(stack, brom)
                manifest = INSTALLER.lidar_backup(root / "chain", root / "backup")
            with self.assertRaisesRegex(INSTALLER.InstallerError, "never overwritten"):
                INSTALLER.lidar_backup(root / "chain", root / "backup")

    def test_gate_checks_the_preloader_before_the_drill(self):
        order: list[str] = []
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with mock.patch.object(INSTALLER, "require_backup_outside_checkout",
                                   side_effect=lambda path: Path(path)), \
                 mock.patch.object(INSTALLER, "lidar_brom_identity"), \
                 mock.patch.object(INSTALLER, "lidar_backup",
                                   side_effect=lambda *a, **k: order.append("backup") or
                                   root / "backup-manifest.json"), \
                 mock.patch.object(INSTALLER, "lidar_verify_backup",
                                   side_effect=lambda *a, **k: order.append("verify") or {}), \
                 mock.patch.object(INSTALLER, "lidar_select_preloader",
                                   side_effect=lambda *a, **k: order.append("preloader")), \
                 mock.patch.object(INSTALLER, "lidar_drill",
                                   side_effect=lambda *a, **k: order.append("drill")), \
                 mock.patch.object(INSTALLER, "lidar_stock_boot_gate",
                                   side_effect=lambda *a, **k: order.append("stock-boot")), \
                 mock.patch("builtins.input", return_value=""):
                INSTALLER.lidar_backup_and_drill(root / "chain", root / "backup",
                                                 prompt=lambda _: "stock-boot-ok")
        self.assertEqual(order, ["backup", "verify", "preloader", "drill", "stock-boot"])

    def test_a_foreign_preloader_is_refused_before_the_drill(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backup = root / "backup"
            brom = self._Brom()
            with contextlib.ExitStack() as stack:
                self._patch(stack, brom)
                stack.enter_context(mock.patch.object(
                    INSTALLER, "LIDAR_PRELOADER_SHA256", hashlib.sha256(b"2019").hexdigest()))
                with mock.patch.object(INSTALLER, "require_backup_outside_checkout",
                                       side_effect=lambda path: Path(path)), \
                     mock.patch("builtins.input", return_value=""):
                    with self.assertRaisesRegex(INSTALLER.InstallerError,
                                                "--lidar-preloader PATH"):
                        INSTALLER.lidar_backup_and_drill(root / "chain", backup)
            self.assertEqual(brom.writes, [])
            self.assertFalse((backup / INSTALLER.LIDAR_DRILL_REPORT).exists())

    def test_supplied_preloader_is_used_only_when_boot0_is_not_the_pinned_build(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "boot0.bin").write_bytes(b"2023-generation")
            (root / "boot1.bin").write_bytes(b"unit-boot1")
            records = {"boot0": {"file": "boot0.bin"}, "boot1": {"file": "boot1.bin"}}
            good = root / "owner-preloader.img"
            good.write_bytes(b"2019-build")
            wrong = root / "wrong.img"
            wrong.write_bytes(b"other")
            output = io.StringIO()
            with mock.patch.object(INSTALLER, "LIDAR_PRELOADER_SHA256",
                                   hashlib.sha256(b"2019-build").hexdigest()), \
                 contextlib.redirect_stdout(output):
                self.assertEqual(INSTALLER.lidar_select_preloader(root, records, good), good)
                self.assertIn("2023 build", output.getvalue())
                self.assertIn("RPMB anti-rollback", output.getvalue())
                with self.assertRaisesRegex(INSTALLER.InstallerError, "is not the pinned 2019 build"):
                    INSTALLER.lidar_select_preloader(root, records, wrong)
                with self.assertRaisesRegex(INSTALLER.InstallerError, "--lidar-preloader PATH"):
                    INSTALLER.lidar_select_preloader(root, records, None)
                (root / "boot0.bin").write_bytes(b"2019-build")
                self.assertEqual(INSTALLER.lidar_select_preloader(root, records, None),
                                 root / "boot0.bin")
            with self.assertRaisesRegex(INSTALLER.InstallerError, "full backup of both boot"):
                INSTALLER.lidar_select_preloader(root, {"boot0": {"file": "boot0.bin"}}, good)

    def test_restore_needs_the_typed_token_and_writes_boot1_from_the_same_unit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backup = root / "backup"
            brom = self._Brom()
            with contextlib.ExitStack() as stack:
                self._patch(stack, brom)
                stack.enter_context(mock.patch.object(INSTALLER, "require_backup_outside_checkout",
                                                      side_effect=lambda path: Path(path)))
                stack.enter_context(mock.patch.object(INSTALLER, "validate_lidar_chain_tools",
                                                      side_effect=lambda path: Path(path)))
                INSTALLER.lidar_backup(root / "chain", backup)
                originals = dict(brom.areas)
                for name in ("boot0", "expdb"):
                    brom.areas[name] = bytes(len(originals[name]))
                with self.assertRaisesRegex(INSTALLER.InstallerError, "not confirmed"):
                    INSTALLER.lidar_restore_stock(root / "chain", backup, prompt=lambda _: "yes")
                self.assertEqual(brom.writes, [])
                INSTALLER.lidar_restore_stock(root / "chain", backup,
                                              prompt=lambda _: INSTALLER.LIDAR_RESTORE_TOKEN)
            for name in INSTALLER.LIDAR_RESTORE_ORDER:
                self.assertEqual(brom.areas[name], originals[name], name)
            self.assertIn("boot1", {name for name, _, _ in brom.writes})
            boot0_offsets = [offset for name, offset, _ in brom.writes if name == "boot0"]
            self.assertEqual(boot0_offsets[-1], 0)

    def test_restore_refuses_a_backup_from_a_different_unit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backup = root / "backup"
            brom = self._Brom()
            with contextlib.ExitStack() as stack:
                self._patch(stack, brom)
                stack.enter_context(mock.patch.object(INSTALLER, "require_backup_outside_checkout",
                                                      side_effect=lambda path: Path(path)))
                stack.enter_context(mock.patch.object(INSTALLER, "validate_lidar_chain_tools",
                                                      side_effect=lambda path: Path(path)))
                INSTALLER.lidar_backup(root / "chain", backup)
                gpt = bytearray(brom.areas["gpt"])
                gpt[56:72] = bytes(range(16, 32))
                brom.areas["gpt"] = bytes(gpt)
                with self.assertRaisesRegex(INSTALLER.InstallerError,
                                            "different unit"):
                    INSTALLER.lidar_restore_stock(
                        root / "chain", backup,
                        prompt=lambda _: INSTALLER.LIDAR_RESTORE_TOKEN)
            self.assertEqual(brom.writes, [])

    def test_restore_refuses_a_backup_without_a_unit_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backup = root / "backup"
            brom = self._Brom()
            with contextlib.ExitStack() as stack:
                self._patch(stack, brom)
                stack.enter_context(mock.patch.object(INSTALLER, "require_backup_outside_checkout",
                                                      side_effect=lambda path: Path(path)))
                stack.enter_context(mock.patch.object(INSTALLER, "validate_lidar_chain_tools",
                                                      side_effect=lambda path: Path(path)))
                INSTALLER.lidar_backup(root / "chain", backup)
                manifest_path = backup / INSTALLER.LIDAR_BACKUP_MANIFEST
                manifest = json.loads(manifest_path.read_text())
                del manifest["unit"]
                manifest_path.write_text(json.dumps(manifest))
                with self.assertRaisesRegex(INSTALLER.InstallerError, "unit"):
                    INSTALLER.lidar_restore_stock(
                        root / "chain", backup,
                        prompt=lambda _: INSTALLER.LIDAR_RESTORE_TOKEN)
            self.assertEqual(brom.writes, [])

    def test_restore_refuses_a_boot1_file_that_does_not_match_its_digest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backup = root / "backup"
            brom = self._Brom()
            with contextlib.ExitStack() as stack:
                self._patch(stack, brom)
                stack.enter_context(mock.patch.object(INSTALLER, "require_backup_outside_checkout",
                                                      side_effect=lambda path: Path(path)))
                stack.enter_context(mock.patch.object(INSTALLER, "validate_lidar_chain_tools",
                                                      side_effect=lambda path: Path(path)))
                INSTALLER.lidar_backup(root / "chain", backup)
                boot1 = bytearray((backup / "boot1.bin").read_bytes())
                boot1[0] ^= 0xFF
                (backup / "boot1.bin").write_bytes(bytes(boot1))
                with self.assertRaisesRegex(INSTALLER.InstallerError, "boot1"):
                    INSTALLER.lidar_restore_stock(
                        root / "chain", backup,
                        prompt=lambda _: INSTALLER.LIDAR_RESTORE_TOKEN)
            self.assertEqual(brom.writes, [])

    def test_restore_fails_when_boot1_readback_does_not_match(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backup = root / "backup"
            brom = self._Brom()
            with contextlib.ExitStack() as stack:
                self._patch(stack, brom)
                stack.enter_context(mock.patch.object(INSTALLER, "require_backup_outside_checkout",
                                                      side_effect=lambda path: Path(path)))
                stack.enter_context(mock.patch.object(INSTALLER, "validate_lidar_chain_tools",
                                                      side_effect=lambda path: Path(path)))
                INSTALLER.lidar_backup(root / "chain", backup)
                brom.mismatch = "boot1"
                with self.assertRaisesRegex(INSTALLER.InstallerError,
                                            "restore boot1: readback does not match"):
                    INSTALLER.lidar_restore_stock(
                        root / "chain", backup,
                        prompt=lambda _: INSTALLER.LIDAR_RESTORE_TOKEN)

    def test_a_reused_backup_with_a_foreign_preloader_is_refused_before_the_drill(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backup = root / "backup"
            brom = self._Brom()
            with contextlib.ExitStack() as stack:
                self._patch(stack, brom)
                manifest = INSTALLER.lidar_backup(root / "chain", backup)
                stack.enter_context(mock.patch.object(
                    INSTALLER, "LIDAR_PRELOADER_SHA256", hashlib.sha256(b"2019").hexdigest()))
                with mock.patch.object(INSTALLER, "require_backup_outside_checkout",
                                       side_effect=lambda path: Path(path)), \
                     mock.patch("builtins.input", return_value=""):
                    with self.assertRaisesRegex(INSTALLER.InstallerError,
                                                "--lidar-preloader PATH"):
                        INSTALLER.lidar_backup_and_drill(root / "chain", backup)
            self.assertEqual(brom.writes, [])
            self.assertFalse((backup / INSTALLER.LIDAR_DRILL_REPORT).exists())


class LidarHardwareAcceptanceTests(unittest.TestCase):
    """The CLI installer refuses an unaccepted descriptor unless told explicitly."""

    def test_acceptance_table_matches_the_target_descriptors(self):
        descriptors = {}
        for path in (ROOT / "release/targets").glob("*.json"):
            value = json.loads(path.read_text(encoding="utf-8"))
            descriptors[value["target_id"]] = value["hardware_accepted"]
        self.assertEqual(INSTALLER.TARGET_HARDWARE_ACCEPTED, descriptors)
        self.assertEqual(set(descriptors), set(INSTALLER.TARGET_INDEX))

    def test_unaccepted_target_is_refused_without_the_opt_in(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with mock.patch.object(INSTALLER, "require_host_commands"), \
                 mock.patch.object(INSTALLER, "prepare_fastboot_tools",
                                    return_value="fastboot"), \
                 self.assertRaisesRegex(INSTALLER.InstallerError, "hardware acceptance"):
                INSTALLER.one_shot(
                    None, None, cache_root=root / "cache", state_root=root / "state",
                    release_tag="libreecho-v0.1.0", execute_hardware=True, target="lidar")
        INSTALLER.require_target_hardware_acceptance("lidar", allow_unaccepted=True)
        INSTALLER.require_target_hardware_acceptance("radar_puffin")

    def test_stock_lidar_backs_up_before_the_chain_write(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "bundle.tar").write_bytes(b"bundle")
            order: list[str] = []
            manifest = {"boot": {"name": "boot.img", "sha256": "a" * 64}}
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(INSTALLER, "adb_forward_command"))
                stack.enter_context(mock.patch.object(INSTALLER, "require_host_commands"))
                stack.enter_context(mock.patch.object(INSTALLER, "prepare_fastboot_tools",
                                                      return_value="fastboot"))
                stack.enter_context(mock.patch.object(INSTALLER, "_require_lidar_pyusb"))
                stack.enter_context(mock.patch.object(INSTALLER, "lidar_bootchain_required",
                                                      return_value=True))
                stack.enter_context(mock.patch.object(INSTALLER, "validate_lidar_chain"))
                stack.enter_context(mock.patch.object(INSTALLER, "default_lidar_chain_dir",
                                                      return_value=root / "chain"))
                stack.enter_context(mock.patch.object(INSTALLER, "default_lidar_backup_dir",
                                                      return_value=root / "backup"))
                stack.enter_context(mock.patch.object(INSTALLER, "lidar_prepare_chain_tools"))
                stack.enter_context(mock.patch.object(INSTALLER, "validate_lidar_chain_tools"))
                stack.enter_context(mock.patch.object(INSTALLER, "lidar_build_chain_images"))
                stack.enter_context(mock.patch.object(
                    INSTALLER, "lidar_backup_and_drill",
                    side_effect=lambda *a, **k: order.append("backup")))
                chain_write = stack.enter_context(mock.patch.object(
                    INSTALLER, "install_lidar_chain",
                    side_effect=INSTALLER.InstallerError("stop after the chain write")))
                stack.enter_context(mock.patch.object(
                    INSTALLER, "_prepare", return_value=(manifest, root / "bundle.tar")))
                stack.enter_context(mock.patch.object(INSTALLER, "validate_public_boot_image"))
                with self.assertRaisesRegex(INSTALLER.InstallerError,
                                            "stop after the chain write"):
                    INSTALLER.one_shot(
                        root / "release", None, cache_root=root / "cache",
                        state_root=root / "state", release_tag="libreecho-v0.1.0",
                        fastboot_bin="fastboot", adb_bin="adb", fastboot_serial="auto",
                        execute_hardware=True, open_browser=False, target="lidar",
                        build_lidar_chain=True, allow_unaccepted_target=True)
        self.assertEqual(order, ["backup"])
        self.assertEqual(chain_write.call_args.kwargs["backup_dir"], root / "backup")


class LidarBackupBehaviourTests(unittest.TestCase):
    """The Lidar install writes userdata and the two boot slots after the chain.

    The stock-unit path first backs up the boot chain and proves a restore
    (``lidar_backup_and_drill``); this class drives a unit already on Kaeru, so
    its write shape stays userdata plus the boot slots, like Radar and Biscuit.
    """

    tag = "radar-puffin-v0.14.6"
    prefix = "libreecho-lidar-v0.14.6"

    def _release(self, root: Path) -> Path:
        release = root / "release"
        release.mkdir()
        boot = bytearray(INSTALLER.BOOT_BYTES)
        boot[:8] = b"ANDROID!"
        struct.pack_into("<I", boot, 8, 1)
        boot[64:64 + len(INSTALLER.BOOTOPT_LIDAR)] = INSTALLER.BOOTOPT_LIDAR
        files = {
            f"{self.prefix}-boot.img": bytes(boot),
            f"{self.prefix}-ota-public-key.hex": b"a" * 64 + b"\n",
            f"{self.prefix}-installer.py": b"# verified fixture installer\n",
            f"{self.prefix}-release-notes.md": b"# fixture\n",
        }
        for name, data in files.items():
            (release / name).write_bytes(data)
        records = {name: {"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                   for name, data in files.items()}
        manifest = {
            "schema": INSTALLER.SCHEMA, "release": self.tag, "board": "lidar",
            "soc": "mt8167", "image_profile": "ota", "service_profile": "production",
            "boot": records[f"{self.prefix}-boot.img"],
            "ota_public_key": records[f"{self.prefix}-ota-public-key.hex"],
            "features": [],
            # Lidar has no Amonet payload: the manifest keeps the key and leaves
            # the record empty.
            "amonet": {},
        }
        bundle = release / f"{self.prefix}-initial-install.tar"
        with tarfile.open(bundle, "w") as archive:
            data = json.dumps(manifest).encode()
            item = tarfile.TarInfo("manifest.json"); item.size = len(data)
            archive.addfile(item, io.BytesIO(data))
            for name in files:
                if not name.endswith(("-installer.py", "-release-notes.md")):
                    archive.add(release / name, arcname=name)
        (release / f"{self.prefix}-SHA256SUMS").write_text(
            "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
                    for path in sorted(release.iterdir()) if path.is_file()))
        return release

    def _command(self, calls):
        def run(argv, timeout, *, check=True):
            calls.append(list(argv))
            if argv[-2:] == ["oem", "kaeru-version"]:
                return subprocess.CompletedProcess(argv, 0, "", "(bootloader) kaeru-v2\nOKAY\n")
            if "partition-size:" in argv[-1]:
                name = argv[-1].split(":", 1)[1]
                value = "0x1000000" if name in ("boot_a", "boot_b") else ""
                return subprocess.CompletedProcess(argv, 0, "", f"partition-size:{name}: {value}\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return run

    def test_lidar_writes_only_userdata_and_boot_slots(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            release = self._release(root)
            calls: list = []
            formatted: list = []
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(INSTALLER, "require_host_commands"))
                stack.enter_context(mock.patch.object(INSTALLER, "prepare_fastboot_tools", return_value="fake-fastboot"))
                stack.enter_context(mock.patch.object(INSTALLER, "fastboot_devices", return_value=["SERIAL"]))
                stack.enter_context(mock.patch.object(INSTALLER, "select_fastboot_serial", return_value="SERIAL"))
                stack.enter_context(mock.patch.object(INSTALLER, "wait_for_fastboot_serial", return_value="SERIAL"))
                stack.enter_context(mock.patch.object(INSTALLER, "verify_fastboot_product", return_value="lidar"))
                stack.enter_context(mock.patch.object(
                    INSTALLER, "format_userdata_in_fastboot", side_effect=lambda *a, **k: formatted.append("userdata")))
                stack.enter_context(mock.patch.object(INSTALLER, "reboot_to_installed_system"))
                stack.enter_context(mock.patch.object(INSTALLER, "wait_for_first_boot_adb"))
                stack.enter_context(mock.patch.object(INSTALLER, "collect_adb_diagnostics"))
                stack.enter_context(mock.patch.object(INSTALLER, "verify_adb_payload_readback"))
                stack.enter_context(mock.patch.object(INSTALLER, "stage_device_features"))
                stack.enter_context(mock.patch.object(INSTALLER, "_complete_install", return_value={"phase": "WEBUI_FORWARDED"}))
                expdb_gate = stack.enter_context(mock.patch.object(
                    INSTALLER, "require_lidar_expdb_generation", return_value="kaeru-v2"))
                # Host dependencies belong to the preflight; this test drives the
                # write shape with a stubbed transport.
                stack.enter_context(mock.patch.object(INSTALLER, "_require_lidar_pyusb"))
                stack.enter_context(mock.patch.object(INSTALLER, "_run_command", side_effect=self._command(calls)))
                result = INSTALLER.one_shot(
                    release, None, cache_root=root / "cache", state_root=root / "state",
                    install_id="test", release_tag=self.tag, fastboot_bin="fake-fastboot",
                    adb_bin="fake-adb", fastboot_serial="auto", execute_hardware=True,
                    open_browser=False, target="lidar", allow_unaccepted_target=True)

        self.assertEqual(result["phase"], "WEBUI_FORWARDED")
        self.assertEqual(formatted, ["userdata"])
        expdb_gate.assert_called()
        flashed = [call[call.index("flash") + 1] for call in calls if "flash" in call]
        self.assertEqual(flashed, ["boot_a", "boot_b"])
        self.assertEqual(set(flashed) | set(formatted), {"userdata", "boot_a", "boot_b"})
        self.assertEqual(flashed, INSTALLER.TARGET_INDEX["lidar"]["boot_slots"])
        lowered = " ".join(" ".join(call) for call in calls).lower()
        for forbidden in ("erase", "pull", "dump"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, lowered)
        # Radar and Biscuit keep the same userdata-only shape.
        for target in ("radar_puffin", "biscuit"):
            self.assertEqual(set(INSTALLER.TARGET_INDEX[target]["boot_slots"]) | {"userdata"},
                             {"userdata", "boot_a", "boot_b"})

    def test_formatting_lidar_userdata_flashes_only_userdata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fake_executable(root, "mke2fs")
            fake_executable(root, "dumpe2fs")
            flashes: list = []
            budgets: list = []
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(INSTALLER, "verify_fastboot_product", return_value="lidar"))
                stack.enter_context(mock.patch.object(
                    INSTALLER, "_fastboot_partition_size", return_value=9974751 * 512))
                stack.enter_context(mock.patch.object(INSTALLER, "_userdata_ext4_features", return_value="extents"))
                stack.enter_context(mock.patch.object(INSTALLER, "_run_command",
                                                      return_value=subprocess.CompletedProcess([], 0, "", "")))
                def write_sparse(_raw, sparse, _size, _metadata, budget):
                    budgets.append(budget)
                    Path(sparse).write_bytes(b"sparse")
                    return 1234
                def validate_sparse(_sparse, _size, budget):
                    budgets.append(budget)
                    return 1234
                stack.enter_context(mock.patch.object(INSTALLER, "_write_userdata_sparse", side_effect=write_sparse))
                stack.enter_context(mock.patch.object(INSTALLER, "_validate_android_sparse_image", side_effect=validate_sparse))
                stack.enter_context(mock.patch.object(INSTALLER, "_run_command_with_heartbeat",
                                                      side_effect=lambda argv, *a, **k: flashes.append(list(argv))))
                INSTALLER.format_userdata_in_fastboot(str(root / "fastboot"), "SERIAL", 30)
        self.assertEqual(len(flashes), 1)
        self.assertEqual(flashes[0][flashes[0].index("flash") + 1], "userdata")
        self.assertEqual(budgets, [INSTALLER.USERDATA_WRITE_BUDGETS["lidar"]] * 2)


class RadarKaeruMigrationKitTests(unittest.TestCase):
    """migrate.sh against a fake adb/fastboot and a file-backed radar (issue #325)."""

    def make_device(self, tmp: Path, *, expdb: bytes | None = None, profile: str | None = "ota",
                    target: str | None = None, request: str | None = None, dmesg: str = "",
                    kallsyms: str = "c0008000 T stext\n", gpt_plain: bool = False,
                    rows=None, product: str | None = None) -> Path:
        dev = tmp / "device"
        for sub in ("dev", "sys/block/mmcblk0boot0", "proc", "tmp", "data", "etc/libreecho", "devbin"):
            (dev / sub).mkdir(parents=True, exist_ok=True)
        (dev / "dev" / "null").symlink_to("/dev/null")
        sizes = {3: 1 << 20, 4: 5 << 20, 5: 1 << 20, 6: 5 << 20, 7: 10 << 20, 8: 1025 * 512}
        names = {3: "lk_a", 4: "tee1", 5: "lk_b", 6: "tee2", 7: "expdb", 8: "misc",
                 10: "boot_a" if gpt_plain else "boot_a_x", 11: "boot_b" if gpt_plain else "boot_b_x"}
        for number, size in sizes.items():
            (dev / "dev" / f"mmcblk0p{number}").write_bytes(b"\0" * size)
        (dev / "dev" / "mmcblk0p3").write_bytes(b"\0" * 64 + b"biscuit-lk-build\0".ljust((1 << 20) - 64, b"\0"))
        if expdb is not None:
            (dev / "dev" / "mmcblk0p7").write_bytes(expdb.ljust(10 << 20, b"\0"))
        misc = bytearray(b"\x5a" * (1025 * 512)); misc[0x360:0x367] = MISC_BCB
        (dev / "dev" / "mmcblk0p8").write_bytes(bytes(misc))
        (dev / "dev" / "mmcblk0boot0").write_bytes(b"EMMC_BOOT".ljust(1 << 20, b"\0"))
        for number, name in names.items():
            (dev / "sys/class/block" / f"mmcblk0p{number}").mkdir(parents=True)
            (dev / "sys/class/block" / f"mmcblk0p{number}" / "uevent").write_text(
                f"MAJOR=179\nMINOR={number}\nPARTN={number}\nPARTNAME={name}\n")
        (dev / "sys/block/mmcblk0boot0/force_ro").write_text("1\n")
        rows = tuple(RADAR_X_LAYOUT if rows is None else rows)
        if gpt_plain:
            rows = plain_rows(rows)
        primary, backup = radar_gpt_images(rows)
        with open(dev / "dev" / "mmcblk0", "wb") as disk:
            disk.truncate(RADAR_DISK_SECTORS * 512)
            disk.write(primary)
            disk.seek((RADAR_DISK_SECTORS - 33) * 512)
            disk.write(backup)
        (dev / "proc" / "partitions").write_text(
            "major minor  #blocks  name\n\n" + f" 179        0    {RADAR_DISK_SECTORS // 2} mmcblk0\n"
            + "".join(f" 179 {n} {c // 2} mmcblk0p{n}\n" for n, (_, _, c) in enumerate(rows, 1))
            + " 179       32       4096 mmcblk0boot0\n")
        (dev / "proc" / "kallsyms").write_text(kallsyms)
        (dev / "dmesg").write_text(dmesg)
        (dev / "init").write_text("printf FASTBOOT_PLEASE > \"$EXPDB\"\n" * 4)
        if profile is not None:
            (dev / "etc/libreecho/image-profile").write_text(profile + "\n")
        if target is not None:
            (dev / "etc/libreecho/target").write_text(target)
        if request == "file":
            (dev / "tmp" / "reboot.request").write_text("fastboot")
        for name, body in FAKE_DEVBIN.items():
            (dev / "devbin" / name).write_text(body)
            (dev / "devbin" / name).chmod(0o755)
        if product is not None:
            (dev / "product").write_text(product + "\n")
        return dev

    def run_kit(self, tmp: Path, device: Path, *flags: str) -> subprocess.CompletedProcess:
        if not (tmp / "kit").exists():
            shutil.copytree(KAERU_KIT, tmp / "kit")
            (tmp / "bin").mkdir()
            for name, body in (("adb", FAKE_ADB), ("fastboot", FAKE_FASTBOOT)):
                (tmp / "bin" / name).write_text(f"#!{sys.executable}\n{body}")
                (tmp / "bin" / name).chmod(0o755)
        env = dict(os.environ, PATH=f"{tmp / 'bin'}:{os.environ['PATH']}", FAKE_DEVICE=str(device))
        return subprocess.run(["bash", str(tmp / "kit" / "migrate.sh"), "-s", "TEST", *flags],
                              capture_output=True, text=True, env=env, timeout=300)

    @staticmethod
    def adb_log(device: Path) -> list[list[str]]:
        path = device / "adb.log"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    @staticmethod
    def first(entries, predicate, start: int = 0) -> int:
        return next((i for i, e in enumerate(entries) if i >= start and predicate(e)), -1)

    @staticmethod
    def shell(fragment: str):
        return lambda e: e[:1] == ["shell"] and fragment in " ".join(e[1:])

    @staticmethod
    def is_write(entry) -> bool:
        return entry[:1] == ["push"] or (entry[:1] == ["shell"] and " of=" in " ".join(entry[1:]))

    def assert_no_forbidden_reboot(self, device: Path) -> None:
        for entry in self.adb_log(device):
            self.assertNotIn(entry[:1], (["reboot"], ["reboot-bootloader"], ["root"]), entry)
            text = " ".join(entry[1:])
            if entry[:1] == ["shell"] and re.search(r"(?<![\w./])reboot(?![\w.])", text):
                self.assertEqual(text, "sync; sync; reboot -f", entry)
        path = device / "fastboot.log"
        for line in (path.read_text().splitlines() if path.exists() else []):
            for word in ("reboot", "reboot-bootloader", "flash", "erase", "oem", "boot", "continue"):
                self.assertNotIn(word, json.loads(line), line)

    def assert_nothing_written(self, device: Path, result) -> None:
        self.assertNotEqual(result.returncode, 0, result.stdout)
        entries = self.adb_log(device)
        self.assertEqual([e for e in entries if self.is_write(e)], [], result.stdout)
        self.assertEqual(self.first(entries, self.shell("mkdir /tmp/reboot.request")), -1)
        self.assertFalse((device / "events").exists())
        self.assert_no_forbidden_reboot(device)

    def test_full_migration_guards_then_reboots_only_with_reboot_f(self) -> None:
        kaeru = (KAERU_KIT / "stage" / "radar-kaeru.bin").read_bytes()
        with tempfile.TemporaryDirectory() as temporary:
            tmp = Path(temporary)
            device = self.make_device(tmp, expdb=b"")
            misc_before = (device / "dev" / "mmcblk0p8").read_bytes()
            result = self.run_kit(tmp, device, "--verify")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for text in ("reboot guard in place", "expdb re-verified", "expdb is read-only",
                         "misc force-fastboot marker written", "VERIFY OK: product=RADAR", "ALLDONE",
                         "--reinstall --target radar_puffin --install-id <new-name>"):
                self.assertIn(text, result.stdout)
            entries = self.adb_log(device)
            guard = self.first(entries, self.shell("mkdir /tmp/reboot.request"))
            first_write = self.first(entries, self.is_write)
            self.assertGreaterEqual(guard, 0)
            self.assertLess(guard, first_write)
            last_gpt = max(i for i, e in enumerate(entries) if self.shell("of=/dev/mmcblk0 ")(e))
            verify = self.first(entries, self.shell("if=/dev/mmcblk0p7 bs=8 skip=0 "), last_gpt)
            setro = self.first(entries, self.shell("blockdev --setro /dev/mmcblk0p7"))
            marker = self.first(entries, self.shell("of=/dev/mmcblk0p8"))
            reboot = self.first(entries, lambda e: e == ["shell", "sync; sync; reboot -f"])
            self.assertTrue(last_gpt < verify < setro < marker < reboot, (last_gpt, verify, setro, marker, reboot))
            self.assertEqual(reboot, max(i for i, e in enumerate(entries) if e[:1] == ["shell"]))
            self.assertEqual((device / "events").read_text(), "reboot -f\n")
            self.assert_no_forbidden_reboot(device)
            self.assertTrue((device / "tmp" / "reboot.request").is_dir())
            self.assertTrue((device / "dev" / "mmcblk0p7.ro").exists())
            self.assertEqual((device / "dev" / "mmcblk0p7").read_bytes()[:len(kaeru)], kaeru)
            misc_after = (device / "dev" / "mmcblk0p8").read_bytes()
            self.assertEqual(misc_after[:16], b"FASTBOOT_PLEASE\0")
            self.assertEqual(misc_after[16:], misc_before[16:])
            self.assertEqual(misc_after[0x360:0x367], MISC_BCB)
            # misc is backed up with the other partitions, before it is written.
            self.assertEqual((tmp / "kit" / "backup" / "p8.img").read_bytes(), misc_before)
            misc_sha = hashlib.sha256(misc_before).hexdigest()
            self.assertIn(f"{misc_sha}  backup/p8.img", (tmp / "kit" / "backup" / "MANIFEST.sha256").read_text())
            events = [json.loads(line) for line in (tmp / "kit" / "migration.jsonl").read_text().splitlines()]
            self.assertIn({"event": "backup_p8", "sha256": misc_sha},
                          [{"event": e["event"], "sha256": e["sha256"]} for e in events])
            order = [e["event"] for e in events]
            self.assertLess(order.index("backup_p8"), order.index("write_lk.bin"))
            self.assertLess(order.index("gpt_write"), order.index("expdb_chain_verified"))

    def test_gpt_fix_on_converted_unit_ends_in_guarded_reboot(self) -> None:
        kaeru = (KAERU_KIT / "stage" / "radar-kaeru.bin").read_bytes()
        with tempfile.TemporaryDirectory() as temporary:
            tmp = Path(temporary)
            device = self.make_device(tmp, expdb=kaeru)
            result = self.run_kit(tmp, device, "--gpt-fix", "--verify")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            entries = self.adb_log(device)
            self.assertLess(self.first(entries, self.shell("mkdir /tmp/reboot.request")), self.first(entries, self.is_write))
            self.assertEqual(len(list((tmp / "kit" / "backup").glob("p8-*.img"))), 1)
            self.assertEqual((device / "dev" / "mmcblk0p8").read_bytes()[:16], b"FASTBOOT_PLEASE\0")
            self.assertEqual((device / "events").read_text(), "reboot -f\n")
            self.assertIn("VERIFY OK", result.stdout)
            self.assert_no_forbidden_reboot(device)

    def test_refusals_write_nothing(self) -> None:
        kaeru = (KAERU_KIT / "stage" / "radar-kaeru.bin").read_bytes()
        clobbered = b"FASTBOOT_PLEASE" + kaeru[15:]
        cases = {
            "request file": ({"request": "file"}, (), "reboot request is pending"),
            "development profile": ({"profile": "development"}, (), "DEVELOPMENT-profile"),
            "missing profile": ({"profile": None}, (), "cannot confirm the image profile"),
            "dot target, full migration": ({"target": "target_id=biscuit\n"}, (), "Echo 2nd Gen (radar_puffin) only"),
            "unknown target": ({"target": "target_id=other\n"}, (), "not radar_puffin or biscuit"),
            "kernel writer (dmesg)": ({"dmesg": "[ 0.5] echo-marker: FASTBOOT_PLEASE written\n"}, (), "echo-marker"),
            "kernel writer (symbol)": ({"kallsyms": "c0f00000 t echo_fastboot_marker_init\n"}, (), "echo-marker"),
            "clobbered kaeru": ({"expdb": clobbered}, (), "CLOBBERED kaeru chain"),
            "clobbered kaeru, gpt-fix": ({"expdb": clobbered}, ("--gpt-fix",), "CLOBBERED kaeru chain"),
            "zeroed head, kaeru body": ({"expdb": b"\0" * 64 + kaeru[64:]}, (), "CLOBBERED kaeru chain"),
        }
        for name, (device_args, flags, message) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as temporary:
                tmp = Path(temporary)
                device = self.make_device(tmp, **{"expdb": b"", **device_args})
                result = self.run_kit(tmp, device, *flags)
                self.assertIn(message, result.stdout)
                self.assert_nothing_written(device, result)
                if name == "request file":
                    self.assertTrue((device / "tmp" / "reboot.request").is_file())
                if name.startswith("clobbered"):
                    self.assertNotIn("old chain", result.stdout)
                    self.assertNotIn("already converted", result.stdout)
                    self.assertEqual((device / "dev" / "mmcblk0p7").read_bytes()[:len(clobbered)], clobbered)

    def test_target_file_and_dry_run(self) -> None:
        for target in ("target_id=radar_puffin\n", None):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temporary:
                tmp = Path(temporary)
                device = self.make_device(tmp, expdb=b"", target=target)
                result = self.run_kit(tmp, device, "--dry-run")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("DRY RUN complete", result.stdout)
                self.assertIn("pre-0.14 image" if target is None else "image target: radar_puffin", result.stdout)
                self.assertFalse((device / "tmp" / "reboot.request").exists())  # dry run leaves adb reboot alone
                self.assertTrue((tmp / "kit" / "backup" / "p8.img").exists())
                self.assertEqual((device / "dev" / "mmcblk0p8").read_bytes()[:16], b"\x5a" * 16)
                self.assertFalse((device / "events").exists())
                self.assert_no_forbidden_reboot(device)

    def test_separate_verify_never_reboots(self) -> None:
        kaeru = (KAERU_KIT / "stage" / "radar-kaeru.bin").read_bytes()
        with tempfile.TemporaryDirectory() as temporary:
            tmp = Path(temporary)
            device = self.make_device(tmp, expdb=kaeru)
            on_adb = self.run_kit(tmp, device, "--verify")
            self.assertEqual(on_adb.returncode, 0, on_adb.stdout + on_adb.stderr)
            self.assertIn("--gpt-fix --verify", on_adb.stdout)
            self.assertEqual([e for e in self.adb_log(device) if self.is_write(e)], [])
            (device / "fastboot-mode").write_text("")
            (device / "adb.log").unlink()
            in_fastboot = self.run_kit(tmp, device, "--verify")
            self.assertEqual(in_fastboot.returncode, 0, in_fastboot.stdout + in_fastboot.stderr)
            self.assertIn("read-only fastboot check", in_fastboot.stdout)
            self.assertIn("VERIFY OK: product=RADAR", in_fastboot.stdout)
            self.assertEqual([e for e in self.adb_log(device) if e[:1] == ["shell"]], [])
            self.assertFalse((device / "events").exists())
            self.assert_no_forbidden_reboot(device)

    # ---- Echo Dot (biscuit) already on the Kaeru chain with the legacy `_x` table (#378)

    @staticmethod
    def disk_gpt(device: Path) -> tuple[bytes, bytes]:
        data = (device / "dev" / "mmcblk0").read_bytes()
        return data[:34 * 512], data[-33 * 512:]

    @staticmethod
    def chain_bytes(device: Path) -> dict[str, bytes]:
        return {name: (device / "dev" / name).read_bytes()
                for name in ("mmcblk0p3", "mmcblk0p4", "mmcblk0p5", "mmcblk0p6", "mmcblk0p7", "mmcblk0boot0")}

    def biscuit_device(self, tmp: Path, **kwargs) -> Path:
        kaeru = (KAERU_KIT / "stage" / "radar-kaeru.bin").read_bytes()
        args = {"expdb": kaeru, "target": "target_id=biscuit\n", "product": "BISCUIT", **kwargs}
        return self.make_device(tmp, **args)

    def test_biscuit_gpt_fix_converts_x_table_to_pinned_layout(self) -> None:
        for rows in (BISCUIT_X_LAYOUT, BISCUIT_X_LAYOUT_UD2153472):
            userdata = next(r for r in rows if r[0] == "userdata")
            with self.subTest(userdata=userdata[2]), tempfile.TemporaryDirectory() as temporary:
                tmp = Path(temporary)
                device = self.biscuit_device(tmp, rows=rows)
                original = self.disk_gpt(device)
                chain = self.chain_bytes(device)
                misc_before = (device / "dev" / "mmcblk0p8").read_bytes()

                dry = self.run_kit(tmp, device, "--gpt-fix", "--dry-run")
                self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
                self.assertIn("image target: biscuit", dry.stdout)
                self.assertIn("verified LK -> kaeru chain (Echo Dot)", dry.stdout)
                self.assertIn("DRY RUN: GPT conversion validated", dry.stdout)
                self.assertEqual(self.disk_gpt(device), original)
                self.assertFalse((device / "tmp" / "reboot.request").exists())
                self.assertFalse((device / "events").exists())
                self.assertEqual((tmp / "kit" / "backup" / "gpt-primary-orig.bin").read_bytes(), original[0])

                done = self.run_kit(tmp, device, "--gpt-fix", "--verify")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                for text in ("reboot guard in place", "GPT-FIX OK", "primary GPT written + readback OK",
                             "expdb re-verified", "misc force-fastboot marker written",
                             "VERIFY OK: product=BISCUIT, unlocked", "--reinstall --target biscuit", "ALLDONE"):
                    self.assertIn(text, done.stdout)
                # The pinned layout: stores renamed in place, wrappers gone, userdata unchanged.
                self.assertEqual(self.disk_gpt(device), radar_gpt_images(plain_rows(rows)))
                self.assertIn(userdata, plain_rows(rows))
                # The boot chain and the misc BCB are never touched on a Dot.
                self.assertEqual(self.chain_bytes(device), chain)
                misc_after = (device / "dev" / "mmcblk0p8").read_bytes()
                self.assertEqual(misc_after[:16], b"FASTBOOT_PLEASE\0")
                self.assertEqual(misc_after[16:], misc_before[16:])
                self.assertEqual((device / "events").read_text(), "reboot -f\n")
                entries = self.adb_log(device)
                self.assertFalse(any(self.shell(f"stage/{name}")(e) or e[:1] == ["push"] and name in e[1]
                                     for e in entries for name in ("lk.bin", "preloader.img", "tz.img",
                                                                    "tee-payload.bin", "radar-kaeru.bin")))
                self.assert_no_forbidden_reboot(device)

                # --gpt-restore puts the saved Dot `_x` table back through the same guarded path.
                (device / "fastboot-mode").unlink()
                (device / "events").unlink()
                (device / "tmp" / "reboot.request").rmdir()
                restored = self.run_kit(tmp, device, "--gpt-restore")
                self.assertEqual(restored.returncode, 0, restored.stdout + restored.stderr)
                self.assertIn("GPT restored.", restored.stdout)
                self.assertEqual(self.disk_gpt(device), original)
                self.assertEqual((device / "events").read_text(), "reboot -f\n")
                self.assert_no_forbidden_reboot(device)

    def test_biscuit_refusals_write_nothing(self) -> None:
        kaeru = (KAERU_KIT / "stage" / "radar-kaeru.bin").read_bytes()
        persist_odd = tuple((n, s, 16384 if n == "persist" else c) for n, s, c in BISCUIT_X_LAYOUT)
        userdata_odd = tuple((n, s, 2145280 if n == "userdata" else c) for n, s, c in BISCUIT_X_LAYOUT)
        migration_only = "Echo 2nd Gen (radar_puffin) only"
        no_chain = "does not hold a verified LK -> kaeru chain"
        bad_table = "not the reviewed Echo Dot _x table"
        cases = {
            "full migration": ({}, (), migration_only),
            "full migration dry run": ({}, ("--dry-run",), migration_only),
            "chain-only migration": ({}, ("--no-gpt-fix",), migration_only),
            "no-gpt-fix with gpt-fix": ({}, ("--gpt-fix", "--no-gpt-fix"), migration_only),
            "old chain, zeroed expdb": ({"expdb": b""}, ("--gpt-fix",), no_chain),
            "old chain, marker": ({"expdb": b"FASTBOOT_PLEASE\0"}, ("--gpt-fix", "--dry-run"), no_chain),
            "clobbered chain": ({"expdb": b"FASTBOOT_PLEASE" + kaeru[15:]}, ("--gpt-fix",), no_chain),
            "old chain, verify": ({"expdb": b""}, ("--verify",), no_chain),
            "old chain, gpt-restore": ({"expdb": b""}, ("--gpt-restore",), no_chain),
            "plain table": ({"gpt_plain": True}, ("--gpt-fix",), bad_table),
            "wrong partition size": ({"rows": persist_odd}, ("--gpt-fix",), bad_table),
            "wrong userdata size": ({"rows": userdata_odd}, ("--gpt-fix", "--dry-run"), bad_table),
            "target mismatch": ({}, ("--gpt-fix", "--target=radar_puffin"), "does not match"),
            "no saved GPT": ({}, ("--gpt-restore",), "no saved GPT"),
        }
        for name, (device_args, flags, message) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as temporary:
                tmp = Path(temporary)
                device = self.biscuit_device(tmp, **device_args)
                original = self.disk_gpt(device)
                result = self.run_kit(tmp, device, *flags)
                self.assertIn(message, result.stdout)
                self.assert_nothing_written(device, result)
                self.assertEqual(self.disk_gpt(device), original)
                self.assertFalse((tmp / "kit" / "backup" / "p3.img").exists())

    def test_biscuit_gpt_entry_mismatch_refuses_before_any_gpt_write(self) -> None:
        # /proc/partitions matches, but a GPT entry does not (gpt-fix.py --board=biscuit).
        for rows in (
            tuple(("recovery2" if n == "recovery" else n, s, c) for n, s, c in BISCUIT_X_LAYOUT),
            tuple((n, s - 2048 if n == "boot_b" else s, c) for n, s, c in BISCUIT_X_LAYOUT),  # overlap
        ):
            with self.subTest(rows=rows[11][0] + str(rows[17][1])), tempfile.TemporaryDirectory() as temporary:
                tmp = Path(temporary)
                device = self.biscuit_device(tmp, rows=rows)
                original = self.disk_gpt(device)
                misc_before = (device / "dev" / "mmcblk0p8").read_bytes()
                result = self.run_kit(tmp, device, "--gpt-fix", "--verify")
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("GPT-FIX REFUSED", result.stdout)
                self.assertIn("nothing was written", result.stdout)
                self.assertEqual(self.disk_gpt(device), original)
                self.assertEqual((device / "dev" / "mmcblk0p8").read_bytes(), misc_before)
                self.assertFalse((device / "events").exists())
                self.assertEqual([e for e in self.adb_log(device) if self.shell("of=/dev/mmcblk0")(e)], [])
                self.assert_no_forbidden_reboot(device)

    def test_biscuit_verify_is_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            tmp = Path(temporary)
            device = self.biscuit_device(tmp)
            on_adb = self.run_kit(tmp, device, "--verify")
            self.assertEqual(on_adb.returncode, 0, on_adb.stdout + on_adb.stderr)
            self.assertIn("--gpt-fix --dry-run", on_adb.stdout)
            self.assertEqual([e for e in self.adb_log(device) if self.is_write(e)], [])
            (device / "fastboot-mode").write_text("")
            self.assertIn("not RADAR", self.run_kit(tmp, device, "--verify").stdout)
            dot = self.run_kit(tmp, device, "--verify", "--target=biscuit")
            self.assertEqual(dot.returncode, 0, dot.stdout + dot.stderr)
            self.assertIn("VERIFY OK: product=BISCUIT", dot.stdout)
            self.assertIn("--target biscuit", dot.stdout)
            self.assertFalse((device / "events").exists())
            self.assert_no_forbidden_reboot(device)

    def test_gpt_fix_py_biscuit_table_gate(self) -> None:
        def run(rows, *flags, disk=RADAR_DISK_SECTORS):
            with tempfile.TemporaryDirectory() as temporary:
                tmp = Path(temporary)
                primary, backup = radar_gpt_images(rows, disk)
                (tmp / "p").write_bytes(primary); (tmp / "b").write_bytes(backup)
                done = subprocess.run([sys.executable, str(KAERU_KIT / "gpt-fix.py"), str(tmp / "p"), str(tmp / "b"),
                                       str(tmp / "op"), str(tmp / "ob"), *flags], capture_output=True, text=True, timeout=60)
                out = ((tmp / "op").read_bytes(), (tmp / "ob").read_bytes()) if (tmp / "op").exists() else None
                return done.returncode, done.stdout, out
        for rows in (BISCUIT_X_LAYOUT, BISCUIT_X_LAYOUT_UD2153472):
            rc, out, written = run(rows, "--board=biscuit")
            self.assertEqual(rc, 0, out)
            self.assertEqual(written, radar_gpt_images(plain_rows(rows)))
        refused = {
            "plain": plain_rows(BISCUIT_X_LAYOUT),
            "extra p19": BISCUIT_X_LAYOUT + (("extra", 7633920, 512),),
            "renamed": tuple(("vendor" if n == "cache" else n, s, c) for n, s, c in BISCUIT_X_LAYOUT),
            "wrapper size": tuple((n, s, 225279 if n == "boot_b" else c) for n, s, c in BISCUIT_X_LAYOUT),
            "outside disk": BISCUIT_X_LAYOUT[:16] + (("boot_a", 7183360, 225280), ("boot_b", 7420000, 225280)),
        }
        for name, rows in refused.items():
            with self.subTest(name):
                rc, out, written = run(rows, "--board=biscuit")
                self.assertEqual(rc, 2, out)
                self.assertIn("GPT-FIX REFUSED", out)
                self.assertIsNone(written)
        rc, out, _ = run(BISCUIT_X_LAYOUT, "--board=biscuit", disk=RADAR_DISK_SECTORS + 2048)
        self.assertEqual(rc, 2, out)
        self.assertIn("not the reviewed Echo Dot disk", out)
        self.assertEqual(run(BISCUIT_X_LAYOUT, "--board=other")[0], 2)
        # The radar gate itself is unchanged: an extra entry is not its concern.
        self.assertEqual(run(BISCUIT_X_LAYOUT + (("extra", 7633920, 512),))[0], 0)
        self.assertEqual(run(plain_rows(BISCUIT_X_LAYOUT))[0], 3)

    def test_kit_text_never_uses_adb_or_fastboot_reboot(self) -> None:
        script = (KAERU_KIT / "migrate.sh").read_text(encoding="utf-8")
        reboot_calls = []
        for number, line in enumerate(script.splitlines(), 1):
            code = line.strip()
            if not code or code.startswith("#") or re.match(r"(echo|die|printf) ", code):
                continue
            code = re.sub(r'(?:echo|die) "[^"]*"', "", code)  # user-facing text
            if re.search(r"(?<![\w./-])reboot(?![\w.])|reboot-bootloader", code):
                reboot_calls.append((number, code))
        self.assertEqual(len(reboot_calls), 1, reboot_calls)
        self.assertIn("adb -s \"$S\" shell 'sync; sync; reboot -f'", reboot_calls[0][1])
        readme = (KAERU_KIT / "README.md").read_text(encoding="utf-8")
        quickstart = readme.split("## Quickstart", 1)[1].split("\n## ", 1)[0]
        self.assertIn("./migrate.sh -s SERIAL --verify", quickstart)
        self.assertNotIn("adb reboot", quickstart)
        self.assertNotIn("same dd pattern in reverse", readme)
        for text in ("Failed to load LK", "bootrom-step.sh read expdb", "flash expdb bin/radar-kaeru.bin",
                     "Never run `bootrom-step.sh` with no arguments", "development"):
            self.assertIn(text, readme)
        pinned = (KAERU_KIT / "MANIFEST.sha256").read_text(encoding="ascii")
        for name in ("gpt-fix.py",):
            self.assertIn(hashlib.sha256((KAERU_KIT / name).read_bytes()).hexdigest() + f"  {name}", pinned)


class PublicMetadataTests(unittest.TestCase):
    def test_versioned_source_url_is_not_an_ipv4_false_positive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "source.md").write_text(
                "https://launchpad.net/source/2025.10.07-0ubuntu1~24.04.1/archive.tar.xz"
            )
            self.assertEqual(PUBLIC_METADATA.violations(root), [])

    def test_wildcard_serial_device_documentation_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "installer.py").write_text(
                "scan /dev/ttyACM* and /dev/ttyUSB*; do not use a concrete node\n",
                encoding="utf-8",
            )
            self.assertEqual(PUBLIC_METADATA.violations(root), [])

    def test_concrete_serial_device_path_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "metadata.txt").write_text(
                "captured from /dev/ttyACM0 and /dev/ttyUSB1\n",
                encoding="utf-8",
            )
            failures = PUBLIC_METADATA.violations(root)
            self.assertEqual(len(failures), 2)
            self.assertTrue(all("concrete serial device path" in item for item in failures))

    def test_private_identifiers_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "private.md").write_text(
                "/home/operator/build 192.168.10.42 AA:BB:CC:DD:EE:FF"
            )
            failures = PUBLIC_METADATA.violations(root)
            self.assertEqual(len(failures), 3)
            self.assertTrue(any("private marker" in item for item in failures))
            self.assertTrue(any("private IPv4" in item for item in failures))
            self.assertTrue(any("MAC address" in item for item in failures))

    def test_run_ids_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for run_id in (
                "20260811T214603Z-a6c4b01faae9-clean-ota",
                "20260811T214603Z_clean-ota",
                "20260811T214603Z-",
                "20260811T214603Z_",
                "20260811T214603Z",
            ):
                (root / f"{run_id}.json").write_text("sanitized")
            nested = root / "20260811T214603Z" / "metadata.json"
            nested.parent.mkdir()
            nested.write_text("sanitized")
            failures = PUBLIC_METADATA.violations(root)
            for run_id in (
                "20260811T214603Z-a6c4b01faae9-clean-ota",
                "20260811T214603Z_clean-ota",
                "20260811T214603Z-",
                "20260811T214603Z_",
                "20260811T214603Z",
            ):
                with self.subTest(run_id=run_id):
                    self.assertTrue(any(f"{run_id}.json" in item for item in failures))
            self.assertTrue(any("20260811T214603Z/metadata.json" in item for item in failures))

    def test_prepare_release_allows_wildcard_serial_documentation(self) -> None:
        data = json.loads((ROOT / "release/components.json").read_text())
        audio = dict(next(c for c in data["components"] if c["id"] == "mt8163-audio-fpga"))
        audio["download_location"] = "documented device class /dev/ttyACM*"
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary)
            (repository / "release").mkdir()
            (repository / "release/THIRD_PARTY_NOTICES.md").write_text("notices\n")
            (repository / "release/FPGA-PROVENANCE.md").write_text("documented\n")
            catalog = repository / "release/components.json"
            catalog.write_text(json.dumps({"schema_version": 2, "components": [audio]}))
            self.assertEqual(PREPARE_RELEASE.load_components(catalog), [audio])

    def test_prepare_release_rejects_concrete_serial_device_path(self) -> None:
        data = json.loads((ROOT / "release/components.json").read_text())
        audio = dict(next(c for c in data["components"] if c["id"] == "mt8163-audio-fpga"))
        audio["download_location"] = "captured from /dev/ttyACM0"
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary)
            (repository / "release").mkdir()
            (repository / "release/THIRD_PARTY_NOTICES.md").write_text("notices\n")
            (repository / "release/FPGA-PROVENANCE.md").write_text("documented\n")
            catalog = repository / "release/components.json"
            catalog.write_text(json.dumps({"schema_version": 2, "components": [audio]}))
            with self.assertRaises(SystemExit) as failure:
                PREPARE_RELEASE.load_components(catalog)
        self.assertIn("private value", str(failure.exception))


class ComponentGateTests(unittest.TestCase):
    def test_public_catalog_scopes_noncommercial_wakeword(self) -> None:
        unrestricted = PREPARE_RELEASE.load_components(
            ROOT / "release/components.json", "commercially-unrestricted"
        )
        community = PREPARE_RELEASE.load_components(
            ROOT / "release/components.json", "community-noncommercial"
        )
        data = json.loads((ROOT / "release/components.json").read_text())
        self.assertEqual(len(data["components"]), 22)
        self.assertNotIn("wakeword-payload", {c["id"] for c in unrestricted})
        self.assertIn("wakeword-payload", {c["id"] for c in community})
        for component_id in (
            "core-runtime-closure", "airplay-payload", "stt-payload",
            "tts-payload", "assistant-payload", "mbedtls", "libogg", "opus", "opusfile",
        ):
            component = next(c for c in data["components"] if c["id"] == component_id)
            self.assertEqual(component["release_status"], "cleared")
        wakeword = next(c for c in data["components"] if c["id"] == "wakeword-payload")
        self.assertEqual(wakeword["distribution_scope"], "separate-payload")
        self.assertEqual(wakeword["release_status"], "cleared")
        self.assertEqual(
            wakeword["allowed_release_scopes"], ["community-noncommercial"]
        )
        self.assertIn("Apache-2.0", wakeword["license"])
        self.assertNotIn("CC-BY-NC", wakeword["license"])
        audio = next(c for c in data["components"] if c["id"] == "mt8163-audio-fpga")
        self.assertEqual(audio["license"], "NOASSERTION")
        self.assertEqual(audio["release_status"], "documented-good-faith")
        self.assertTrue(audio["included_in_candidate"])
        self.assertEqual(audio["known_good_size"], 30964)
        self.assertEqual(audio["known_good_sha256"], "77a558bacdaaf9e343f02f2d74f27a5f2bb2dc8b6d66cc2499b60ed14ef62fe6")
        self.assertIn("audio-capable candidate", (ROOT / "release/THIRD_PARTY_NOTICES.md").read_text())
        self.assertNotIn("therefore excludes it from public artifacts", (ROOT / "release/THIRD_PARTY_NOTICES.md").read_text())

    def test_community_source_offer_hashes_match_catalog_and_closure(self) -> None:
        expected = {
            "core-runtime-closure": "3e4f611fa07044c1e8e0060b7a1d9cc356493dfb42b963a82eccb9e9ff125952",
            "airplay-payload": "f159ecdb4e0381433c78c4e80a360bc6c3eb45e4c0c7f4caadbbe355c37a6031",
            "stt-payload": "e5ccaaed9380493bde952f5435ef6612d60b116c6c6e18bb6f00110d95742d03",
            "tts-payload": "22be3e3cfc0446991a0a9c85c08c39d77212d44684322f6af1d9fa30761e9447",
            "wakeword-payload": "8be7517a3f2feff5effe36f259ec2c35e3ffeded779fbfc4386f0c5bcb9833ac",
            "assistant-payload": "85ee50f6befa873345b7444510c988e3625987fb4032170099d7c64f27541027",
        }
        data = json.loads((ROOT / "release/components.json").read_text())
        closure = (
            ROOT / "release/COMMUNITY-NONCOMMERCIAL-SOURCE-CLOSURE.md"
        ).read_text()
        by_id = {component["id"]: component for component in data["components"]}
        for component_id, digest in expected.items():
            with self.subTest(component=component_id):
                self.assertEqual(
                    by_id[component_id]["version"], f"source-offer-sha256:{digest}"
                )
                self.assertIn(digest, closure)
                self.assertIn(
                    "release/COMMUNITY-NONCOMMERCIAL-SOURCE-CLOSURE.md",
                    by_id[component_id]["evidence"],
                )

    def test_v010_release_notes_state_and_legal_boundary(self) -> None:
        notes = (ROOT / "release/radar-puffin-v0.1.0.md").read_text()
        for required in (
            "OTA:", "Initial install:", "Checksums:",
            "both downloaded archives", "available by request", "not part of the normal", "prerelease",
            "CC-BY-NC-SA-4.0", "noncommercial", "ShareAlike",
            "No device was flashed", "owner-device-local",
        ):
            self.assertIn(required, notes)
        normalized_notes = " ".join(notes.split())
        self.assertIn(
            "Final Product commit: see the sanitized release provenance asset",
            normalized_notes,
        )
        self.assertNotIn("PREPARED_NOT_FLASHED", notes)
        boundary = (ROOT / "release/README.md").read_text()
        self.assertIn("Normal public downloads", boundary)
        self.assertIn("Compliance materials", boundary)
        self.assertIn("furnished to recipients on", boundary)
        self.assertIn("signed development OTA", boundary)
        self.assertIn("dev` OTA channel", boundary)
        self.assertIn("never marked `latest`", boundary)
        self.assertNotIn("Hosted main-branch builds may also produce an **unsigned development", boundary)

    def test_documented_good_faith_fpga_record_is_accepted(self) -> None:
        data = json.loads((ROOT / "release/components.json").read_text())
        audio = next(c for c in data["components"] if c["id"] == "mt8163-audio-fpga")
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary)
            (repository / "release").mkdir()
            (repository / "release/THIRD_PARTY_NOTICES.md").write_text("notices\n")
            (repository / "release/FPGA-PROVENANCE.md").write_text("documented\n")
            catalog = repository / "release/components.json"
            catalog.write_text(json.dumps({"schema_version": 2, "components": [audio]}))
            self.assertEqual(PREPARE_RELEASE.load_components(catalog), [audio])

    def test_documented_good_faith_requires_explicit_hash_contract(self) -> None:
        data = json.loads((ROOT / "release/components.json").read_text())
        audio = next(c for c in data["components"] if c["id"] == "mt8163-audio-fpga")
        audio.pop("known_good_sha256")
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary)
            (repository / "release").mkdir()
            (repository / "release/THIRD_PARTY_NOTICES.md").write_text("notices\n")
            (repository / "release/FPGA-PROVENANCE.md").write_text("documented\n")
            catalog = repository / "release/components.json"
            catalog.write_text(json.dumps({"schema_version": 2, "components": [audio]}))
            with self.assertRaises(SystemExit) as failure:
                PREPARE_RELEASE.load_components(catalog)
        self.assertIn("documented-good-faith component lacks", str(failure.exception))

    def test_sbom_accepts_documented_good_faith_with_noassertion(self) -> None:
        data = json.loads((ROOT / "release/components.json").read_text())
        audio = next(c for c in data["components"] if c["id"] == "mt8163-audio-fpga")
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary)
            (repository / "release").mkdir()
            for name in ("THIRD_PARTY_NOTICES.md", "FPGA-PROVENANCE.md"):
                (repository / "release" / name).write_text("test\n")
            catalog = repository / "release/components.json"
            artifacts = repository / "artifacts.json"
            output = repository / "sbom.json"
            catalog.write_text(json.dumps({"schema_version": 2, "components": [audio]}))
            artifacts.write_text(json.dumps([{"name": "boot.img", "sha256": "1" * 64, "size": 4096}]))
            result = subprocess.run([
                sys.executable, str(ROOT / "tools/prepare-sbom.py"),
                "--release-id", "radar-puffin-v0.1.0",
                "--created", "2026-08-08T00:00:00Z",
                "--components", str(catalog),
                "--artifacts", str(artifacts),
                "--output", str(output),
            ], text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            package = json.loads(output.read_text())["packages"][0]
            self.assertEqual(package["licenseConcluded"], "NOASSERTION")

    def test_explicit_component_checker_accepts_cleared_catalog(self) -> None:
        result = subprocess.run([
            sys.executable, str(ROOT / "tools/check-release-components.py")
        ], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("component_gate=cleared", result.stdout)
        self.assertIn("release_scope=commercially-unrestricted", result.stdout)

        community = subprocess.run([
            sys.executable, str(ROOT / "tools/check-release-components.py"),
            "--release-scope", "community-noncommercial",
        ], text=True, capture_output=True)
        self.assertEqual(community.returncode, 0, community.stderr)
        self.assertIn("component_count=22", community.stdout)
        self.assertIn("release_scope=community-noncommercial", community.stdout)

    def test_restricted_component_requires_valid_release_scopes(self) -> None:
        def mutate(components):
            wakeword = next(c for c in components if c["id"] == "wakeword-payload")
            wakeword["distribution_scope"] = "separate-payload"
            wakeword["release_status"] = "cleared"
            wakeword["license"] = "CC-BY-NC-SA-4.0"
            wakeword["use_restriction"] = "noncommercial-model-asset"
            wakeword["allowed_release_scopes"] = ["commercially-unrestricted"]
        message = self._catalog_failure(mutate)
        self.assertIn("noncommercial component has unsafe release scopes", message)

    def _catalog_failure(self, mutate) -> str:
        data = json.loads((ROOT / "release/components.json").read_text())
        mutate(data["components"])
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary)
            (repository / "release").mkdir()
            # Evidence paths are checked only after classification; provide the
            # two public files so the expected policy error remains isolated.
            for name in ("README.md", "THIRD_PARTY_NOTICES.md"):
                (repository / "release" / name).write_text("test\n")
            catalog = repository / "release/components.json"
            catalog.write_text(json.dumps(data))
            with self.assertRaises(SystemExit) as failure:
                PREPARE_RELEASE.load_components(catalog)
        return str(failure.exception)

    def test_redistributed_component_cannot_be_blocked(self) -> None:
        message = self._catalog_failure(
            lambda components: components[0].update(release_status="blocked")
        )
        self.assertIn("redistributed component is not cleared", message)

    def test_nonredistributed_component_cannot_masquerade_as_cleared(self) -> None:
        def mutate(components):
            next(c for c in components if c["id"] == "mt8163-owner-firmware")[
                "release_status"
            ] = "cleared"
        message = self._catalog_failure(mutate)
        self.assertIn("local/external component has unsafe status", message)

    def test_redistributed_component_requires_spdx_conclusion(self) -> None:
        message = self._catalog_failure(
            lambda components: components[0].update(license="NOASSERTION")
        )
        self.assertIn("no SPDX conclusion", message)

    def test_sbom_omits_local_and_external_dependencies(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifacts = root / "artifacts.json"
            provenance = root / "provenance.json"
            output = root / "sbom.json"
            artifacts.write_text(json.dumps([
                {"name": "boot.img", "sha256": "1" * 64, "size": 4096}
            ]))
            write_test_provenance(provenance, "commercially-unrestricted")
            result = subprocess.run([
                sys.executable, str(ROOT / "tools/prepare-sbom.py"),
                "--release-id", "radar-puffin-v0.1.0",
                "--created", "2026-08-08T00:00:00Z",
                "--components", str(ROOT / "release/components.json"),
                "--provenance", str(provenance),
                "--artifacts", str(artifacts),
                "--output", str(output),
            ], check=True, text=True, capture_output=True)
            document = json.loads(output.read_text())
        self.assertIn("package_count=19", result.stdout)
        names = {package["name"] for package in document["packages"]}
        for name in ("libogg", "opus", "opusfile"):
            self.assertIn(name + " static ARM32 Opus decoder dependency", names)
        self.assertNotIn("MT8163 connectivity firmware extracted from the owner device", names)
        self.assertNotIn("Amonet/BROM installer integration", names)
        self.assertEqual(len(document["files"]), 1)

    def test_sbom_accepts_full_cleared_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifacts = root / "artifacts.json"
            provenance = root / "provenance.json"
            artifacts.write_text(json.dumps([
                {"name": "boot.img", "sha256": "1" * 64, "size": 4096}
            ]))
            write_test_provenance(provenance, "commercially-unrestricted")
            result = subprocess.run([
                sys.executable, str(ROOT / "tools/prepare-sbom.py"),
                "--release-id", "radar-puffin-v0.1.0",
                "--created", "2026-08-08T00:00:00Z",
                "--components", str(ROOT / "release/components.json"),
                "--provenance", str(provenance),
                "--artifacts", str(artifacts),
                "--output", str(root / "sbom.json"),
            ], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("package_count=19", result.stdout)

    def test_sbom_includes_wakeword_only_for_community_scope(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifacts = root / "artifacts.json"
            provenance = root / "provenance.json"
            output = root / "sbom.json"
            artifacts.write_text(json.dumps([
                {"name": "boot.img", "sha256": "1" * 64, "size": 4096}
            ]))
            write_test_provenance(provenance, "community-noncommercial")
            result = subprocess.run([
                sys.executable, str(ROOT / "tools/prepare-sbom.py"),
                "--release-id", "radar-puffin-v0.1.0",
                "--created", "2026-08-08T00:00:00Z",
                "--release-scope", "community-noncommercial",
                "--components", str(ROOT / "release/components.json"),
                "--provenance", str(provenance),
                "--artifacts", str(artifacts),
                "--output", str(output),
            ], text=True, capture_output=True)
            names = {
                package["name"] for package in json.loads(output.read_text())["packages"]
            } if output.exists() else set()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("package_count=20", result.stdout)
        self.assertIn(
            "microWakeWord runtime and pretrained wake-word models", names
        )

    def test_component_gate_rejects_unresolved_redistributed_source_offer(self) -> None:
        catalog = json.loads((ROOT / "release/components.json").read_text())
        component = next(
            item for item in catalog["components"] if item["id"] == "mt8163-audio-fpga"
        )
        component["release_status"] = "cleared"
        component["license"] = "MIT"
        component["download_location"] = "https://example.com/audio-fpga"
        component["source_offer"] = "NOASSERTION"
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", dir=ROOT / "release"
        ) as temporary:
            json.dump(catalog, temporary)
            temporary.flush()
            with self.assertRaisesRegex(SystemExit, "source offer is unresolved"):
                PREPARE_RELEASE.load_components(Path(temporary.name))

    def test_sbom_reuses_the_full_component_gate(self) -> None:
        catalog = json.loads((ROOT / "release/components.json").read_text())
        component = next(
            item for item in catalog["components"] if item["id"] == "mt8163-audio-fpga"
        )
        component["release_status"] = "cleared"
        component["license"] = "NOASSERTION"
        component["download_location"] = "NOASSERTION"
        component["source_offer"] = "NOASSERTION"
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", dir=ROOT / "release"
        ) as catalog_file, tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            catalog_file.write(json.dumps(catalog))
            catalog_file.flush()
            artifacts = root / "artifacts.json"
            artifacts.write_text(json.dumps([
                {"name": "boot.img", "sha256": "1" * 64, "size": 4096}
            ]))
            result = subprocess.run([
                sys.executable, str(ROOT / "tools/prepare-sbom.py"),
                "--release-id", "radar-puffin-v0.1.0",
                "--created", "2026-08-08T00:00:00Z",
                "--components", catalog_file.name,
                "--artifacts", str(artifacts),
                "--output", str(root / "sbom.json"),
            ], text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("public component gate failed", result.stderr)

    def test_sbom_resolves_source_versions_from_release_provenance(self) -> None:
        commits = {
            "product": "1" * 40,
            "kernel": "2" * 40,
            "tooling": "3" * 40,
            "ui": "4" * 40,
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifacts = root / "artifacts.json"
            provenance = root / "provenance.json"
            output = root / "sbom.json"
            artifacts.write_text(json.dumps([
                {"name": "boot.img", "sha256": "1" * 64, "size": 4096}
            ]))
            provenance.write_text(json.dumps({
                "release_id": "radar-puffin-v0.1.0",
                "release_scope": "community-noncommercial",
                "sources": {
                    name: {"repository": f"https://github.com/example/{name}", "commit": commit}
                    for name, commit in commits.items()
                },
            }))
            result = subprocess.run([
                sys.executable, str(ROOT / "tools/prepare-sbom.py"),
                "--release-id", "radar-puffin-v0.1.0",
                "--created", "2026-08-08T00:00:00Z",
                "--release-scope", "community-noncommercial",
                "--components", str(ROOT / "release/components.json"),
                "--provenance", str(provenance),
                "--artifacts", str(artifacts),
                "--output", str(output),
            ], text=True, capture_output=True)
            document = json.loads(output.read_text()) if output.exists() else {}
        self.assertEqual(result.returncode, 0, result.stderr)
        by_name = {item["name"]: item for item in document["packages"]}
        self.assertEqual(by_name["LibreEcho product source"]["versionInfo"], commits["product"])
        self.assertEqual(
            by_name["Linux 6.18 kernel, MT8163 product drivers, and embedded firmware lineage"]["versionInfo"],
            commits["kernel"],
        )
        self.assertEqual(
            by_name["LibreEcho Platform and initramfs tooling"]["versionInfo"],
            commits["tooling"],
        )
        self.assertEqual(by_name["LibreEcho UI and service daemons"]["versionInfo"], commits["ui"])



class FeatureStagingIntegrityTests(unittest.TestCase):
    """Exercise the shipped shell; only host paths, mounts and sync are shimmed."""

    def fixture(self, root: Path, *, wrong_size=False, omit_hash=False):
        payload = root / "input.squashfs"
        metadata = root / "input.json"
        payload.write_bytes(b"verified payload fixture")
        metadata.write_bytes(b'{"feature":"assistant","schema":1}\n')
        config = root / "stage.conf"
        config.write_text(
            f"FEATURE_ID=assistant\nPAYLOAD_FILE={payload}\nMANIFEST_FILE={metadata}\n"
            f"PAYLOAD_SHA256={hashlib.sha256(payload.read_bytes()).hexdigest()}\n"
            f"PAYLOAD_SIZE={payload.stat().st_size}\n"
            + ("" if omit_hash else f"MANIFEST_SHA256={hashlib.sha256(metadata.read_bytes()).hexdigest()}\n")
            + f"MANIFEST_SIZE={metadata.stat().st_size + int(wrong_size)}\n"
        )
        dest = root / "features/assistant"
        dest.mkdir(parents=True)
        (dest / "payload.squashfs").write_bytes(b"old payload")
        (dest / "manifest.json").write_bytes(b"old manifest")
        return payload, metadata, config, dest

    def run_stager(self, root: Path, *, corrupt_copy=False, fail_sync=False):
        shim = root / "busybox-test"
        # No command can mount or sync the host. File operations run unchanged
        # in temporary paths against the real BusyBox implementation.
        shim.write_text('''#!/bin/sh
set -eu
case "$1" in
  grep) if [ "${4:-}" = /proc/mounts ]; then exit 0; fi ;;
  mount) exit 0 ;;
  sync) [ "$FAIL_SYNC" = 0 ]; exit $? ;;
esac
if [ -n "$REAL_BUSYBOX" ]; then "$REAL_BUSYBOX" "$@"; else "$@"; fi
if [ "$1" = cp ] && [ "$CORRUPT_COPY" = 1 ]; then
  case "$3" in */manifest.json.new) printf corrupt >> "$3" ;; esac
fi
''')
        shim.chmod(0o755)
        script = INSTALLER.ROOT_FEATURE_STAGER.replace(
            "BB=/bin/busybox", f"BB={shim}"
        ).replace(
            "CONFIG=/tmp/libreecho-feature-stage.conf", f"CONFIG={root / 'stage.conf'}"
        ).replace(
            "DEST=/data/libreecho/features/$FEATURE_ID", f"DEST={root}/features/$FEATURE_ID"
        )
        busybox = shutil.which("busybox")
        interpreter = [busybox, "sh"] if busybox else ["/bin/sh"]
        return subprocess.run(
            [*interpreter, "-c", script], capture_output=True, text=True, timeout=15,
            env={**os.environ, "REAL_BUSYBOX": busybox or "",
                 "FAIL_SYNC": str(int(fail_sync)), "CORRUPT_COPY": str(int(corrupt_copy))},
        )

    def test_valid_pair_is_committed_before_staging_marker_disappears(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            payload, metadata, config, dest = self.fixture(root)
            expected_payload, expected_metadata = payload.read_bytes(), metadata.read_bytes()
            result = self.run_stager(root)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("FEATURE_STAGE_OK:assistant", result.stdout)
            self.assertEqual((dest / "payload.squashfs").read_bytes(), expected_payload)
            self.assertEqual((dest / "manifest.json").read_bytes(), expected_metadata)
            self.assertFalse((dest / "staging").exists())
            self.assertFalse(config.exists())

    def test_invalid_manifest_cannot_replace_existing_pair(self):
        for failure in ("hash", "size", "missing-hash", "symlink"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                _, metadata, _, dest = self.fixture(
                    root, wrong_size=failure == "size", omit_hash=failure == "missing-hash")
                if failure == "hash":
                    metadata.write_bytes(b"changed during transport")
                elif failure == "symlink":
                    original = root / "other.json"
                    metadata.rename(original)
                    metadata.symlink_to(original)
                result = self.run_stager(root)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("FEATURE_STAGE_MANIFEST_", result.stdout)
                self.assertEqual((dest / "payload.squashfs").read_bytes(), b"old payload")
                self.assertEqual((dest / "manifest.json").read_bytes(), b"old manifest")
                self.assertNotIn("FEATURE_STAGE_OK", result.stdout)

    def test_manifest_copy_corruption_preserves_old_pair_and_marker(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _, _, _, dest = self.fixture(root)
            result = self.run_stager(root, corrupt_copy=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FEATURE_STAGE_MANIFEST_COPY_HASH_MISMATCH", result.stdout)
            self.assertEqual((dest / "payload.squashfs").read_bytes(), b"old payload")
            self.assertEqual((dest / "manifest.json").read_bytes(), b"old manifest")
            self.assertTrue((dest / "staging").is_dir())

    def test_sync_failure_keeps_activation_blocked(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _, _, _, dest = self.fixture(root)
            result = self.run_stager(root, fail_sync=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FEATURE_STAGE_COMMIT_SYNC_FAILED", result.stdout)
            self.assertTrue((dest / "staging").is_dir())
            self.assertNotIn("FEATURE_STAGE_OK", result.stdout)

    def test_host_reads_back_both_files_and_rejects_manifest_mismatch(self):
        for tampered in (False, True):
            with self.subTest(tampered=tampered), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                tag = "radar-puffin-v0.14.0"
                bundle = root / tag / "bundle"
                bundle.mkdir(parents=True)
                payload = bundle / "assistant.squashfs"
                metadata = bundle / "assistant.json"
                payload.write_bytes(b"fixture payload")
                metadata.write_bytes(b'{"fixture":true}')
                feature = {"name": "assistant"}
                for kind, path in (("payload", payload), ("manifest", metadata)):
                    feature[kind] = {"name": path.name, "size": path.stat().st_size,
                                     "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                calls = []
                configs = []
                def command(argv, timeout, *, check=True):
                    calls.append(argv)
                    out = ""
                    if argv[3] == "push" and argv[-1].endswith("stage.conf"):
                        configs.append(Path(argv[-2]).read_text())
                    elif argv[3:5] == ["shell", "sh"]:
                        out = "FEATURE_STAGE_OK:assistant\n"
                    elif argv[3:5] == ["shell", "sha256sum"]:
                        kind = "manifest" if argv[-1].endswith("manifest.json") else "payload"
                        digest = "0" * 64 if tampered and kind == "manifest" else feature[kind]["sha256"]
                        out = f"{digest}  {argv[-1]}\r\n"
                    return subprocess.CompletedProcess(argv, 0, out, "")
                with mock.patch.object(INSTALLER, "_run_command", side_effect=command):
                    if tampered:
                        with self.assertRaisesRegex(INSTALLER.InstallerError, "installed manifest hash mismatch"):
                            INSTALLER.stage_device_features("adb", "SERIAL", root, {"release": tag, "features": [feature]})
                    else:
                        INSTALLER.stage_device_features("adb", "SERIAL", root, {"release": tag, "features": [feature]})
                self.assertIn(f"MANIFEST_SHA256={feature['manifest']['sha256']}\n", configs[0])
                self.assertIn(f"MANIFEST_SIZE={feature['manifest']['size']}\n", configs[0])
                readbacks = [c[-1] for c in calls if c[3:5] == ["shell", "sha256sum"]]
                self.assertEqual(readbacks, ["/data/libreecho/features/assistant/payload.squashfs",
                                            "/data/libreecho/features/assistant/manifest.json"])

    def test_readback_rejects_unrelated_hash_or_extra_output(self):
        feature = {"name": "assistant", "payload": {"sha256": "a" * 64},
                   "manifest": {"sha256": "b" * 64}}
        for output in ("a" * 64 + "  /tmp/other", "noise\n" + "a" * 64 +
                       "  /data/libreecho/features/assistant/payload.squashfs"):
            with self.subTest(output=output), mock.patch.object(
                INSTALLER, "_run_command", return_value=subprocess.CompletedProcess([], 0, output, "")
            ):
                with self.assertRaises(INSTALLER.InstallerError):
                    INSTALLER.verify_device_features("adb", "SERIAL", {"features": [feature]})



class OneShotContinuationTests(unittest.TestCase):
    """Real bundle/state/installer orchestration, with USB command boundaries simulated."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cache, self.state_root = self.root / "cache", self.root / "state"
        self.release = self.root / "release"
        self.release.mkdir()
        self.tag = "radar-puffin-v0.14.0"
        prefix = "libreecho-" + self.tag
        boot = bytearray(INSTALLER.BOOT_BYTES)
        boot[:8] = b"ANDROID!"
        struct.pack_into("<I", boot, 8, 1)
        boot[64:64 + len(INSTALLER.BOOTOPT)] = INSTALLER.BOOTOPT
        files = {prefix + "-boot.img": bytes(boot), prefix + "-ota-public-key.hex": b"a" * 64 + b"\n",
                 prefix + "-installer.py": b"# verified fixture installer\n", prefix + "-release-notes.md": b"# fixture\n",
                 prefix + "-build.json": b'{"fixture":true}'}
        def asset(name):
            return {"name": name, "size": len(files[name]), "sha256": hashlib.sha256(files[name]).hexdigest()}
        features = []
        for name in ("airplay2", "tts", "wakeword", "stt", "assistant"):
            payload, metadata = f"{prefix}-{name}.squashfs", f"{prefix}-{name}.manifest.json"
            files[payload] = (name + " payload").encode()
            files[metadata] = json.dumps({"feature": name, "fixture": True}).encode()
            features.append({"name": name, "payload": asset(payload), "manifest": asset(metadata)})
        self.manifest = {"schema": INSTALLER.SCHEMA, "release": self.tag,
                         "board": "radar_puffin", "soc": "mt8163", "image_profile": "ota", "service_profile": "production",
                         "boot": asset(prefix + "-boot.img"), "ota_public_key": asset(prefix + "-ota-public-key.hex"),
                         "features": features, "amonet": AMONET_RECORD}
        for name, data in files.items():
            (self.release / name).write_bytes(data)
        self.bundle = self.release / (prefix + "-initial-install.tar")
        with tarfile.open(self.bundle, "w") as archive:
            data = json.dumps(self.manifest).encode()
            item = tarfile.TarInfo("manifest.json"); item.size = len(data)
            archive.addfile(item, io.BytesIO(data))
            for name in files:
                if not name.endswith(("-installer.py", "-release-notes.md", "-build.json")):
                    archive.add(self.release / name, arcname=name)
        (self.release / (prefix + "-SHA256SUMS")).write_text(
            "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
                    for p in sorted(self.release.iterdir()) if p.is_file()))
        INSTALLER._prepare(self.release, self.cache, self.tag)
        self.state_path = INSTALLER._state_path(self.state_root, "test")
        self.base_state = {"phase": "FEATURES_STAGED", "release": self.tag,
                           "bundle_sha256": INSTALLER._sha256(self.bundle), "userdata_formatted": True,
                           "device_serial": "SERIAL", "slots": "both"}
        self.save_state()
        self.calls = []
        self.forward_fails = False
        self.unlocked = False  # locked fixture: the brick step runs (mocked below)
        self.bad_boot = False
        self.bad_manifest = False
        self.device = "SERIAL"
        self.product = "RADAR"
        self.kaeru = False  # True: `oem kaeru-version` answers like a Kaeru LK
        self.staging_present = False
        self.current_feature = ""
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.host = self.stack.enter_context(mock.patch.object(INSTALLER, "require_host_commands"))
        self.tools = self.stack.enter_context(mock.patch.object(INSTALLER, "prepare_fastboot_tools", return_value="fake-fastboot"))
        self.format = self.stack.enter_context(mock.patch.object(INSTALLER, "format_userdata_in_fastboot"))
        # Locked-device brick step is mocked so no payload is written; the write sequence
        # under test (flash boot_a/boot_b, forward) is unchanged.
        self.amonet = self.stack.enter_context(mock.patch.object(INSTALLER, "brick_fastboot_payload"))
        # A successful brick leaves the device enumerating unlocked for the bounded handoff.
        self.amonet.side_effect = lambda *a, **k: (setattr(self, "unlocked", True), "accepted")[1]
        self.stack.enter_context(mock.patch.object(INSTALLER, "select_amonet_payload", return_value={"payload": "fastbrick.img", "size": 1, "sha256": "0" * 64}))
        self.staged_payload = self.root / "fastbrick.img"
        self.staged_payload.write_bytes(b"x")
        self.stack.enter_context(mock.patch.object(INSTALLER, "extract_amonet_payload", return_value=self.staged_payload))
        self.stack.enter_context(mock.patch.object(INSTALLER, "stage_amonet_host_fastboot", return_value=self.root / "packaged-fastboot"))
        self.wait = self.stack.enter_context(mock.patch.object(INSTALLER, "wait_for_post_brick_fastboot", side_effect=self.handoff))
        self.stack.enter_context(mock.patch.object(INSTALLER, "wait_for_transport"))
        self.stack.enter_context(mock.patch.object(INSTALLER, "collect_adb_diagnostics"))
        self.raw_run = self.stack.enter_context(mock.patch.object(INSTALLER.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")))
        self.stack.enter_context(mock.patch.object(INSTALLER, "_run_command", side_effect=self.command))

    def handoff(self, fastboot_bin, adb_bin, serial, target, timeout, override=None):
        # Models the real bounded handoff: refuse unless the device reports unlocked.
        if not self.unlocked:
            raise INSTALLER.InstallerError("timed out waiting for a responsive unlocked fastboot device after the brick")
        return "SERIAL"

    def save_state(self, **changes):
        # Direct fixture write deliberately avoids carrying fields across cases.
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps({**self.base_state, **changes}))

    def command(self, argv, timeout, *, check=True):
        self.calls.append(argv)
        output = ""
        if argv == ["fake-fastboot", "devices"]:
            output = f"{self.device}\tfastboot\n"
        elif argv == ["fake-adb", "devices"]:
            output = f"List of devices attached\n{self.device}\tdevice\n"
        elif argv[-2:] == ["oem", "kaeru-version"]:
            if self.kaeru:
                return subprocess.CompletedProcess(argv, 0, "", "(bootloader) kaeru-v2\nOKAY\n")
            # Stock bootloader rejects the Kaeru probe; this is the expected unconverted state.
            return subprocess.CompletedProcess(argv, 1, "", "FAILunknown command\n")
        elif "getvar" in argv:
            if argv[-1] == "product":
                output = f"product: {self.product}\n"
            elif argv[-1] == "unlock_status":
                output = f"unlock_status: {'true' if self.unlocked else 'false'}\n"
            elif argv[-1] in {"partition-size:boot_a", "partition-size:boot_b"}:
                # Legacy Amonet: boot_a/boot_b hold the 225280-sector wrapper.
                output = f"{argv[-1]}: 0x6e00000\n"
            else:
                output = f"{argv[-1]}: 0x1000000\n"
        elif argv[3:5] == ["shell", "cat"] and argv[-1].endswith("/uevent"):
            part = "10" if "mmcblk0p10" in argv[-1] else "11"
            slot = "a" if part == "10" else "b"
            output = f"PARTNAME=boot_{slot}_x\nPARTN={part}\n"
        elif argv[3:5] == ["shell", "sha256sum"]:
            if argv[-1].startswith("/dev/"):
                digest = "0" * 64 if self.bad_boot else self.manifest["boot"]["sha256"]
            else:
                feature = next(f for f in self.manifest["features"] if f"/{f['name']}/" in argv[-1])
                kind = "manifest" if argv[-1].endswith("manifest.json") else "payload"
                digest = "0" * 64 if self.bad_manifest and kind == "manifest" else feature[kind]["sha256"]
            output = f"{digest}  {argv[-1]}\n"
        elif argv[3:5] == ["shell", "test"] and self.staging_present:
            raise INSTALLER.InstallerError("staging marker still present")
        elif argv[3] == "push" and argv[-1].endswith("stage.conf"):
            self.current_feature = Path(argv[-2]).read_text().splitlines()[0].split("=", 1)[1]
        elif argv[3:5] == ["shell", "sh"]:
            output = f"FEATURE_STAGE_OK:{self.current_feature}\n"
        elif argv[3] == "forward" and self.forward_fails:
            raise INSTALLER.InstallerError("forward port is occupied")
        return subprocess.CompletedProcess(argv, 0, output, "")

    def continuation(self, **kwargs):
        arguments = dict(cache_root=self.cache, state_root=self.state_root, install_id="test",
                         release_tag=self.tag, fastboot_bin="fake-fastboot", adb_bin="fake-adb",
                         fastboot_serial="auto", slots="both", fastboot_timeout=2, adb_timeout=2,
                         local_port=18080, open_browser=False, execute_hardware=True)
        arguments.update(kwargs)
        return INSTALLER.continue_one_shot(**arguments)

    def assert_readonly_recovery(self):
        self.assertFalse(any(set(c) & {"push", "flash", "erase", "reboot"} for c in self.calls), self.calls)
        self.format.assert_not_called()
        self.tools.assert_not_called()
        self.amonet.assert_not_called()
        self.raw_run.assert_not_called()

    def test_kaeru_on_legacy_x_layout_refuses_before_format_or_flash(self):
        # Issue #378: an unlocked unit whose `_x` stores sit behind a Kaeru LK.
        self.unlocked = True
        self.kaeru = True
        self.state_path.unlink(missing_ok=True)
        with self.assertRaises(INSTALLER.InstallerError) as raised:
            INSTALLER.one_shot(self.release, None, cache_root=self.cache, state_root=self.state_root,
                               install_id="test", release_tag=self.tag, fastboot_bin="fake-fastboot",
                               adb_bin="fake-adb", fastboot_serial="auto", execute_hardware=True,
                               open_browser=False, target="radar_puffin")
        message = str(raised.exception)
        self.assertIn("Echo 2nd Gen (radar_puffin) runs the Kaeru chain", message)
        self.assertIn("migrate.sh -s SERIAL --gpt-fix --dry-run", message)
        self.assertFalse(any("flash" in c or "erase" in c or "reboot" in c for c in self.calls), self.calls)
        self.format.assert_not_called()
        self.amonet.assert_not_called()
        # The same unit through continue-one-shot: the saved board reaches the gate (the
        # biscuit wording itself is covered by the geometry test; this fixture bundle is radar).
        self.save_state(phase="AMONET_HANDOFF", board="radar_puffin", userdata_formatted=False)
        self.calls.clear()
        with mock.patch.object(INSTALLER, "_verify_fastboot_payload_geometry",
                               wraps=INSTALLER._verify_fastboot_payload_geometry) as gate:
            with self.assertRaises(INSTALLER.InstallerError) as raised:
                self.continuation()
        gate.assert_called_once_with("fake-fastboot", "SERIAL", "radar_puffin")
        message = str(raised.exception)
        self.assertIn("Echo 2nd Gen (radar_puffin) runs the Kaeru chain", message)
        self.assertIn("migrate.sh -s SERIAL --gpt-fix --dry-run", message)
        self.assertFalse(any("flash" in c or "erase" in c for c in self.calls), self.calls)
        self.format.assert_not_called()
        self.assertEqual(INSTALLER._read_state(self.state_path)["phase"], "AMONET_HANDOFF")

    def test_legacy_x_layout_on_stock_lk_still_formats_and_flashes(self):
        # The legacy redirect path is unchanged: the probe is refused, so boot_a/boot_b are flashed.
        self.unlocked = True
        self.state_path.unlink(missing_ok=True)
        with self.assertRaisesRegex(INSTALLER.InstallerError, "port is occupied"):
            self.forward_fails = True
            INSTALLER.one_shot(self.release, None, cache_root=self.cache, state_root=self.state_root,
                               install_id="test", release_tag=self.tag, fastboot_bin="fake-fastboot",
                               adb_bin="fake-adb", fastboot_serial="auto", execute_hardware=True,
                               open_browser=False, target="radar_puffin")
        self.format.assert_called_once()
        self.assertEqual([c[c.index("flash") + 1] for c in self.calls if "flash" in c], ["boot_a", "boot_b"])
        probe = next(i for i, c in enumerate(self.calls) if c[-2:] == ["oem", "kaeru-version"])
        self.assertLess(probe, next(i for i, c in enumerate(self.calls) if "flash" in c))

    def test_completed_staging_and_completed_forward_are_readonly_resumable(self):
        shutil.rmtree(self.release)
        for phase in ("FEATURES_STAGED", "WEBUI_FORWARDED"):
            with self.subTest(phase=phase):
                self.save_state(phase=phase)
                self.calls.clear()
                self.assertEqual(self.continuation()["phase"], "WEBUI_FORWARDED")
                self.assertEqual(self.calls[-1], ["fake-adb", "-s", "SERIAL", "forward", "tcp:18080", "tcp:8080"])
                reads = [c for c in self.calls if c[3:5] == ["shell", "sha256sum"]]
                self.assertEqual(len(reads), 12)  # Both boot slots plus all five payload/manifest pairs.
                self.assert_readonly_recovery()
                self.assertEqual(INSTALLER._read_state(self.state_path)["device_serial"], "SERIAL")

    def test_fresh_one_shot_forward_failure_resumes_without_repeating_installation(self):
        self.state_path.unlink(missing_ok=True)  # a genuine fresh install, not a re-run over FEATURES_STAGED
        self.forward_fails = True
        with self.assertRaisesRegex(INSTALLER.InstallerError, "port is occupied"):
            INSTALLER.one_shot(self.release, self.root / "amonet-radar-v1.0.0.zip", cache_root=self.cache, state_root=self.state_root,
                               install_id="test", release_tag=self.tag, fastboot_bin="fake-fastboot",
                               adb_bin="fake-adb", fastboot_serial="auto", execute_hardware=True, open_browser=False, target="radar_puffin")
        self.format.assert_called_once()
        self.amonet.assert_called_once()  # locked fixture: brick step runs once (mocked)
        self.assertEqual([c[c.index("flash") + 1] for c in self.calls if "flash" in c], ["boot_a", "boot_b"])
        saved = INSTALLER._read_state(self.state_path)
        self.assertEqual(saved["phase"], "FEATURES_STAGED")
        self.assertEqual((saved["device_serial"], saved["slots"], saved["userdata_formatted"]), ("SERIAL", "both", True))
        self.forward_fails = False
        shutil.rmtree(self.release)
        self.calls.clear()
        for mocked in (self.tools, self.format, self.amonet, self.raw_run):
            mocked.reset_mock()
        self.assertEqual(self.continuation(local_port=18081)["url"], "http://127.0.0.1:18081/setup.html")
        self.assert_readonly_recovery()

    def test_mismatched_device_release_slots_or_bundle_never_reaches_device(self):
        for kwargs in ({"fastboot_serial": "OTHER"}, {"release_tag": "radar-puffin-v0.13.15"}, {"slots": "a"}, {"local_port": 1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(INSTALLER.InstallerError):
                self.continuation(**kwargs)
        self.save_state(bundle_sha256="f" * 64)
        with self.assertRaisesRegex(INSTALLER.InstallerError, "bundle hash changed"):
            self.continuation()
        self.assertEqual(self.calls, [])
        self.assert_readonly_recovery()

    def test_device_disappearance_boot_change_or_incomplete_features_stop_before_forward(self):
        for attribute, value in (("device", "OTHER"), ("bad_boot", True), ("bad_manifest", True), ("staging_present", True)):
            with self.subTest(attribute=attribute):
                self.save_state()
                self.calls.clear()
                old = getattr(self, attribute)
                setattr(self, attribute, value)
                with self.assertRaises(INSTALLER.InstallerError):
                    self.continuation()
                setattr(self, attribute, old)
                self.assertFalse(any("forward" in c for c in self.calls))
                self.assert_readonly_recovery()

    def test_boot_written_can_resume_at_adb_without_another_flash(self):
        self.save_state(phase="BOOT_WRITTEN")
        self.assertEqual(self.continuation()["phase"], "WEBUI_FORWARDED")
        self.assertTrue(any("push" in c for c in self.calls))
        self.assertFalse(any(set(c) & {"flash", "erase", "reboot"} for c in self.calls))
        self.format.assert_not_called()
        self.tools.assert_not_called()

    def test_first_boot_adb_timeout_leaves_boot_written_for_continuation(self):
        # Platform#232: the timeout must not advance or discard state, so --continue can finish.
        self.state_path.unlink(missing_ok=True)
        with mock.patch.object(INSTALLER, "wait_for_transport",
                               side_effect=INSTALLER.InstallerError("timed out waiting for ADB")), \
                self.assertRaisesRegex(INSTALLER.InstallerError, "--continue --fastboot-serial SERIAL"):
            INSTALLER.one_shot(self.release, self.root / "amonet-radar-v1.0.0.zip", cache_root=self.cache,
                               state_root=self.state_root, install_id="test", release_tag=self.tag,
                               fastboot_bin="fake-fastboot", adb_bin="fake-adb", fastboot_serial="auto",
                               execute_hardware=True, open_browser=False, target="radar_puffin")
        self.assertEqual(INSTALLER._read_state(self.state_path)["phase"], "BOOT_WRITTEN")

    def test_fastboot_ready_reuses_the_recorded_userdata_format(self):
        self.save_state(phase="FASTBOOT_READY")
        self.assertEqual(self.continuation()["phase"], "WEBUI_FORWARDED")
        self.format.assert_not_called()
        self.assertEqual([c[4] for c in self.calls if len(c) > 4 and c[3] == "flash"], ["boot_a", "boot_b"])

    def test_legacy_state_requires_explicit_device_and_completed_staging_cannot_format(self):
        legacy = {k: v for k, v in self.base_state.items() if k not in {"device_serial", "slots"}}
        self.state_path.write_text(json.dumps(legacy))
        with self.assertRaisesRegex(INSTALLER.InstallerError, "legacy state has no device binding"):
            self.continuation()
        self.assertEqual(self.continuation(fastboot_serial="SERIAL")["phase"], "WEBUI_FORWARDED")
        self.assert_readonly_recovery()
        self.save_state(userdata_formatted=False)
        with self.assertRaisesRegex(INSTALLER.InstallerError, "refusing destructive repair"):
            self.continuation(repair_userdata=True)
        self.format.assert_not_called()

    def test_concurrent_installer_is_rejected_before_commands(self):
        with (self.cache / ".lock").open("w") as lock:
            INSTALLER.fcntl.flock(lock.fileno(), INSTALLER.fcntl.LOCK_EX | INSTALLER.fcntl.LOCK_NB)
            with self.assertRaisesRegex(INSTALLER.InstallerError, "already running"):
                self.continuation()
        self.assertEqual(self.calls, [])

    def test_state_binding_is_not_inherited_by_a_different_bundle_or_new_install(self):
        for changes in ({"bundle_sha256": "f" * 64}, {"phase": "RELEASE_READY"}):
            self.save_state()
            update = {k: self.base_state[k] for k in ("phase", "release", "bundle_sha256")}
            INSTALLER._write_state(self.state_path, {**update, **changes})
            state = INSTALLER._read_state(self.state_path)
            self.assertNotIn("device_serial", state)
            self.assertNotIn("userdata_formatted", state)

    def test_missing_hardware_consent_does_not_touch_device(self):
        with self.assertRaisesRegex(INSTALLER.InstallerError, "execute-hardware"):
            self.continuation(execute_hardware=False)
        self.assertEqual(self.calls, [])




class BrickLatchTests(OneShotContinuationTests):
    """Durable pre-submission latch: a brick is sent at most once and never repeated on resume."""

    def setUp(self):
        super().setUp()
        self.state_path.unlink()  # fresh device: the base FEATURES_STAGED fixture is for continuation only

    def one_shot_fresh(self, **kwargs):
        arguments = dict(cache_root=self.cache, state_root=self.state_root, install_id="test",
                         release_tag=self.tag, fastboot_bin="fake-fastboot", adb_bin="fake-adb",
                         fastboot_serial="auto", execute_hardware=True, open_browser=False,
                         target="radar_puffin", fastboot_timeout=0.2, brick_timeout=0.2)
        arguments.update(kwargs)
        return INSTALLER.one_shot(self.release, self.root / "amonet-radar-v1.0.0.zip", **arguments)

    def test_latch_is_durably_persisted_before_the_brick_is_submitted(self):
        observed = {}

        def brick(*args, **kwargs):
            observed["raw"] = json.loads(self.state_path.read_text())
            self.unlocked = True  # device enumerates unlocked after the brick
            return "accepted"

        self.amonet.side_effect = brick
        self.one_shot_fresh()
        latch = observed["raw"]
        self.assertEqual(latch["phase"], "BRICK_SUBMITTED")
        self.assertEqual(latch["device_serial"], "SERIAL")
        self.assertEqual(latch["board"], "radar_puffin")
        self.assertEqual(latch["release"], self.tag)
        self.assertEqual(latch["bundle_sha256"], self.base_state["bundle_sha256"])
        self.assertRegex(latch["payload_sha256"], r"^[0-9a-f]{64}$")

    def test_unknown_brick_outcome_that_never_unlocks_keeps_latch_and_never_resends(self):
        self.amonet.side_effect = lambda *a, **k: "unknown"
        self.unlocked = False
        with self.assertRaisesRegex(INSTALLER.InstallerError, "not re-sending|continue-one-shot"):
            self.one_shot_fresh(fastboot_timeout=0.05)
        self.assertEqual(INSTALLER._read_state(self.state_path)["phase"], "BRICK_SUBMITTED")
        self.format.assert_not_called()
        self.assertEqual(self.amonet.call_count, 1)
        self.assertEqual(self.wait.call_count, 1)  # reconciliation was attempted from device facts

    def test_unknown_brick_outcome_is_reconciled_automatically_when_device_unlocks(self):
        def brick(*args, **kwargs):
            self.unlocked = True  # the timeout hid a success: the device enumerates unlocked
            return "unknown"

        self.amonet.side_effect = brick
        self.assertEqual(self.one_shot_fresh()["phase"], "WEBUI_FORWARDED")
        self.assertEqual(self.amonet.call_count, 1)  # reconciled, never re-sent
        self.format.assert_called_once()

    def test_fresh_one_shot_refuses_unresolved_marker_from_another_release_without_discarding_it(self):
        other = "radar-puffin-v0.13.15"
        self.save_state(phase="BRICK_SUBMITTED", release=other, bundle_sha256="f" * 64,
                        board="radar_puffin", device_serial="SERIAL", payload_sha256="a" * 64)
        before = self.state_path.read_text()
        with self.assertRaisesRegex(INSTALLER.InstallerError, "continue-one-shot"):
            self.one_shot_fresh()
        self.amonet.assert_not_called()
        self.format.assert_not_called()
        self.assertEqual(self.state_path.read_text(), before)

    def test_fresh_one_shot_refuses_completed_installation_without_repeating_format(self):
        for phase in ("AMONET_HANDOFF", "FASTBOOT_READY", "BOOT_WRITTEN", "READBACK_VERIFIED", "FEATURES_STAGED", "WEBUI_FORWARDED"):
            with self.subTest(phase=phase):
                self.save_state(phase=phase, userdata_formatted=True)
                self.calls.clear()
                with self.assertRaisesRegex(INSTALLER.InstallerError, "continue-one-shot"):
                    self.one_shot_fresh()
                self.format.assert_not_called()
                self.amonet.assert_not_called()
                self.assertFalse(any(set(c) & {"flash", "reboot"} for c in self.calls), self.calls)
                self.assertEqual(INSTALLER._read_state(self.state_path)["phase"], phase)

    def test_new_install_id_is_the_explicit_intent_for_a_separate_installation(self):
        self.save_state(phase="WEBUI_FORWARDED", userdata_formatted=True)
        self.assertEqual(self.one_shot_fresh(install_id="second")["phase"], "WEBUI_FORWARDED")
        self.format.assert_called_once()
        self.assertEqual(INSTALLER._read_state(INSTALLER._state_path(self.state_root, "test"))["phase"], "WEBUI_FORWARDED")

    def test_post_brick_handoff_threads_the_explicit_target_override(self):
        self.one_shot_fresh(target="radar_puffin")
        self.assertEqual(self.wait.call_args.kwargs.get("override"), "radar_puffin")

    def test_post_brick_handoff_keeps_bound_serial_and_board_in_later_states(self):
        observed = {}

        def capture(*args, **kwargs):
            observed["state"] = INSTALLER._read_state(self.state_path)

        self.format.side_effect = capture
        self.one_shot_fresh()
        self.assertEqual((observed["state"]["phase"], observed["state"]["board"], observed["state"]["device_serial"]),
                         ("AMONET_HANDOFF", "radar_puffin", "SERIAL"))

    def test_continuation_threads_explicit_target_into_unreconciled_handoff(self):
        self.save_state(phase="BRICK_SUBMITTED", board="radar_puffin", payload_sha256="a" * 64,
                        userdata_formatted=False)
        self.unlocked = True
        self.continuation(fastboot_timeout=0.2, target="radar_puffin")
        self.assertEqual(self.wait.call_args.kwargs.get("override"), "radar_puffin")

    def test_restarting_one_shot_over_an_interrupted_brick_never_rebricks_or_formats(self):
        self.save_state(phase="BRICK_SUBMITTED", board="radar_puffin", payload_sha256="a" * 64,
                        userdata_formatted=False)
        with self.assertRaisesRegex(INSTALLER.InstallerError, "continue-one-shot"):
            self.one_shot_fresh()
        self.amonet.assert_not_called()
        self.format.assert_not_called()
        self.assertEqual(INSTALLER._read_state(self.state_path)["phase"], "BRICK_SUBMITTED")

    def test_legacy_amonet_verified_state_is_reconcile_only_and_never_bricks(self):
        self.save_state(phase="AMONET_VERIFIED")
        self.unlocked = False
        with self.assertRaises(INSTALLER.InstallerError):
            self.one_shot_fresh()
        self.amonet.assert_not_called()
        self.assertEqual(INSTALLER._read_state(self.state_path)["phase"], "AMONET_VERIFIED")

    def test_continuation_reconciles_submitted_brick_from_unlocked_device_without_rebrick(self):
        self.save_state(phase="BRICK_SUBMITTED", board="radar_puffin", payload_sha256="a" * 64,
                        userdata_formatted=False)
        self.unlocked = True
        self.assertEqual(self.continuation(fastboot_timeout=0.2)["phase"], "WEBUI_FORWARDED")
        self.amonet.assert_not_called()
        self.format.assert_called_once()

    def test_continuation_refuses_still_locked_submitted_brick_without_rebrick(self):
        self.save_state(phase="BRICK_SUBMITTED", board="radar_puffin", payload_sha256="a" * 64)
        self.unlocked = False
        with self.assertRaisesRegex(INSTALLER.InstallerError, "not re-sending the brick"):
            self.continuation(fastboot_timeout=0.2)
        self.amonet.assert_not_called()
        self.format.assert_not_called()
        self.assertEqual(INSTALLER._read_state(self.state_path)["phase"], "BRICK_SUBMITTED")

    def test_legacy_amonet_verified_continuation_resumes_only_after_device_proves_unlock(self):
        self.save_state(phase="AMONET_VERIFIED")
        self.unlocked = False
        with self.assertRaises(INSTALLER.InstallerError):
            self.continuation(fastboot_timeout=0.2)
        self.amonet.assert_not_called()
        self.unlocked = True
        self.assertEqual(self.continuation(fastboot_timeout=0.2)["phase"], "WEBUI_FORWARDED")
        self.amonet.assert_not_called()

    def test_stale_empty_download_directory_does_not_shadow_verified_cache(self):
        shutil.rmtree(self.release)
        (self.cache / "downloads" / self.tag).mkdir(parents=True)
        self.save_state(phase="FEATURES_STAGED")
        self.assertEqual(self.continuation()["phase"], "WEBUI_FORWARDED")


class UserdataRegressionIntegrationTests(unittest.TestCase):
    def test_userdata_regression_suite(self):
        import subprocess
        import sys
        from pathlib import Path
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent / 'test_userdata_sparse.py'),
             '--require-filesystem-tools', "-v"],
            text=True, capture_output=True, timeout=900,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class DonorDerivedArtifactGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def artifact(self, name: str, data: bytes = b"clean release payload") -> Path:
        path = self.root / name
        path.write_bytes(data)
        return path

    def test_accepts_a_clean_artifact(self) -> None:
        PREPARE_RELEASE.reject_donor_derived_artifacts(
            [self.artifact("ota.tar")])

    def test_refuses_a_signature_declared_by_the_target_rules(self) -> None:
        path = self.artifact("boot.img", b"\x88\x16\x88\x58" + b"\0" * 60)
        rules = SimpleNamespace(
            BOOT_CHAIN_SIGNATURES=(("test boot header", b"\x88\x16\x88\x58"),))
        # The same bytes pass when the target does not declare the signature.
        PREPARE_RELEASE.reject_donor_derived_artifacts([path])
        with self.assertRaises(SystemExit) as failure:
            PREPARE_RELEASE.reject_donor_derived_artifacts([path], rules=rules)
        self.assertIn("test boot header", str(failure.exception))

    def test_refuses_findings_from_the_target_hook(self) -> None:
        path = self.artifact("bundle.tar")
        rules = SimpleNamespace(
            check_artifacts=lambda artifacts: [f"{path}: refused by the target hook"])
        with self.assertRaises(SystemExit) as failure:
            PREPARE_RELEASE.reject_donor_derived_artifacts([path], rules=rules)
        self.assertIn("refused by the target hook", str(failure.exception))

    def test_rules_schema_constrains_the_generator_manifest(self) -> None:
        payload = b"donor tail bytes"
        path = self.artifact("payload.bin", payload)
        manifest = self.root / "donor-artifacts.json"
        manifest.write_text(json.dumps({
            "schema": "example-donor-artifacts-v1",
            "artifacts": [{
                "name": "tee1-stage.bin",
                "sha256": hashlib.sha256(payload).hexdigest(),
            }],
        }))
        rules = SimpleNamespace(DONOR_MANIFEST_SCHEMA="example-donor-artifacts-v1")
        with self.assertRaises(SystemExit) as failure:
            PREPARE_RELEASE.reject_donor_derived_artifacts(
                [path], manifest, rules=rules)
        self.assertIn("matches donor artifact", str(failure.exception))
        with self.assertRaises(SystemExit) as failure:
            PREPARE_RELEASE.reject_donor_derived_artifacts(
                [path], manifest, rules=SimpleNamespace(
                    DONOR_MANIFEST_SCHEMA="another-target-v1"))
        self.assertIn("malformed", str(failure.exception))

    def test_component_gate_cli_calls_the_shared_scan(self) -> None:
        path = self.artifact("boot.img", b"\x88\x16\x88\x58" + b"\0" * 60)
        rules_path = self.root / "target-rules.py"
        rules_path.write_text(
            'BOOT_CHAIN_SIGNATURES = (("test boot header", b"\\x88\\x16\\x88\\x58"),)\n')
        result = subprocess.run([
            sys.executable, str(ROOT / "tools/check-release-components.py"),
            "--artifacts", str(path), "--target-rules", str(rules_path),
        ], text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("test boot header", result.stderr)
        without_rules = subprocess.run([
            sys.executable, str(ROOT / "tools/check-release-components.py"),
            "--artifacts", str(path),
        ], text=True, capture_output=True)
        self.assertEqual(without_rules.returncode, 0, without_rules.stderr)

    def test_donor_scan_skips_git_and_inspects_tar_archives(self) -> None:
        import io
        import tarfile

        git_dir = self.root / ".git"
        git_dir.mkdir(parents=True, exist_ok=True)
        (git_dir / "pack.bin").write_bytes(b"\x88\x16\x88\x58" + b"\0" * 32)
        rules = SimpleNamespace(
            BOOT_CHAIN_SIGNATURES=(("test boot header", b"\x88\x16\x88\x58"),),
            DONOR_MANIFEST_SCHEMA="example-donor-artifacts-v1",
        )
        # Scanning root skips .git/ even when rules declare the header.
        PREPARE_RELEASE.reject_donor_derived_artifacts([self.root], rules=rules)

        # A donor signature inside a .tar archive is caught.
        sig_tar = self.root / "candidate-sig.ota.tar"
        with tarfile.open(sig_tar, "w") as tf:
            payload = b"\x88\x16\x88\x58" + b"\0" * 48
            info = tarfile.TarInfo("boot/lk.bin")
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))
        with self.assertRaises(SystemExit) as failure:
            PREPARE_RELEASE.reject_donor_derived_artifacts([sig_tar], rules=rules)
        self.assertIn("candidate-sig.ota.tar:boot/lk.bin", str(failure.exception))

        # A donor manifest digest inside a .tar archive is also caught.
        digest_payload = b"nested donor kaeru bytes"
        manifest = self.root / "donor-artifacts.json"
        manifest.write_text(json.dumps({
            "schema": "example-donor-artifacts-v1",
            "artifacts": [{
                "name": "kaeru.bin",
                "sha256": hashlib.sha256(digest_payload).hexdigest(),
            }],
        }))
        dig_tar = self.root / "candidate-digest.ota.tar"
        with tarfile.open(dig_tar, "w") as tf:
            info = tarfile.TarInfo("payload/kaeru.bin")
            info.size = len(digest_payload)
            tf.addfile(info, io.BytesIO(digest_payload))
        with self.assertRaises(SystemExit) as failure:
            PREPARE_RELEASE.reject_donor_derived_artifacts(
                [dig_tar], manifest, rules=rules)
        self.assertIn("candidate-digest.ota.tar:payload/kaeru.bin", str(failure.exception))


class LidarDonorArtifactGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def artifact(self, name: str, data: bytes = b"clean release payload") -> Path:
        path = self.root / name
        path.write_bytes(data)
        return path

    def test_accepts_a_clean_artifact(self) -> None:
        # The radio gate opens supported containers, so the clean fixture must
        # be a real tar rather than a plain file carrying a .tar name.
        path = self.root / "ota.tar"
        payload = b"clean release payload"
        with tarfile.open(path, "w") as archive:
            info = tarfile.TarInfo("payload.bin")
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
        PREPARE_RELEASE.reject_donor_derived_artifacts([path], rules=LIDAR_RULES)

    def test_refuses_an_mtk_preloader_lk_or_tee_header(self) -> None:
        path = self.artifact("boot.img", b"\x88\x16\x88\x58" + b"\0" * 60)
        with self.assertRaises(SystemExit) as failure:
            PREPARE_RELEASE.reject_donor_derived_artifacts(
                [path], rules=LIDAR_RULES)
        self.assertIn("MTK preloader/LK/TEE header", str(failure.exception))

    def test_refuses_an_emmc_boot_preloader(self) -> None:
        path = self.artifact("preloader.bin", b"EMMC_BOOT" + b"\0" * 60)
        with self.assertRaises(SystemExit) as failure:
            PREPARE_RELEASE.reject_donor_derived_artifacts(
                [path], rules=LIDAR_RULES)
        self.assertIn("eMMC boot preloader", str(failure.exception))

    def test_radar_and_biscuit_mtk_shaped_assets_still_pass(self) -> None:
        # Radar and Biscuit releases ship MTK-headed LK/boot and Amonet images.
        for name, data in (
            ("lk.img", b"\x88\x16\x88\x58\0\0\0\0LK\0" + b"\0" * 60),
            ("boot.img", b"\x88\x16\x88\x58" + b"\0" * 60),
            ("preloader.bin", b"EMMC_BOOT" + b"\0" * 60),
        ):
            with self.subTest(name=name):
                path = self.artifact(name, data)
                PREPARE_RELEASE.reject_donor_derived_artifacts([path])
                with self.assertRaises(SystemExit):
                    PREPARE_RELEASE.reject_donor_derived_artifacts(
                        [path], rules=LIDAR_RULES)

    def test_refuses_gbl_by_extension_magic_and_name(self) -> None:
        for name, data in (
            ("radio.gbl", b"whatever"),
            ("blob.bin", bytes.fromhex("eb17a603") + b"\0" * 60),
            ("xncp-fw.bin", b"renamed radio image"),
        ):
            with self.subTest(name=name):
                path = self.artifact(name, data)
                # Other targets' release scans are unchanged.
                PREPARE_RELEASE.reject_donor_derived_artifacts([path])
                with self.assertRaises(SystemExit):
                    PREPARE_RELEASE.reject_donor_derived_artifacts(
                        [path], rules=LIDAR_RULES)

    def test_refuses_a_digest_from_the_generator_manifest(self) -> None:
        payload = b"donor tail bytes"
        path = self.artifact("payload.bin", payload)
        manifest = self.root / "donor-artifacts.json"
        manifest.write_text(json.dumps({
            "schema": LIDAR_RULES.DONOR_MANIFEST_SCHEMA,
            "artifacts": [{
                "name": "tee1-stage.bin",
                "sha256": hashlib.sha256(payload).hexdigest(),
            }],
        }))
        with self.assertRaises(SystemExit) as failure:
            PREPARE_RELEASE.reject_donor_derived_artifacts(
                [path], manifest, rules=LIDAR_RULES)
        self.assertIn("matches donor artifact", str(failure.exception))

    def test_component_gate_cli_calls_the_shared_scan(self) -> None:
        path = self.artifact("boot.img", b"\x88\x16\x88\x58" + b"\0" * 60)
        result = subprocess.run([
            sys.executable, str(ROOT / "tools/check-release-components.py"),
            "--artifacts", str(path),
            "--target-rules", str(ROOT / "tools/lidar_release_rules.py"),
        ], text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MTK preloader/LK/TEE header", result.stderr)
        radar = subprocess.run([
            sys.executable, str(ROOT / "tools/check-release-components.py"),
            "--artifacts", str(path),
        ], text=True, capture_output=True)
        self.assertEqual(radar.returncode, 0, radar.stderr)


if __name__ == "__main__":
    unittest.main()
