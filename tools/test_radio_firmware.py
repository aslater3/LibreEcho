#!/usr/bin/env python3
"""Tests for the EFR32 radio-firmware publication gate."""
from __future__ import annotations

import importlib.util
import io
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SQUASHFS_TOOLS = shutil.which("mksquashfs") and shutil.which("unsquashfs")


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


radio_firmware = load_module("radio_firmware", ROOT / "tools/radio_firmware.py")


class RadioFirmwareGateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write(self, name: str, payload: bytes) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return path

    def write_tar(self, name: str, members: dict[str, bytes]) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(path, "w") as archive:
            for member_name, payload in members.items():
                info = tarfile.TarInfo(member_name)
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))
        return path

    def write_zip(self, name: str, members: dict[str, bytes]) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as archive:
            for member_name, payload in members.items():
                archive.writestr(member_name, payload)
        return path

    def write_symlink_tar(self, name: str, target: str) -> Path:
        path = self.root / name
        with tarfile.open(path, "w") as archive:
            info = tarfile.TarInfo("payload")
            info.type = tarfile.SYMTYPE
            info.linkname = target
            archive.addfile(info)
        return path

    def write_symlink_zip(self, name: str, target: str) -> Path:
        path = self.root / name
        with zipfile.ZipFile(path, "w") as archive:
            info = zipfile.ZipInfo("payload")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, target)
        return path

    def build_squashfs(self, name: str, members: dict[str, bytes]) -> Path:
        source = self.root / (name + "-source")
        for member_name, payload in members.items():
            path = source / member_name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        output = self.root / (name + ".squashfs")
        subprocess.run(
            [shutil.which("mksquashfs"), str(source), str(output),
             "-noappend", "-comp", "lz4", "-all-root", "-no-xattrs",
             "-mkfs-time", "0", "-all-time", "0", "-no-progress"],
            check=True, capture_output=True,
        )
        return output

    def test_gbl_suffix_is_refused(self) -> None:
        self.write("bundle/lidar-ot-rcp.gbl", b"not really a gbl")
        findings = radio_firmware.check([self.root])
        self.assertEqual(len(findings), 1)
        self.assertIn(".gbl", findings[0])

    def test_gbl_magic_is_refused_without_suffix(self) -> None:
        self.write("bundle/payload", radio_firmware.GBL_MAGIC + b"\x00" * 64)
        findings = radio_firmware.check([self.root])
        self.assertEqual(len(findings), 1)
        self.assertIn("Gecko GBL magic", findings[0])

    def test_radio_firmware_name_with_binary_suffix_is_refused(self) -> None:
        self.write("bundle/xncp-fw.bin", b"\x00" * 16)
        findings = radio_firmware.check([self.root])
        self.assertEqual(len(findings), 1)
        self.assertIn("firmware name", findings[0])

    def test_source_and_ordinary_files_pass(self) -> None:
        self.write("tools/efr32-flash.c", b"int main(void) { return 0; }\n")
        self.write("image/boot.img", b"ANDROID!" + b"\x00" * 64)
        self.write("docs/thread.gbl.md", b"documentation\n")
        self.assertEqual(radio_firmware.check([self.root]), [])

    def test_ota_public_key_hex_is_not_firmware(self) -> None:
        self.write(
            "libreecho-lidar-v0.1.0-ota-public-key.hex",
            b"".join(b"%02x" % index for index in range(32)),
        )
        self.assertEqual(radio_firmware.check([self.root]), [])

    def test_textual_firmware_named_after_the_radio_is_refused(self) -> None:
        self.write("bundle/lidar-ot-rcp.hex", b":00000001FF\n")
        findings = radio_firmware.check([self.root])
        self.assertEqual(len(findings), 1)
        self.assertIn("firmware name", findings[0])

    def test_initial_install_tar_gbl_member_is_refused(self) -> None:
        path = self.write_tar(
            "libreecho-lidar-initial-install.tar",
            {"nested/lidar-ot-rcp.gbl": b"not really a gbl"},
        )
        findings = radio_firmware.check([path])
        self.assertEqual(len(findings), 1)
        self.assertIn("initial-install.tar!nested/lidar-ot-rcp.gbl", findings[0])
        self.assertIn(".gbl", findings[0])

    def test_ota_tar_gbl_magic_member_is_refused(self) -> None:
        path = self.write_tar(
            "libreecho-lidar.ota.tar",
            {"payloads/radio": radio_firmware.GBL_MAGIC + b"\x00" * 32},
        )
        findings = radio_firmware.check([path])
        self.assertEqual(len(findings), 1)
        self.assertIn("Gecko GBL magic", findings[0])

    def test_recovery_zip_gbl_member_is_refused(self) -> None:
        path = self.write_zip(
            "libreecho-lidar-install.zip",
            {"nested/lidar-ot-rcp.gbl": b"not really a gbl"},
        )
        findings = radio_firmware.check([path])
        self.assertEqual(len(findings), 1)
        self.assertIn("libreecho-lidar-install.zip!nested/lidar-ot-rcp.gbl", findings[0])

    def test_clean_tar_and_zip_pass(self) -> None:
        tar = self.write_tar(
            "libreecho-lidar-initial-install.tar",
            {"manifest.json": b"{}\n", "features/tts.bin": b"ordinary payload"},
        )
        archive = self.write_zip(
            "libreecho-lidar-install.zip",
            {"META-INF/com/google/android/update-binary": b"#!/sbin/sh\n"},
        )
        self.assertEqual(radio_firmware.check([tar, archive]), [])

    def test_tar_symlink_is_not_followed(self) -> None:
        path = self.write_symlink_tar("libreecho-lidar-initial-install.tar", "/etc/passwd")
        self.assertEqual(radio_firmware.check([path]), [])

    def test_zip_symlink_is_not_followed(self) -> None:
        path = self.write_symlink_zip("libreecho-lidar-install.zip", "/etc/passwd")
        self.assertEqual(radio_firmware.check([path]), [])

    def test_malformed_supported_containers_fail_closed(self) -> None:
        tar = self.write("broken.tar", b"this is not a tar archive")
        archive = self.write("broken.zip", b"this is not a zip archive")
        findings = radio_firmware.check([tar, archive])
        self.assertEqual(len(findings), 2)
        self.assertTrue(all("malformed" in finding for finding in findings))

    @unittest.skipUnless(SQUASHFS_TOOLS, "mksquashfs and unsquashfs are required")
    def test_squashfs_gbl_member_is_refused(self) -> None:
        path = self.build_squashfs(
            "dirty",
            {"usr/local/sbin/daemon": b"#!/bin/sh\n",
             "usr/share/firmware": radio_firmware.GBL_MAGIC + b"\x00" * 16},
        )
        findings = radio_firmware.check([path])
        self.assertEqual(len(findings), 1)
        self.assertIn("dirty.squashfs!usr/share/firmware", findings[0])
        self.assertIn("Gecko GBL magic", findings[0])

    @unittest.skipUnless(SQUASHFS_TOOLS, "mksquashfs and unsquashfs are required")
    def test_squashfs_radio_named_textual_firmware_is_refused(self) -> None:
        path = self.build_squashfs(
            "dirty-hex",
            {"usr/local/share/lidar-ot-rcp.hex": b":00000001FF\n"},
        )
        findings = radio_firmware.check([path])
        self.assertEqual(len(findings), 1)
        self.assertIn("firmware name", findings[0])

    @unittest.skipUnless(SQUASHFS_TOOLS, "mksquashfs and unsquashfs are required")
    def test_clean_squashfs_passes(self) -> None:
        path = self.build_squashfs(
            "clean",
            {"usr/local/sbin/daemon": b"#!/bin/sh\n", "usr/share/doc/readme": b"text\n"},
        )
        self.assertEqual(radio_firmware.check([path]), [])

    @unittest.skipUnless(SQUASHFS_TOOLS, "mksquashfs and unsquashfs are required")
    def test_nested_squashfs_inside_initial_install_is_refused(self) -> None:
        payload = self.build_squashfs(
            "nested-dirty",
            {"usr/share/firmware": radio_firmware.GBL_MAGIC + b"\x00" * 16},
        )
        bundle = self.root / "libreecho-lidar-initial-install.tar"
        with tarfile.open(bundle, "w") as archive:
            archive.add(payload, arcname="features/tts.squashfs")
        findings = radio_firmware.check([bundle])
        self.assertEqual(len(findings), 1)
        self.assertIn("initial-install.tar!features/tts.squashfs!usr/share/firmware", findings[0])

    @unittest.skipUnless(SQUASHFS_TOOLS, "mksquashfs and unsquashfs are required")
    def test_malformed_squashfs_fails_closed(self) -> None:
        path = self.write("broken.squashfs", b"hsqs" + b"\x00" * 64)
        findings = radio_firmware.check([path])
        self.assertEqual(len(findings), 1)
        self.assertIn("malformed squashfs", findings[0])

    def test_cli_exit_status(self) -> None:
        blocked = self.root / "blocked"
        clean = self.root / "clean"
        blocked.mkdir()
        clean.mkdir()
        (blocked / "payload.gbl").write_bytes(b"x")
        (clean / "notes.txt").write_text("release notes\n")
        with mock.patch.object(sys, "argv", ["radio_firmware.py", str(blocked)]):
            with mock.patch("sys.stderr"):
                self.assertEqual(radio_firmware.main(), 1)
        with mock.patch.object(sys, "argv", ["radio_firmware.py", str(clean)]):
            with mock.patch("sys.stdout"):
                self.assertEqual(radio_firmware.main(), 0)


if __name__ == "__main__":
    unittest.main()
