#!/usr/bin/env python3
"""Prepare a verified LibreEcho initial-install bundle without device access."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import grp
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import secrets
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from pathlib import Path
from typing import Any

PHASE = "RELEASE_READY"
SCHEMA = "libreecho-initial-install-v1"
SHA256 = re.compile(r"[0-9a-f]{64}")
RELEASE = re.compile(r"(?:radar-puffin|libreecho)-(?P<suffix>v[0-9]+\.[0-9]+\.[0-9]+|(?:nightly|build)-[0-9a-f-]+)")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
PUBLIC_NAME = re.compile(r"[A-Za-z0-9._-]+")
ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

BANNER = r"""
#      #####  ####   ####   #####  #####   ####  #   #   ###
#        #    #   #  #   #  #      #      #      #   #  #   #
#        #    ####   ####   ####   ####   #      #####  #   #
#        #    #   #  #  #   #      #      #      #   #  #   #
#####  #####  ####   #   #  #####  #####   ####  #   #   ###
""".strip("\n")

_COLOUR_ENABLED = False
COLOUR_GREEN = "\033[92m"
COLOUR_YELLOW = "\033[93m"
COLOUR_RESET = "\033[0m"


class InstallerError(RuntimeError):
    """The bundle, cache, or resumable state does not meet the install contract."""


class FastbootTransportError(InstallerError):
    """The fastboot product could not be read (USB/transport). Never an identity mismatch."""


ACTIVE_LOG_PATH: Path | None = None


class _Tee:
    """Write visible output to both the terminal and the per-run log."""

    def __init__(self, console, logfile):
        self.console = console
        self.logfile = logfile

    def write(self, text: str) -> int:
        self.console.write(text)
        self.logfile.write(ANSI_ESCAPE.sub("", text))
        return len(text)

    def flush(self) -> None:
        self.console.flush()
        self.logfile.flush()

    def isatty(self) -> bool:
        return self.console.isatty()


def _colour(text: str, code: str) -> str:
    if not _COLOUR_ENABLED:
        return text
    return f"{code}{text}{COLOUR_RESET}"


def print_banner() -> None:
    """Print the installer identity before any host/device output."""
    print()
    print(_colour(BANNER, COLOUR_GREEN), flush=True)
    print("LibreEcho initial installer", flush=True)
    print()


def _append_log(text: str) -> None:
    if ACTIVE_LOG_PATH is None:
        return
    try:
        with ACTIVE_LOG_PATH.open("a", encoding="utf-8") as stream:
            stream.write(text)
            if not text.endswith("\n"):
                stream.write("\n")
    except OSError:
        # Logging must not prevent the guarded install from reporting its real
        # result; console output remains available through _Tee.
        pass


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _safe_regular(path: Path) -> None:
    if not path.is_file() or path.is_symlink():
        raise InstallerError(f"unsafe or missing regular file: {path}")


BOOT_BYTES = 16 * 1024 * 1024
# Legacy amonet v1 repartitioning shrinks the stock userdata to make room for
# its boot_*_tmp wrappers: Radar 0x4effbe00 -> 0x41380000 (0x209c00 sectors)
# and Biscuit 0x4f7fbe00 -> 0x41b80000 (0x20dc00 sectors). Both legacy sizes
# remain accepted on either board, as before, for units with amonet history.
USERDATA_BYTES = 0x209C00 * 512
USERDATA_VARIANT_BYTES = 0x20DC00 * 512
USERDATA_SUPPORTED_BYTES = frozenset((USERDATA_BYTES, USERDATA_VARIANT_BYTES))
# The pinned Kaeru fastbrick chains do not repartition (and the Biscuit chain
# restores a legacy-patched GPT), so a unit unlocked from stock keeps its
# board's stock GPT userdata (pinned amonet gpt-radar.bin / gpt-biscuit.bin).
# Neither is a multiple of 4 KiB; the filesystem covers the 4 KiB-aligned
# prefix only. Keep every allowlist exact and per-target so an unknown layout
# still fails closed before any write.
USERDATA_RADAR_STOCK_BYTES = (0x747FDE - 0x4D0000 + 1) * 512
USERDATA_BISCUIT_STOCK_BYTES = (0x74BFDE - 0x4D0000 + 1) * 512
# Lidar has no Amonet repartitioning history, so each unit keeps its own stock
# GPT userdata: 9647071 sectors on the reviewed unit (Platform
# tools/mt8167-arm64/libreecho_platform_targets.py:37) and 9974751 on another
# Echo Plus 2nd Gen, whose boot areas are 4 MiB instead of 2 MiB while every
# other partition offset still matches. The installer sizes the ext4 from the
# live `partition-size:userdata`, so Lidar is not tied to one sector count; the
# stock value stays only as the reviewed reference.
USERDATA_LIDAR_STOCK_BYTES = 9647071 * 512
USERDATA_TARGET_BYTES = {
    "radar_puffin": frozenset((USERDATA_RADAR_STOCK_BYTES,)),
    "biscuit": frozenset((USERDATA_BISCUIT_STOCK_BYTES,)),
}
# Any other userdata size is accepted when it is at least the smallest reviewed
# layout and within a sane upper bound. The installed image identifies the
# partition by PARTNAME=userdata plus the LIBREECHO_DATA ext4 label written
# below, with the same floor (LibreEcho-Platform #249, LibreEcho #257). The
# device reports the live GPT size, so this bound only rejects a damaged or
# foreign layout, not a different eMMC generation.
USERDATA_MIN_BYTES = USERDATA_BYTES
USERDATA_MAX_BYTES = 16 * 1024 * 1024 * 1024
# Sparse userdata expands to every allocated ext4 block: inode tables, journal,
# bitmaps and directory padding, not only live data. Radar and Biscuit stay at
# the reviewed 64 MiB. A Lidar userdata is ~5 GiB and mkfs alone allocates about
# 80 MB of inode tables plus a 64 MiB journal (157 MB on the unit in #16). Kaeru
# advertises max-download-size 0x8000000 and receives no chunk that large
# because sparse chunks are split, so 256 MiB is the Lidar programmed budget.
USERDATA_WRITE_BUDGET_BYTES = 64 * 1024 * 1024
USERDATA_WRITE_BUDGETS = {"lidar": 256 * 1024 * 1024}
# Sparse userdata expands to roughly 1.09 GiB in LK. Do not apply the short
# control-command timeout to this bounded eMMC operation.
USERDATA_FLASH_TIMEOUT = 900
# Boot-slot confirmation. The preloader refuses a slot whose retry counter
# reaches zero while its success flag is 0, so the installer verifies the
# running slot against the same boot/recovery-plane preflight the reviewed
# device-side confirm path uses: two minutes of uptime, a published ADB
# FunctionFS control plane, and a running web service.
BOOTCTL = "/usr/local/sbin/libreecho-bootctl"
BOOT_DIAGNOSTIC_LABELS = frozenset({
    "bootctl-status", "boot-health", "boot-history", "boot-count", "init-verdicts",
})
BOOT_SLOT_PREFLIGHT_UPTIME_SECONDS = 120
BOOT_SLOT_PREFLIGHT_TIMEOUT = 180
BOOTOPT = b"bootopt=64S3,32N2,32N2"
# The MT8167 Lidar kernel is arm64; its boot image, like stock boot_a, carries
# 64N2 as the 64-bit kernel page-size contract.
BOOTOPT_LIDAR = b"bootopt=64S3,32N2,64N2"
BOOTOPT_TARGETS = {"lidar": BOOTOPT_LIDAR}
RELEASE_REPOSITORY = "https://github.com/aslater3/LibreEcho"
# Pinned community Amonet ZIPs, identical to the web installer's profiles.js.
# Each target has its own archive. Payloads are chosen by exact lk_build_desc.
AMONET_PINS = {
    "radar_puffin": {
        "archive": "amonet-radar-v1.0.0.zip",
        "archive_size": 58531162,
        "archive_sha256": "ecdb07bc05a508532e5ffed77121592d492b1a91572839e0f17545421f398f1a",
        "lk_builds": {
            "59779ca-20220524_183401": {"payload": "fastbrick-20220524.img", "size": 114509028,
                                        "sha256": "cc78ba7e497b7049361da4e3a85a69ee33e0e6cc5eef89e2752bc8c024f63ffb"},
            "63cb91b-20221007_072309": {"payload": "fastbrick.img", "size": 114294816,
                                        "sha256": "d4001739e752149b0e07ed6c2ffa6fc7ff4cbd08e63e7b6d7251d9bce4d4c494"},
            "63cb91b-20221007_073612": {"payload": "fastbrick.img", "size": 114294816,
                                        "sha256": "d4001739e752149b0e07ed6c2ffa6fc7ff4cbd08e63e7b6d7251d9bce4d4c494"},
        },
    },
    # Biscuit accepts any LK build. A reviewed build maps to its own payload; any other
    # build gets the archive's default fastbrick.img, as upstream fastbrick.sh does.
    "biscuit": {
        "archive": "amonet-biscuit-v2.0.0.zip",
        "archive_size": 55989416,
        "archive_sha256": "98297293701082bc7272efe077f941c56fc7b6e1f27ef6f2e93b6e4c6fc7b62d",
        "default_payload": {"payload": "fastbrick.img", "size": 114294816,
                            "sha256": "51947565f2ca1a7fc7c0cd4aa888c3e1bbaadb1b135454a720fff36bbeb2ff9e"},
        "lk_builds": {
            "63cb91b-20221007_072309": {"payload": "fastbrick-20221007.img", "size": 114349580,
                                        "sha256": "1100a16f152d713a3c9794f5954c657075db7a602e42f53b6775d4a7f31a4395"},
        },
    },
}
# Reviewed host fastboot binaries packaged inside the pinned Amonet ZIPs. The Radar and
# Biscuit archives ship byte-identical copies. Only the one whose architecture matches
# this host is extracted, and only after size and SHA-256 match these pins. System
# fastboot is still used for formatting, boot flashing, and identity checks.
AMONET_HOST_TOOLS = {
    "fastboot": {"machine": "x86_64", "size": 7314048,
                 "sha256": "cb3d13b850143da85eb4b2099462514894459213da93d03d6ff4782d927d6e20"},
    "fastboot32": {"machine": "i386", "size": 7050644,
                   "sha256": "8912e9926cfc45503ad960866501305a684462b1dd1a44c5d82b1f075d6dd8c1"},
}
# Device-side identity used only for verified ADB/TWRP recovery after a brick.
ADB_DEVICE_PROP = {"radar_puffin": "radar", "biscuit": "biscuit", "lidar": "lidar"}
# Upstream stage1/lkloader.c and include/stage1/lkloader.h: every expdb sub-partition begins with
# a header whose magic is LK_MAGIC, whose data size is at +4, whose name is at +8, and whose
# extended magic is at +48. The chain is LK at offset 0, then Kaeru at round8(512 + LK data).
LK_MAGIC = 0x58881688
LK_EXT_MAGIC = 0x58891689
LK_HEADER_MIN = 80
LK_HEADER_DEFAULT = 512
LK_ALIGNMENT = 8
# Issue #325: on LibreEcho images from before LibreEcho-Platform #209 (2026-09-30), a reboot to
# bootloader/fastboot requested from the running OS makes /init write FASTBOOT_PLEASE over
# expdb offset 0. On a Kaeru chain that destroys the LK header and the unit loops in USBDL
# ("Failed to load LK"). The radar-kaeru-migration kit's pinned radar-kaeru.bin carries its
# Kaeru header at round8(512 + 240192): a FASTBOOT_PLEASE or zeroed expdb head with that
# header still present is a clobbered Kaeru chain, not a legacy Amonet v1 one (LibreEcho #327).
EXPDB_LEGACY_MARKER = b"FASTBOOT_PLEASE"
MIGRATION_KIT_KAERU_OFFSET = 240704
# Probe of the running image, the same signal the migration kit's preflight reads (#327):
# images before Platform #209 carry the FASTBOOT_PLEASE literal in /init (libreecho-init).
IMAGE_REBOOT_PROBE = (
    'if [ -f /etc/libreecho/image-profile ]; then echo "profile=$(head -n1 /etc/libreecho/image-profile)"; '
    'else echo profile=missing; fi; echo "init_markers=$(grep -c FASTBOOT_PLEASE /init 2>/dev/null)"'
)
MANUAL_FASTBOOT_ROUTE = (
    "Enter Kaeru fastboot by hand instead: unplug the power (do not use adb to reboot it), then hold "
    "Volume Down (-) only while plugging the power back in (install guide, \"Which button to hold\"). "
    "Then run the same --reinstall command again; the installer finds the unit in fastboot and does "
    "not reboot it. A radar-kaeru-migration kit that includes the issue #325 reboot guard (LibreEcho "
    "#327) also reaches fastboot safely with ./migrate.sh -s SERIAL --gpt-fix --verify."
)
GPT_FIX_NEXT_STEPS = (
    "Use a radar-kaeru-migration kit that includes the issue #325 reboot guard (LibreEcho #327; "
    "older kits reboot through the old OS and leave the unit unable to boot). Run "
    "./migrate.sh -s SERIAL --gpt-fix --dry-run, then ./migrate.sh -s SERIAL --gpt-fix --verify, "
    "which ends with the unit in Kaeru fastboot. Keep it there and run one-shot with --reinstall "
    "--target radar_puffin --install-id <new-name> from fastboot. Do not use adb to reboot the "
    "running old LibreEcho to bootloader or fastboot, and do not boot it again after the kit: "
    "the old OS overwrites the Kaeru chain in expdb (issue #325)."
)
# Platform AGENTS.md, "Boot-chain safety" rule 2, requires the chain
# generation to be established before any flash write. On the amonet v2.0.0
# chain expdb[0:16] starts with the MTK image header of the Kaeru LK-stage
# payload; an ASCII FASTBOOT_PLEASE marker there means the chain is broken.
EXPDB_PREFIX_BYTES = 16
MTK_IMAGE_MAGIC = LK_MAGIC.to_bytes(4, "little")
FASTBOOT_PLEASE = b"FASTBOOT_PLEASE"
KAERU_CHAIN_GENERATION = "kaeru-v2"
# Lidar Kaeru fastboot USB identity.
LIDAR_FASTBOOT_VID = 0x0BB4
LIDAR_FASTBOOT_PID = 0x0C01
LIDAR_FETCH_MAX = 0x100000
# MT8167 BROM (MediaTek preloader USB download mode).
LIDAR_BROM_VID = 0x0E8D
LIDAR_BROM_PID = 0x0003
# The Lidar chain is built and assembled on the owner's machine; the installer
# never downloads it. It builds the images into the host chain directory and
# runs the writer from there. The preloader is the 2019 build from boot area 1.
LIDAR_PRELOADER_SHA256 = "fb987ad9cd2af5e4d86e6476f1f154e555795d915d247a23110b80ed0363de45"
LIDAR_CHAIN_FILES = ("lidar-kaeru.bin", "tee-payload.bin", "preloader.img")
# Reviewed stock lk_a and tee1 digests that Kaeru and Koboreru may be built
# from, identical to release/lidar-donors.json (a test asserts they match). The
# value names the firmware the donor came from. A digest that is absent is
# refused before any chain write, so an unreviewed LK or TEE build cannot slip
# through. The marketing Fire OS version was not recorded for this build, so the
# LK build descriptor identifies it (lab-notes/phase-01 and phase-04).
LIDAR_DONORS = {
    "lk_a": {"e1f541d1a793ca98d2d995f875d227998bd5ac6368e44d814f63a6515fff9d5c":
             "LK build 6f7225e-20230407_030004"},
    "tee1": {"aa2b92914cf3dc8dcfebc958b99d752cb98bb20a79bf48570639587c838ad75e":
             "LK build 6f7225e-20230407_030004"},
}
LIDAR_DONOR_AREAS = ("lk_a", "tee1")
LIDAR_DONOR_REPORT = RELEASE_REPOSITORY + "/issues/394"
# The chain images are built on this machine from the unit's own donors. These
# public source commits are fetched and checked by commit id, so a moved branch
# cannot change the bytes that end up in Kaeru or Koboreru.
LIDAR_CHAIN_SOURCES = {
    "kaeru": {
        "url": "https://github.com/aslater3/kaeru.git",
        "commit": "d3a538be5acc1e72e2e67c454d4d7071e4db8891",
    },
    "amonet-koboreru": {
        "url": "https://github.com/aslater3/amonet-koboreru.git",
        "commit": "b31c0843e60dc1ad3df1dd35958df79c84e8b205",
    },
    "amonet": {
        "url": "https://github.com/aslater3/amonet.git",
        "commit": "8d752eb75ef509a8e8495ee283d869658f4e9ee9",
    },
    "liblk": {
        "url": "https://github.com/aslater3/liblk.git",
        "commit": "75c8f14f16457b6c53d950d18d1ed7d2a665bed6",
    },
}
# Kaeru's utils/requirements.txt with every PyPI dependency version- and
# hash-pinned; liblk has no PyPI release and is fetched by pinned commit from
# LIDAR_CHAIN_SOURCES['liblk'] without invoking unpinned build dependencies.
LIDAR_CHAIN_REQUIREMENTS = (
    "capstone==5.0.6 "
    "--hash=sha256:0bca16e1c3ca1b928df6103b3889dcb6df7b05392d75a0b7af3508798148b899 "
    "--hash=sha256:539191906a34ad1c573ec12b787b2caf154ea41175db6ded9def00aea8151099 "
    "--hash=sha256:e0b87b283905e4fc43635ca04cf26f4a5d9e8375852e5464d38938f3a28c207a "
    "--hash=sha256:fa7892f0c89455078c18f07d2d309fb07baa53061b8f9a63db1ea00d41a46726 "
    "--hash=sha256:0358855773100bb91ae6681fabce7299df83156945ba943f6211061a592c54a6 "
    "--hash=sha256:667d6466dab1522fa5e9659be5cf1aca83e4fc3da7d15d0e5e6047f71fb46c4a "
    "--hash=sha256:45c0e25500dd8d283d3b70f2e10cebfec93ab8bdaf6af9a763a0a999b4705891 "
    "--hash=sha256:22f1f2f118f8fa1d1c5c90bca90e75864d55e16349b3c03aaea0e86b4a45d2a9 "
    "--hash=sha256:bc23cf634f51d0e53bdd04ea53ccfff7fc9060dfe58dff1e1b260ce40e5538ff "
    "--hash=sha256:761c3deae00b22ac697081cdae1383bb90659dd0d79387a09cf5bdbb22b17064 "
    "--hash=sha256:b11a87d67751b006b9b44428d59c99512e6d6c89cf7dff8cdd92d9065628b5a0",
    "pyasn1==0.6.5 "
    "--hash=sha256:4017b0fce125096b8573b39c989fdb1a4b19cf761e683398184550fea0e66587 "
    "--hash=sha256:6b11616a6bcf3a40e635f082bb232fa57b5e0dd7f517bd7ddd69ec3794508a47",
)
# Kaeru's Makefile defaults to Debian's arm-linux-gnueabihf- prefix; the pinned
# Arm GNU Toolchain spells the same interpreter arm-none-linux-gnueabihf-.
LIDAR_KAERU_CROSS_COMPILE = "arm-none-linux-gnueabihf-"
LIDAR_CHAIN_HOST_TOOLS = (
    "git", "make", "python3",
    LIDAR_KAERU_CROSS_COMPILE + "gcc", LIDAR_KAERU_CROSS_COMPILE + "as",
    LIDAR_KAERU_CROSS_COMPILE + "ld", LIDAR_KAERU_CROSS_COMPILE + "objcopy",
    "arm-none-eabi-gcc", "arm-none-eabi-as", "arm-none-eabi-objcopy",
)
LIDAR_BROM_PAYLOAD_FILES = ("payload.bin", "stage1.bin")
LIDAR_BOOTROM_MARKER = "AMONET LIDAR CHAIN WRITTEN"
USB_READ_TIMEOUT_MS = 10000
# A stock bootloader refuses `oem kaeru-version`; anything else is indeterminate.
FASTBOOT_COMMAND_REFUSED = re.compile(
    r"FAIL(?:ED)?[^\n]*?(?:unknown command|not allowed|not supported|unsupported|invalid command|unrecognized|restricted on locked)",
    re.IGNORECASE)
FASTBOOT_TRANSPORT_ERROR = re.compile(
    r"write failed|read failed|usb_|no devices|no permissions|protocol error|cannot (?:open|claim)|unable to|disconnected|timed out|I/O error",
    re.IGNORECASE)
# BRICK_SUBMITTED is persisted before the brick is sent. AMONET_VERIFIED is the legacy
# pre-submission marker; it is reconcile-only and never triggers another brick.
ONE_SHOT_PHASES = {
    "RELEASE_READY", "BRICK_SUBMITTED", "AMONET_VERIFIED", "AMONET_HANDOFF", "FASTBOOT_READY",
    "BOOT_WRITTEN", "ADB_READY", "READBACK_VERIFIED", "FEATURES_STAGED",
    "WEBUI_FORWARDED", "SETUP_DELIVERED", "INSTALL_COMPLETE",
}
UNRECONCILED_BRICK_PHASES = {"BRICK_SUBMITTED", "AMONET_VERIFIED"}


def require_host_commands(*commands: str) -> None:
    missing = [command for command in commands if shutil.which(command) is None]
    if missing:
        raise InstallerError("required host command(s) missing: " + ", ".join(missing))


def _executable_path(command: str) -> Path:
    resolved = shutil.which(command)
    if resolved is None:
        raise InstallerError(f"required host executable is missing: {command}")
    path = Path(resolved).resolve()
    if not path.is_file() or not os.access(path, os.X_OK):
        raise InstallerError(f"required host executable is not runnable: {path}")
    return path


def _copy_executable(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".part")
    shutil.copy2(source, temporary)
    temporary.chmod(0o755)
    os.replace(temporary, destination)


def _find_mke2fs(fastboot_source: Path) -> Path | None:
    path_from_path = shutil.which("mke2fs")
    candidates = (
        fastboot_source.parent / "mke2fs",
        Path(path_from_path) if path_from_path else None,
        Path("/usr/sbin/mke2fs"),
        Path("/usr/bin/mke2fs"),
    )
    for candidate in candidates:
        if candidate is not None:
            try:
                candidate = candidate.resolve()
            except OSError:
                continue
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate
    return None


def _find_dumpe2fs() -> Path | None:
    candidate = shutil.which("dumpe2fs")
    for path in (Path(candidate) if candidate else None,
                 Path("/usr/sbin/dumpe2fs"), Path("/sbin/dumpe2fs")):
        if path is not None and path.is_file() and os.access(path, os.X_OK):
            return path.resolve()
    return None


def _install_host_format_tools() -> None:
    apt_get = shutil.which("apt-get")
    if apt_get is None:
        raise InstallerError(
            "userdata image tools are missing and apt-get is unavailable; install "
            "e2fsprogs manually before starting a hardware run"
        )
    prefix = [] if os.geteuid() == 0 else ([shutil.which("sudo")] if shutil.which("sudo") else None)
    if prefix is None:
        raise InstallerError(
            "userdata image tools are missing and sudo is unavailable; install "
            "e2fsprogs manually before starting a hardware run"
        )
    command_prefix = [item for item in prefix if item]
    print("HOST PREFLIGHT: installing missing userdata image tools before device access.", flush=True)
    _run_command(command_prefix + [apt_get, "update"], 300)
    _run_command(command_prefix + [apt_get, "install", "-y", "e2fsprogs"], 300)


def prepare_fastboot_tools(
    fastboot_bin: str,
    cache_root: Path,
    *,
    install_host_deps: bool = False,
) -> str:
    """Stage and probe the actual formatter dependencies before device access."""
    fastboot_source = _executable_path(fastboot_bin)
    mke2fs = _find_mke2fs(fastboot_source)
    dumpe2fs = _find_dumpe2fs()
    if (mke2fs is None or dumpe2fs is None) and install_host_deps:
        _install_host_format_tools()
        mke2fs = _find_mke2fs(fastboot_source)
        dumpe2fs = _find_dumpe2fs()
    if mke2fs is None or dumpe2fs is None:
        missing = ", ".join(
            name for name, path in (("mke2fs", mke2fs), ("dumpe2fs", dumpe2fs)) if path is None
        )
        raise InstallerError(
            f"HOST PREFLIGHT: {missing} required for userdata image generation but not found. "
            "Re-run with --install-host-deps or install e2fsprogs manually."
        )
    tool_root = cache_root / "host-tools"
    staged_fastboot = tool_root / "fastboot"
    _copy_executable(fastboot_source, staged_fastboot)
    for name, source in (("mke2fs", mke2fs), ("dumpe2fs", dumpe2fs)):
        _copy_executable(source, tool_root / name)
    for name, args, accepted in (
        ("fastboot", ["--version"], (0,)),
        ("mke2fs", ["-V"], (0, 1)),
        ("dumpe2fs", ["-V"], (0,)),
    ):
        probe = _run_command([str(tool_root / name), *args], 20, check=False)
        if probe.returncode not in accepted:
            raise InstallerError(f"HOST PREFLIGHT: staged {name} did not run successfully")
    print(
        f"HOST PREFLIGHT: fastboot={staged_fastboot}, mke2fs={tool_root / 'mke2fs'}, "
        f"dumpe2fs={tool_root / 'dumpe2fs'}; userdata image tools ready before device access.",
        flush=True,
    )
    return str(staged_fastboot)


def _run_command(argv: list[str], timeout: float, *, check: bool = True,
                 cwd: "Path | str | None" = None,
                 stdin: "int | None" = None,
                 env: "dict[str, str] | None" = None) -> subprocess.CompletedProcess[str]:
    _append_log(f"COMMAND start timeout={timeout:g}: {argv!r}")
    try:
        result = subprocess.run(argv, text=True, capture_output=True, timeout=timeout,
                                cwd=cwd, stdin=stdin, env=env)
    except (OSError, subprocess.TimeoutExpired) as error:
        _append_log(f"COMMAND exception: {type(error).__name__}: {error}")
        raise InstallerError(f"command failed or timed out: {' '.join(argv)}") from error
    _append_log(f"COMMAND result rc={result.returncode}: {argv!r}")
    if result.stdout:
        _append_log("COMMAND stdout:\n" + result.stdout.rstrip("\n"))
    if result.stderr:
        _append_log("COMMAND stderr:\n" + result.stderr.rstrip("\n"))
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-500:]
        raise InstallerError(f"command failed ({result.returncode}): {' '.join(argv)}: {detail}")
    return result


def _run_command_with_heartbeat(
    argv: list[str],
    timeout: float,
    message: str,
    *,
    interval: float = 15,
) -> subprocess.CompletedProcess[str]:
    """Run a quiet long command while printing honest elapsed-time heartbeats."""
    _append_log(f"COMMAND start timeout={timeout:g}: {argv!r}")
    started = time.monotonic()
    try:
        process = subprocess.Popen(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as error:
        _append_log(f"COMMAND exception: {type(error).__name__}: {error}")
        raise InstallerError(f"command failed or timed out: {' '.join(argv)}") from error
    while True:
        elapsed = time.monotonic() - started
        remaining = timeout - elapsed
        if remaining <= 0:
            process.kill()
            stdout, stderr = process.communicate()
            _append_log(f"COMMAND timeout after {timeout:g}s: {argv!r}")
            if stdout:
                _append_log("COMMAND stdout:\n" + stdout.rstrip("\n"))
            if stderr:
                _append_log("COMMAND stderr:\n" + stderr.rstrip("\n"))
            raise InstallerError(f"command timed out after {timeout:g}s: {' '.join(argv)}")
        try:
            stdout, stderr = process.communicate(timeout=min(interval, remaining))
            break
        except subprocess.TimeoutExpired:
            print(f"{message} ({int(time.monotonic() - started)}s elapsed)", flush=True)
    result = subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
    _append_log(f"COMMAND result rc={result.returncode}: {argv!r}")
    if result.stdout:
        _append_log("COMMAND stdout:\n" + result.stdout.rstrip("\n"))
    if result.stderr:
        _append_log("COMMAND stderr:\n" + result.stderr.rstrip("\n"))
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-500:]
        raise InstallerError(f"command failed ({result.returncode}): {' '.join(argv)}: {detail}")
    return result


def _download_url(url: str, destination: Path, label: str) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".part")
    print(f"Downloading {label}...", flush=True)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "LibreEcho-installer/1"})
        with urllib.request.urlopen(request, timeout=30) as response, temporary.open("wb") as stream:
            total = int(response.headers.get("Content-Length", "0") or 0)
            copied = 0
            last_notice = time.monotonic()
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                stream.write(block)
                copied += len(block)
                now = time.monotonic()
                if now - last_notice >= 2:
                    suffix = f"/{total}" if total else ""
                    print(f"  {copied} bytes{suffix}", flush=True)
                    last_notice = now
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    except (OSError, urllib.error.URLError, urllib.error.HTTPError) as error:
        temporary.unlink(missing_ok=True)
        raise InstallerError(f"download failed: {url}") from error
    return destination


def _github_repo_parts(repository: str) -> tuple[str, str]:
    parsed = urllib.parse.urlparse(repository.rstrip("/"))
    if parsed.scheme != "https" or parsed.netloc != "github.com":
        raise InstallerError("only HTTPS GitHub repositories are supported for downloads")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) != 2 or any(not PUBLIC_NAME.fullmatch(part) for part in parts):
        raise InstallerError("malformed GitHub repository URL")
    return parts[0], parts[1].removesuffix(".git")


def download_release(release_tag: str, repository: str, download_root: Path | str, target: str = "radar_puffin") -> Path:
    owner, repo = _github_repo_parts(repository)
    prefix = target_asset_prefix(release_tag, target)
    destination = Path(download_root) / release_tag
    sums_path = destination / f"{prefix}-SHA256SUMS"
    sums_url = f"https://github.com/{owner}/{repo}/releases/download/{urllib.parse.quote(release_tag)}/{sums_path.name}"
    _download_url(sums_url, sums_path, "release checksums")
    records = _checksums(sums_path, None)
    required = {
        f"{prefix}-boot.img", f"{prefix}-initial-install.tar",
        f"{prefix}-installer.py", f"{prefix}-ota-public-key.hex",
        f"{prefix}-release-notes.md", f"{prefix}.ota.tar",
    }
    required.update(
        f"{prefix}-{feature}.{suffix}"
        for feature in ("airplay2", "assistant", "stt", "tts", "wakeword")
        for suffix in ("squashfs", "manifest.json")
    )
    if not required.issubset(records):
        raise InstallerError(f"release is missing required assets: {sorted(required - set(records))}")
    alias = f"libreecho-{TARGET_INDEX[target]['release_slug']}-stable.ota.tar"
    reuse_alias = release_suffix(release_tag).startswith("v") and alias in records
    if reuse_alias and records[alias] != records[f"{prefix}.ota.tar"]:
        raise InstallerError("stable OTA alias checksum differs from versioned OTA")
    for name, digest in records.items():
        if name == sums_path.name or (reuse_alias and name == alias):
            continue
        path = destination / name
        if path.is_file() and not path.is_symlink() and _sha256(path) == digest:
            print(f"  cached verified {name} sha256={digest}", flush=True)
            continue
        path = _download_url(
            f"https://github.com/{owner}/{repo}/releases/download/{urllib.parse.quote(release_tag)}/{urllib.parse.quote(name)}",
            destination / name, name,
        )
        if _sha256(path) != digest:
            raise InstallerError(f"downloaded release hash mismatch: {name}")
        print(f"  verified {name} sha256={digest}", flush=True)
    if reuse_alias:
        # Keep the complete checksum inventory without another transfer or copy.
        alias_path = destination / alias
        alias_path.unlink(missing_ok=True)
        os.link(destination / f"{prefix}.ota.tar", alias_path)
    return destination


def fastboot_devices(fastboot_bin: str) -> list[str]:
    result = _run_command([fastboot_bin, "devices"], 10)
    return [line.split()[0] for line in result.stdout.splitlines() if len(line.split()) >= 2 and line.split()[1] == "fastboot"]


def wait_for_fastboot_serial(fastboot_bin: str, requested: str, timeout: float,
                             notice: str = "Brick payload complete; waiting for fastboot USB re-enumeration.") -> str:
    print(notice, flush=True)
    deadline = time.monotonic() + timeout
    next_notice = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            devices = fastboot_devices(fastboot_bin)
        except InstallerError:
            devices = []
        if requested != "auto" and requested in devices:
            print(f"Fastboot detected: {requested}", flush=True)
            return requested
        if requested == "auto" and len(devices) == 1:
            print(f"Fastboot detected: {devices[0]}", flush=True)
            return devices[0]
        now = time.monotonic()
        if now >= next_notice:
            remaining = max(0, int(deadline - now))
            print(f"Fastboot status: waiting for device USB ({remaining}s timeout remaining).", flush=True)
            next_notice = now + 10
        time.sleep(1)
    raise InstallerError("timed out waiting for fastboot USB")


def adb_devices(adb_bin: str, states: tuple[str, ...] = ("device",)) -> list[str]:
    result = _run_command([adb_bin, "devices"], 10)
    return [line.split()[0] for line in result.stdout.splitlines() if len(line.split()) >= 2 and line.split()[1] in states]


def select_adb_serial(adb_bin: str, requested: str) -> str:
    devices = adb_devices(adb_bin)
    if requested == "auto":
        if len(devices) != 1:
            raise InstallerError(f"expected exactly one ADB device, found {len(devices)}")
        return devices[0]
    if requested not in devices:
        raise InstallerError(f"ADB serial is not present: {requested}")
    return requested


def select_fastboot_serial(fastboot_bin: str, requested: str) -> str:
    devices = fastboot_devices(fastboot_bin)
    if requested == "auto":
        if len(devices) != 1:
            raise InstallerError(f"expected exactly one fastboot device, found {len(devices)}")
        return devices[0]
    if requested not in devices:
        raise InstallerError(f"fastboot serial is not present: {requested}")
    return requested


# Generated from release/targets/*.json; verified by Product target tests.
# hw_profile and arch are the canonical descriptor values; OTA manifests carry the
# userspace architecture (armv7) separately, see _target_ota_plan.
TARGET_INDEX = {
    "radar_puffin": {"release_slug": "radar-puffin", "fastboot_products": ["RADAR"],
                     "soc": "mt8163", "arch": "arm32", "hw_profile": "radar_puffin@1",
                     "boot_slots": ["boot_a", "boot_b"]},
    "biscuit": {"release_slug": "biscuit", "fastboot_products": ["BISCUIT"],
                "soc": "mt8163", "arch": "arm32", "hw_profile": "biscuit@0",
                "boot_slots": ["boot_a", "boot_b"]},
    "lidar": {"release_slug": "lidar", "fastboot_products": ["LIDAR"],
              "soc": "mt8167", "arch": "arm64", "hw_profile": "lidar@1",
              "boot_slots": ["boot_a", "boot_b"]},
}
# Generated from release/targets/*.json; verified by Product target tests.
# Mirrors Installer-Web's per-profile hardwareAccepted gate: a descriptor whose
# hardware_accepted is false is refused unless the operator opts in.
TARGET_HARDWARE_ACCEPTED = {"radar_puffin": True, "biscuit": True, "lidar": False}


def target_hardware_accepted(target: str) -> bool:
    """True only when the target's descriptor has passed hardware acceptance."""
    return TARGET_HARDWARE_ACCEPTED.get(target) is True


def require_target_hardware_acceptance(target: str, *, allow_unaccepted: bool = False) -> None:
    """Refuse an unaccepted target unless the operator passed the explicit opt-in."""
    if allow_unaccepted or target_hardware_accepted(target):
        return
    raise InstallerError(
        f"{target} has not completed hardware acceptance, so this installer refuses it; "
        "pass --accept-unaccepted-target to install the experimental target anyway"
    )


# How a target's boot chain gets to Kaeru fastboot. "amonet" pins a community
# fastbrick payload; "already-converted" sends no fastbrick payload and only
# accepts a unit that already answers as Kaeru fastboot at this gate. Lidar's
# PIN rule stays "already-converted" because its stock-unit path builds and
# runs the BROM chain flow before this gate.
TARGET_PIN_RULES = {"radar_puffin": "amonet", "biscuit": "amonet", "lidar": "already-converted"}
# Readback partition names behind the boot slots. Lidar's Kaeru GPT has no legacy
# `_x` stores, so only the bare names count; Radar and Biscuit accept both.
READBACK_NAMES = {
    "lidar": {"a": ("boot_a",), "b": ("boot_b",)},
}


def _readback_names(target: str | None, slot: str) -> frozenset[str]:
    pinned = READBACK_NAMES.get(target or "", {}).get(slot)
    if pinned:
        return frozenset(pinned)
    return frozenset({f"boot_{slot}_x", f"boot_{slot}"})


def fastboot_getvar(fastboot_bin: str, serial: str, name: str) -> str:
    result = _run_command([fastboot_bin, "-s", serial, "getvar", name], 20, check=False)
    match = re.search(rf"^{re.escape(name)}:\s*(.*?)\s*$", f"{result.stdout}\n{result.stderr}", re.MULTILINE)
    return match.group(1) if match else ""


def _fastboot_reboot(fastboot_bin: str, serial: str, *arguments: str) -> None:
    try:
        subprocess.run([fastboot_bin, "-s", serial, "reboot", *arguments], text=True, capture_output=True, timeout=20)
    except subprocess.TimeoutExpired:
        print("Fastboot reboot did not acknowledge; continuing.", flush=True)


def reboot_to_installed_system(fastboot_bin: str, serial: str, timeout: float) -> None:
    """Leave fastboot for the installed system without a sticky misc command.

    Amonet's BROM handoff writes the sticky ``FASTBOOT_PLEASE`` command into
    misc; Kaeru keeps honouring it, so a plain ``fastboot reboot`` lands in
    fastboot again.  Kaeru's ``reboot-bootloader`` overwrites that command
    with the one-shot ``bootonce-bootloader``, which Kaeru consumes on the next
    boot.  Only Kaeru's own fastboot commands are used: no raw misc write, and
    the BCB slot record at misc offset 0x360 is untouched.  If the device does
    not come back to fastboot, it is already booting the installed system.
    """
    print("FASTBOOT STAGE: replacing any sticky bootloader command with a one-shot request.", flush=True)
    _fastboot_reboot(fastboot_bin, serial, "bootloader")
    deadline = time.monotonic() + min(timeout, 90.0)
    time.sleep(3)
    while time.monotonic() < deadline:
        try:
            present = serial in fastboot_devices(fastboot_bin)
        except InstallerError:
            present = False
        if present:
            print("FASTBOOT STAGE: one-shot command consumed; rebooting into LibreEcho.", flush=True)
            _fastboot_reboot(fastboot_bin, serial)
            return
        time.sleep(1)
    print("FASTBOOT STAGE: device did not return to fastboot; waiting for ADB.", flush=True)


def select_amonet_payload(target: str, lk_build: str) -> dict[str, Any]:
    pin = AMONET_PINS.get(target)
    if pin is None:
        raise InstallerError(f"no pinned Amonet ZIP for target {target}")
    if not lk_build:
        raise InstallerError("LK build is unknown (lk_build_desc empty); refusing to write")
    entry = pin.get("lk_builds", {}).get(lk_build) or pin.get("default_payload")
    if entry is None:
        raise InstallerError(f"no pinned fastbrick payload for LK build {lk_build}; refusing to write")
    return {**entry, "build": lk_build}


def identify_kaeru(fastboot_bin: str, serial: str) -> str | None:
    """Return the Kaeru identity if the chain is already converted, else None.

    Stock bootloaders reject `oem kaeru-version`. A converted unit answers OKAY.
    Any other outcome (no reply, timeout, OKAY mixed with FAIL) is indeterminate
    and fails closed, because bricking a converted unit destroys its chain.
    """
    result = _run_command([fastboot_bin, "-s", serial, "oem", "kaeru-version"], 20, check=False)
    output = f"{result.stdout}\n{result.stderr}"
    # Only a deliberate bootloader refusal proves a stock chain. A bare FAIL is
    # not enough: transport errors ("command write failed", "status read
    # failed", usb_write failures) also contain FAIL and say nothing about the unit.
    if (result.returncode != 0 and "OKAY" not in output and not FASTBOOT_TRANSPORT_ERROR.search(output)
            and FASTBOOT_COMMAND_REFUSED.search(output)):
        return None
    if result.returncode == 0 and "OKAY" in output and "FAIL" not in output:
        info = re.search(r"INFO\s*(.+)", output)
        return info.group(1).strip() if info else "kaeru"
    raise InstallerError("Kaeru identity could not be determined; refusing to brick a possibly converted unit")


def plan_fastbrick(fastboot_bin: str, serial: str, target: str, amonet_zip: "str | Path | None",
                   cache_root: Path) -> tuple[str, Path] | None:
    """Return (lk_build, staged_payload) only when a fastbrick is actually needed.

    Returns None for an already-unlocked or already-Kaeru unit, which must never be
    bricked again. Every refusal happens before any device write.
    """
    if TARGET_PIN_RULES.get(target) == "already-converted":
        # No Amonet payload exists for this target, so the only safe input is a unit
        # that already runs Kaeru fastboot. Any other answer (including a stock
        # refusal) refuses; nothing is written and no boot-chain image is sent.
        kaeru = identify_kaeru(fastboot_bin, serial)
        if kaeru is None:
            raise InstallerError(
                f"{target} has no Amonet fastbrick payload; the device must already run Kaeru "
                "fastboot as this product. Nothing was written."
            )
        print(f"FASTBOOT STAGE: device already carries Kaeru ({kaeru}); no boot chain is flashed.", flush=True)
        return None
    # Same strict parse as the web installer's assessIdentity: only a recognised
    # true/false is accepted. An empty or unexpected value refuses before any write.
    unlock_raw = fastboot_getvar(fastboot_bin, serial, "unlock_status").strip().lower()
    if re.fullmatch(r"true|unlocked|yes|1", unlock_raw):
        print("FASTBOOT STAGE: bootloader already reports unlocked; brick payload not needed.", flush=True)
        return None
    if not re.fullmatch(r"false|locked|no|0", unlock_raw):
        raise InstallerError(f"unlock_status {unlock_raw or '(not reported)'!r} is not a recognised true/false value; refusing a brick write")
    kaeru = identify_kaeru(fastboot_bin, serial)
    if kaeru is not None:
        print(f"FASTBOOT STAGE: device already carries Kaeru ({kaeru}); brick payload skipped.", flush=True)
        return None
    if amonet_zip is None:
        raise InstallerError("locked device requires --amonet-zip with the pinned Amonet ZIP")
    lk_build = fastboot_getvar(fastboot_bin, serial, "lk_build_desc")
    payload = select_amonet_payload(target, lk_build)
    staged = extract_amonet_payload(Path(amonet_zip), target, payload, cache_root / "amonet" / target)
    return lk_build, staged


def confirm_post_brick_identity(fastboot_bin: str, pre_serial: str, post_serial: str, target: str,
                                override: str | None = None) -> None:
    """The device that answers after the brick must be the same serial and product.

    An explicit cross-flash override is threaded here so the product check applies the same
    rule as the rest of the post-brick path. It never stands in for an unreadable product.
    """
    if post_serial != pre_serial:
        raise InstallerError(f"fastboot serial changed from {pre_serial} to {post_serial} across the brick; refusing to continue")
    verify_fastboot_product(fastboot_bin, post_serial, target, override)


def extract_amonet_payload(archive: Path, target: str, payload: dict[str, Any], destination_dir: Path) -> Path:
    """Verify the pinned ZIP as a whole, then extract only the selected payload."""
    pin = AMONET_PINS[target]
    _safe_regular(archive)
    name = payload["payload"]
    if not name or name in {".", ".."} or "/" in name or "\\" in name:
        raise InstallerError(f"unsafe payload name in pin: {name!r}")
    if archive.stat().st_size != pin["archive_size"] or _sha256(archive) != pin["archive_sha256"]:
        raise InstallerError(f"Amonet ZIP does not match the pinned {pin['archive']}")
    member = f"amonet/bin/{name}"
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = destination_dir / name
    temporary = destination.with_name(destination.name + ".part")
    try:
        with zipfile.ZipFile(archive) as bundle:
            if sum(1 for item in bundle.infolist() if item.filename == member) != 1:
                raise InstallerError(f"pinned ZIP must contain exactly one {member}")
            try:
                info = bundle.getinfo(member)
            except KeyError as error:
                raise InstallerError(f"pinned ZIP lacks {member}") from error
            if info.is_dir() or (info.external_attr >> 16) & 0o170000 not in (0, 0o100000):
                raise InstallerError(f"{member} is not a regular file in the pinned ZIP")
            if info.file_size != payload["size"]:
                raise InstallerError(f"{member} size differs from its pin")
            with bundle.open(info) as source, temporary.open("wb") as sink:
                shutil.copyfileobj(source, sink)
        if temporary.stat().st_size != payload["size"] or _sha256(temporary) != payload["sha256"]:
            raise InstallerError(f"extracted {member} does not match its pin")
    except (InstallerError, OSError, zipfile.BadZipFile):
        temporary.unlink(missing_ok=True)
        raise
    os.replace(temporary, destination)
    return destination


BRICK_DEFAULT_TIMEOUT_SECONDS = 120


def brick_latch_path(state_root: Path, serial: str, target: str) -> Path:
    """Device-bound single-submission latch, independent of install-id.

    The per-install state file cannot stop a second brick: a new --install-id starts a
    fresh state file while the device may still be locked. This latch is keyed by the
    target and the fastboot serial, like the web installer's localStorage guard, so a
    second submission to the same unit is refused whatever install-id is used.
    """
    key = hashlib.sha256(f"{target}:{serial}".encode("utf-8")).hexdigest()
    return Path(state_root) / "brick-latches" / f"{key}.json"


def claim_brick_latch(state_root: Path, serial: str, target: str, release_tag: str, bundle_sha: str) -> None:
    """Persist the device-bound latch before the first brick byte leaves; refuse a repeat.

    Writes atomically with owner-only permissions. Nothing clears this latch automatically.
    An operator clears it only after reconciling the device, never to force a re-send.
    """
    path = brick_latch_path(state_root, serial, target)
    if path.exists():
        raise InstallerError(
            f"a brick was already submitted to this {target} unit (latch {path.name}); "
            "not re-sending. Reconcile the device with continue-one-shot first. Only after the device "
            "state is reconciled may the operator remove that latch file."
        )
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(path.parent, 0o700)
    temporary = path.with_name(path.name + ".part")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump({"release": release_tag, "bundle_sha256": bundle_sha, "target": target}, stream, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def brick_fastboot_payload(fastboot_bin: str, serial: str, payload: Path, budget: float = 0) -> str:
    """Send the pinned fastbrick payload exactly once and return "unknown".

    The 114 MB payload must transfer in full. `budget` is the whole-transfer timeout
    (the --brick-timeout value); a non-positive budget falls back to
    BRICK_DEFAULT_TIMEOUT_SECONDS. A short per-command timeout cuts the send off mid-image
    and leaves the device in locked fastboot, so no short cap is applied here.

    The return value is never proof of success: a timeout, a nonzero transport reply, or
    any other inconclusive answer is "unknown", and the caller must reconcile from device
    facts before trusting it. There is no automatic re-send. eMMC read-only and device-mismatch
    replies are terminal. A bootloader-refusal reply is not: stock LK can answer the brick
    with "restricted on locked hw" after the payload has already taken effect (issue #293),
    so it is reconciled like any other inconclusive reply. Every attempt, including partial
    output from a timeout, is appended to the log.
    """
    _safe_regular(payload)
    argv = [fastboot_bin, "-s", serial, "flash", "brick", str(payload)]
    send_timeout = float(budget) if budget and budget > 0 else float(BRICK_DEFAULT_TIMEOUT_SECONDS)
    try:
        result = subprocess.run(argv, text=True, capture_output=True, timeout=send_timeout)
    except subprocess.TimeoutExpired as expired:
        partial = _decode_partial(expired.stdout) + "\n" + _decode_partial(expired.stderr)
        _append_log(f"BRICK attempt 1 timeout; partial output:\n{partial}")
        print("FASTBOOT STAGE: brick payload timed out; device outcome unknown until reconciled.", flush=True)
        return "unknown"
    output = f"{result.stdout}\n{result.stderr}"
    _append_log(f"BRICK attempt 1 rc={result.returncode}: {output.strip()}")
    if "eMMC-RO" in output:
        raise InstallerError("eMMC is permanently read-only (hardware failure); the device was not modified")
    if "Device mismatch" in output:
        raise InstallerError("brick payload rejected with Device mismatch; target or LK build is wrong")
    if result.returncode == 0:
        raise InstallerError("brick command succeeded but the device did not leave fastboot; not continuing")
    if FASTBOOT_COMMAND_REFUSED.search(output):
        print("FASTBOOT STAGE: bootloader replied with a refusal; the payload may still have taken "
              "effect, so the outcome is unknown until reconciled.", flush=True)
        return "unknown"
    # Transport or other nonzero replies are indeterminate: reconcile, never re-send.
    print("FASTBOOT STAGE: brick reply was not conclusive; outcome unknown until reconciled.", flush=True)
    return "unknown"


def _decode_partial(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def stage_amonet_host_fastboot(archive: Path, target: str, cache_root: Path, *, machine: str | None = None) -> Path:
    """Extract the pinned host fastboot for this architecture from the pinned ZIP.

    Refuses before extraction when the archive is not the pinned ZIP, when no packaged
    binary matches this host, or when the binary's size or hash differs from its pin.
    The returned path is never executed here; the caller decides whether to use it.
    """
    pin = AMONET_PINS[target]
    _safe_regular(archive)
    if archive.stat().st_size != pin["archive_size"] or _sha256(archive) != pin["archive_sha256"]:
        raise InstallerError(f"Amonet ZIP does not match the pinned {pin['archive']}")
    machine = machine or os.uname().machine
    matches = [(name, spec) for name, spec in AMONET_HOST_TOOLS.items() if spec["machine"] == machine]
    if len(matches) != 1:
        raise InstallerError(f"no packaged fastboot for architecture {machine}; refusing to execute an incompatible tool")
    name, spec = matches[0]
    member = f"amonet/bin/{name}"
    destination_dir = cache_root / "amonet-host" / target
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = destination_dir / name
    temporary = destination.with_name(destination.name + ".part")
    try:
        with zipfile.ZipFile(archive) as bundle:
            if sum(1 for item in bundle.infolist() if item.filename == member) != 1:
                raise InstallerError(f"pinned ZIP must contain exactly one {member}")
            info = bundle.getinfo(member)
            if info.is_dir() or (info.external_attr >> 16) & 0o170000 not in (0, 0o100000):
                raise InstallerError(f"{member} is not a regular file in the pinned ZIP")
            if info.file_size != spec["size"]:
                raise InstallerError(f"{member} size does not match its pin")
            with bundle.open(info) as source, temporary.open("wb") as sink:
                shutil.copyfileobj(source, sink)
        if temporary.stat().st_size != spec["size"] or _sha256(temporary) != spec["sha256"]:
            raise InstallerError(f"extracted {member} does not match its pin")
        temporary.chmod(0o755)
    except (InstallerError, OSError, zipfile.BadZipFile, KeyError):
        temporary.unlink(missing_ok=True)
        raise
    os.replace(temporary, destination)
    return destination


def wait_for_post_brick_fastboot(fastboot_bin: str, adb_bin: str, serial: str, target: str, timeout: float,
                                 override: str | None = None) -> str:
    """Bounded handoff after a brick, requiring an unlocked and identified fastboot.

    Accepted: a responsive fastboot device with the same serial, product matching the
    target (or the explicit cross-flash override), and unlock_status true. Also accepted,
    from verified recovery only: a same-serial ADB/TWRP device whose board, recovery
    marker, and expdb Kaeru chain all verify, which may request bootloader once. A stale
    fastboot listing never starves the ADB check. Transport errors are retried within the
    deadline and never reported as identity mismatches. A readable mismatch is terminal.
    """
    deadline = time.monotonic() + timeout
    bootloader_requested = False
    while True:
        if serial in fastboot_devices_safe(fastboot_bin):
            try:
                verify_fastboot_product(fastboot_bin, serial, target, override)
                unlock = fastboot_getvar(fastboot_bin, serial, "unlock_status").strip().lower()
                if re.fullmatch(r"true|unlocked|yes|1", unlock):
                    return serial
                print("FASTBOOT STAGE: device answers but is not unlocked yet; waiting.", flush=True)
            except FastbootTransportError as error:
                print(f"FASTBOOT STAGE: transient fastboot read failure; retrying ({error}).", flush=True)
        # Checked on every pass, not only when fastboot is absent: a stale listing that
        # still shows the serial must not hide a verified recovery ADB device.
        # TWRP lists itself as `recovery`, not `device`, in `adb devices`.
        if not bootloader_requested and serial in adb_devices_safe(adb_bin, ("device", "recovery")):
            if _adb_recovery_is_verified(adb_bin, serial, target):
                print("RECOVERY STAGE: verified TWRP/ADB board, marker and expdb Kaeru chain; requesting bootloader once.", flush=True)
                _run_command([adb_bin, "-s", serial, "reboot", "bootloader"], 20, check=False)
                bootloader_requested = True
        if time.monotonic() >= deadline:
            raise InstallerError("timed out waiting for a responsive unlocked fastboot device after the brick")
        time.sleep(1)


def fastboot_devices_safe(fastboot_bin: str) -> list[str]:
    try:
        return fastboot_devices(fastboot_bin)
    except InstallerError:
        return []


def adb_devices_safe(adb_bin: str, states: tuple[str, ...] = ("device",)) -> list[str]:
    try:
        return adb_devices(adb_bin, states)
    except InstallerError:
        return []


def _adb_shell_text(adb_bin: str, serial: str, command: str) -> str:
    result = _run_command([adb_bin, "-s", serial, "shell", command], 15, check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def _parse_lk_header(block: bytes | None) -> dict[str, Any] | None:
    """Parse one expdb sub-partition header as stage1/lkloader.c does; None when not a header."""
    if block is None or len(block) != LK_HEADER_MIN:
        return None
    if struct.unpack_from("<I", block, 0)[0] != LK_MAGIC:
        return None
    return {
        "data_size": struct.unpack_from("<I", block, 4)[0],
        "name": block[8:48].split(b"\0", 1)[0],
        "ext": struct.unpack_from("<I", block, 48)[0],
    }


def _expdb_kaeru_chain_ok(read: Any) -> bool:
    """Check the LK -> Kaeru chained header identity over `read(offset, count) -> bytes | None`.

    The first sub-partition must be a non-extended LK header with a 512-byte header. The second
    header begins at round8(512 + LK data size) and must be named exactly "kaeru" with the
    extended magic. Any short or unreadable read fails closed.
    """
    lk = _parse_lk_header(read(0, LK_HEADER_MIN))
    if lk is None or lk["name"] != b"LK" or lk["ext"] == LK_EXT_MAGIC:
        return False
    offset = LK_HEADER_DEFAULT + lk["data_size"]
    offset += (-offset) % LK_ALIGNMENT
    kaeru = _parse_lk_header(read(offset, LK_HEADER_MIN))
    return kaeru is not None and kaeru["name"] == b"kaeru" and kaeru["ext"] == LK_EXT_MAGIC


def _require_lidar_pyusb(target: str | None) -> None:
    """The Lidar chain check reads expdb over USB; refuse before the brick, not in fastboot."""
    if target != "lidar" or importlib.util.find_spec("usb") is not None:
        return
    raise InstallerError(
        "HOST PREFLIGHT: pyusb is required for the Lidar expdb chain check; install "
        "python-pyusb (Arch) or python3-usb (Debian) before the brick"
    )


def _select_lidar_fastboot_device(devices: list[Any], serial: str | None) -> Any:
    """Pick the fastboot USB device bound to ``serial``; refuse an ambiguous set.

    fastboot names a device by its USB iSerialNumber, so the raw USB read must
    match that string. Falling back to the first enumerated device could read
    another attached unit.
    """
    if serial in (None, "", "auto"):
        if len(devices) != 1:
            raise InstallerError(
                f"expected exactly one Lidar fastboot USB device "
                f"{LIDAR_FASTBOOT_VID:04x}:{LIDAR_FASTBOOT_PID:04x}, found {len(devices)}; "
                "pass --fastboot-serial to select the device to read")
        return devices[0]
    matched = [device for device in devices
               if getattr(device, "serial_number", None) == serial]
    if len(matched) != 1:
        raise InstallerError(
            f"no single Lidar fastboot USB device has serial {serial!r} "
            f"({len(matched)} of {len(devices)} match); refusing to read another device")
    return matched[0]


def _read_lidar_fastboot_range(partition: str, offset: int, length: int,
                               serial: str | None = None) -> bytes:
    """Read one bounded Kaeru ``fetch:<partition>:<off>:<len>`` over USB.

    The stock fastboot client has no range argument, and expdb is 10 MiB while
    Kaeru refuses any fetch above 1 MiB, so the 16-byte prefix is asked for
    directly on the fastboot USB interface. ``serial`` is the fastboot device
    selection; the USB interface that answers must match it.
    """
    if not 0 < length <= LIDAR_FETCH_MAX:
        raise InstallerError(f"invalid fastboot fetch length: {length}")
    try:
        import usb.core
        import usb.util
    except ImportError as error:
        raise InstallerError(
            "pyusb is required for the Lidar expdb chain check; install "
            "python-pyusb (Arch) or python3-usb (Debian)"
        ) from error
    try:
        found = list(usb.core.find(find_all=True, idVendor=LIDAR_FASTBOOT_VID,
                                   idProduct=LIDAR_FASTBOOT_PID) or ())
    except usb.core.USBError as error:
        raise InstallerError(f"cannot enumerate fastboot USB devices: {error}") from error
    try:
        device = _select_lidar_fastboot_device(found, serial)
    except (usb.core.USBError, ValueError) as error:
        raise InstallerError(f"cannot read a fastboot USB serial: {error}") from error
    interface = None
    claimed = False
    data = bytearray()
    try:
        try:
            configuration = device.get_active_configuration()
        except usb.core.USBError:
            device.set_configuration()
            configuration = device.get_active_configuration()
        interface = configuration[(0, 0)]

        def bulk_endpoint(direction: int):
            return usb.util.find_descriptor(
                interface, custom_match=lambda endpoint: (
                    usb.util.endpoint_direction(endpoint.bEndpointAddress) == direction
                    and usb.util.endpoint_type(endpoint.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK))

        endpoint_out = bulk_endpoint(usb.util.ENDPOINT_OUT)
        endpoint_in = bulk_endpoint(usb.util.ENDPOINT_IN)
        if endpoint_out is None or endpoint_in is None:
            raise InstallerError("fastboot USB interface has no bulk endpoints")
        usb.util.claim_interface(device, interface.bInterfaceNumber)
        claimed = True

        def read_reply() -> bytes:
            while True:
                reply = bytes(endpoint_in.read(64, timeout=USB_READ_TIMEOUT_MS))
                if reply[:4] == b"INFO":
                    continue
                if reply[:4] == b"FAIL":
                    raise InstallerError(
                        f"usb fetch {partition} failed: "
                        f"{reply[4:].decode('ascii', 'replace')}")
                return reply

        command = f"fetch:{partition}:0x{offset:08x}:0x{length:08x}"
        endpoint_out.write(command.encode("ascii"))
        header = read_reply()
        if header[:4] != b"DATA" or len(header) != 12:
            raise InstallerError(f"usb fetch {partition}: expected DATA header, got {header!r}")
        while len(data) < length:
            chunk = endpoint_in.read(min(64 * 1024, length - len(data)),
                                     timeout=USB_READ_TIMEOUT_MS)
            if not chunk:
                raise InstallerError(
                    f"usb fetch {partition}: stream ended at {len(data)} of {length} bytes")
            data += bytes(chunk)
        if read_reply()[:4] != b"OKAY":
            raise InstallerError(f"usb fetch {partition}: expected OKAY")
    except usb.core.USBError as error:
        raise InstallerError(f"usb fetch {partition} failed: {error}") from error
    finally:
        if claimed and interface is not None:
            usb.util.release_interface(device, interface.bInterfaceNumber)
        usb.util.dispose_resources(device)
    return bytes(data)


def _require_chain_file(path: Path, label: str) -> None:
    _safe_regular(path)
    if path.stat().st_size <= 0:
        raise InstallerError(f"Lidar chain {label} is empty: {path}")


def validate_lidar_chain_tools(chain_dir: Path | str) -> Path:
    """Check the BROM tools before the backup reads the unit.

    The chain images cannot exist yet on the build route: they are patched from
    the backup's donors. The writer and BROM tool are independent of those.
    """
    chain_dir = Path(chain_dir)
    if not chain_dir.is_dir():
        raise InstallerError(f"Lidar chain directory is missing: {chain_dir}")
    _require_chain_file(chain_dir / "modules" / "lidar_chain.py", "modules/lidar_chain.py")
    # The pre-write backup and drill read and rewrite the boot-chain areas
    # through this tool, so it is part of the chain directory contract too.
    _require_chain_file(chain_dir / "modules" / "lidar_brom.py", "modules/lidar_brom.py")
    _require_chain_file(
        chain_dir / "brom-payload" / "build" / "mt8167" / "payload.bin",
        "brom-payload/build/mt8167/payload.bin")
    return chain_dir


def validate_lidar_chain(chain_dir: Path | str) -> Path:
    """Check the chain directory before the BROM flow starts.

    The three images must be non-empty regular files, the preloader must be the
    pinned 2019 build, and the amonet writers (chain and BROM backup), their
    BROM payload must be present, so a missing input fails before the first
    device write.
    """
    chain_dir = validate_lidar_chain_tools(chain_dir)
    for name in LIDAR_CHAIN_FILES:
        _require_chain_file(chain_dir / name, name)
    digest = _sha256(chain_dir / "preloader.img")
    if digest != LIDAR_PRELOADER_SHA256:
        raise InstallerError(
            "Lidar preloader.img sha256 {} is not the pinned 2019 build {}".format(
                digest, LIDAR_PRELOADER_SHA256))
    return chain_dir


def lidar_brom_present() -> bool:
    """True when the MT8167 BROM download interface is on USB."""
    try:
        import usb.core
    except ImportError as error:
        raise InstallerError(
            "pyusb is required to detect the MT8167 BROM; install python-pyusb (Arch) "
            "or python3-usb (Debian)"
        ) from error
    found = list(usb.core.find(find_all=True, idVendor=LIDAR_BROM_VID,
                               idProduct=LIDAR_BROM_PID) or ())
    return bool(found)


def lidar_bootchain_required(fastboot_bin: str, fastboot_serial: str) -> bool:
    """Whether this Lidar unit still needs the stock boot-chain preparation.

    A BROM interface means a stock unit. A fastboot device is asked for its
    Kaeru identity: a stock bootloader refuses the command, a converted unit
    answers OKAY. Ambiguous or unreadable identities fail closed in
    ``identify_kaeru`` rather than guessing.
    """
    devices = fastboot_devices(fastboot_bin)
    if not devices:
        return lidar_brom_present()
    serial = select_fastboot_serial(fastboot_bin, fastboot_serial)
    return identify_kaeru(fastboot_bin, serial) is None


# --- Lidar boot-chain backup and restore drill -------------------------------
# The gate order is identify, back up, prove a restore, confirm the stock boot,
# then write. The backup's file names and manifest schema keep the stock lk_a
# and tee1 usable as the donors the chain build patches.
LIDAR_FLASH_BYTES = 0x1C8000000
LIDAR_BOOT_AREA_BYTES = 0x200000
LIDAR_SECTOR_BYTES = 512
LIDAR_BACKUP_SET = (
    ("boot0", LIDAR_BOOT_AREA_BYTES),
    ("boot1", LIDAR_BOOT_AREA_BYTES),
    ("gpt", 0x16000),
    ("gpt_backup", 0x4200),
    ("lk_a", 0x100000),
    ("tee1", 0x500000),
    ("expdb", 0xA00000),
)
# boot0's sector 0 is rewritten last; the drill verifies boot1 and never writes it.
LIDAR_DRILL_ORDER = ("gpt", "gpt_backup", "expdb", "tee1", "boot0")
# Only lidar-restore may write boot1, from this unit's own verified backup.
LIDAR_CONDITIONAL_WRITE = frozenset({"boot1"})
LIDAR_BACKUP_MANIFEST = "backup-manifest.json"
LIDAR_DRILL_REPORT = "drill-report.json"
LIDAR_STOCK_BOOT_REPORT = "stock-boot-report.json"
LIDAR_BACKUP_SCHEMA = "libreecho-lidar-lab-backup-v1"
LIDAR_DRILL_SCHEMA = "libreecho-lidar-drill-v1"
LIDAR_STOCK_BOOT_SCHEMA = "libreecho-lidar-stock-boot-v1"
LIDAR_STOCK_BOOT_TOKEN = "stock-boot-ok"
# A unit that already runs Kaeru carries this expdb header; the backup and the
# drill both refuse to touch expdb then.
LIDAR_KAERU_EXPDB_MAGIC = b"\x88\x16\x88\x58"


def lidar_require_reviewed_donors(records: dict[str, dict[str, Any]]) -> None:
    """Refuse a stock lk_a or tee1 that is not a reviewed donor build.

    Kaeru and Koboreru are patched from these two areas, so a different LK or
    TEE revision changes the bytes the chain depends on. The digests come from
    the unit's own backup; the allowlist is the reviewed stock set.
    """
    unknown = [f"{area} {records[area]['sha256']}"
               for area in LIDAR_DONOR_AREAS
               if area in records
               and records[area]["sha256"] not in LIDAR_DONORS[area]]
    if unknown:
        raise InstallerError(
            "stock boot-chain donor is not a reviewed build: " + ", ".join(unknown)
            + ". Refusing to build or write a chain from unknown firmware. "
            "To have a new firmware version reviewed, open an issue at "
            f"{LIDAR_DONOR_REPORT} with the firmware version and these sha256 "
            "digests; never attach the dump, a path or a serial number.")


def _lidar_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def _lidar_write_json(path: Path, value: Any) -> None:
    _lidar_write_bytes(path, (json.dumps(value, indent=2, sort_keys=True) + "\n").encode())


def default_lidar_backup_dir(state_root: Path | str, install_id: str) -> Path:
    """Host-side backup directory for this install ID; never inside the checkout."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", install_id):
        raise InstallerError("unsafe install id")
    return Path(state_root) / "lidar-backup" / install_id


def require_backup_outside_checkout(path: Path | str) -> Path:
    """Refuse a backup path a commit could pick up; the images embed Amazon bytes."""
    resolved = Path(path).expanduser().resolve()
    probe = resolved
    while not probe.is_dir() and probe != probe.parent:
        probe = probe.parent
    try:
        proc = subprocess.run(["git", "-C", str(probe), "rev-parse", "--show-toplevel"],
                              capture_output=True, text=True)
    except OSError:
        return resolved
    if proc.returncode != 0:
        return resolved
    root = Path(proc.stdout.strip()).resolve()
    if resolved == root or root in resolved.parents:
        raise InstallerError(
            f"{resolved} is inside the git checkout {root}; the Lidar backup holds "
            "Amazon boot-chain bytes, so pass a directory outside it"
        )
    return resolved


def _lidar_brom_argv(chain_dir: Path | str, *arguments: str) -> list[str]:
    return ["python3", str(Path(chain_dir) / "modules" / "lidar_brom.py"), *arguments]


def lidar_brom_identity(chain_dir: Path | str, *, timeout: float = 120) -> dict[str, Any]:
    """The BROM identity, refused unless it is the reviewed Lidar geometry."""
    require_host_commands("python3")
    result = _run_command(_lidar_brom_argv(chain_dir, "identity"), timeout)
    try:
        value = json.loads(result.stdout)
        hwcode = int(value["hwcode"], 0)
        flash_bytes = int(value["user_bytes"])
        boot_area_bytes = int(value["boot1_bytes"])
        sector_bytes = int(value["sector_bytes"])
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
        excerpt = " | ".join((result.stdout + result.stderr).strip().splitlines()[-3:])
        raise InstallerError(
            f"lidar_brom.py identity output is not the documented JSON ({error}): {excerpt}"
        ) from error
    if hwcode != 0x8167:
        raise InstallerError(f"BROM reports hwcode 0x{hwcode:x}, expected 0x8167; not a Lidar")
    if flash_bytes != LIDAR_FLASH_BYTES:
        raise InstallerError(
            f"eMMC user area is {flash_bytes} bytes, expected {LIDAR_FLASH_BYTES}")
    if boot_area_bytes != LIDAR_BOOT_AREA_BYTES:
        raise InstallerError(
            f"eMMC boot area is {boot_area_bytes} bytes, expected {LIDAR_BOOT_AREA_BYTES}")
    if sector_bytes != LIDAR_SECTOR_BYTES:
        raise InstallerError("eMMC logical sector size is not 512")
    return {"hwcode": hwcode, "flash_bytes": flash_bytes,
            "boot_area_bytes": boot_area_bytes, "sector_bytes": sector_bytes}


def lidar_brom_read(chain_dir: Path | str, name: str, size: int, *, timeout: float = 1200) -> bytes:
    """Read one whole boot-chain area through the chain directory's BROM tool."""
    with tempfile.TemporaryDirectory(prefix="libreecho-lidar-") as temporary:
        target = Path(temporary) / "read.bin"
        _run_command(_lidar_brom_argv(chain_dir, "read", "--area", name, "--output", str(target)),
                     timeout)
        try:
            data = target.read_bytes()
        except OSError as error:
            raise InstallerError(f"lidar_brom.py produced no read for {name}: {error}") from error
    if len(data) != size:
        raise InstallerError(f"read from {name!r}: wanted exactly {size} bytes, got {len(data)}")
    return data


def lidar_brom_write(chain_dir: Path | str, name: str, offset: int, data: bytes,
                     *, timeout: float = 1200, restore: bool = False) -> None:
    """Write one aligned slice back through the BROM tool, which readback-verifies.

    boot1 (eMMC boot area 2) is device-unique and only a stock restore may write
    it, from this unit's verified backup.
    """
    if name in LIDAR_CONDITIONAL_WRITE and not restore:
        raise InstallerError(f"{name} (eMMC boot area 2) is written only by lidar-restore")
    if not data or len(data) % LIDAR_SECTOR_BYTES or offset % LIDAR_SECTOR_BYTES:
        raise InstallerError(f"{name}: the write is not 512-byte aligned")
    with tempfile.TemporaryDirectory(prefix="libreecho-lidar-") as temporary:
        source = Path(temporary) / "write.bin"
        source.write_bytes(data)
        _run_command(_lidar_brom_argv(
            chain_dir, "write", "--area", name, "--offset", hex(offset),
            "--input", str(source), "--approve-write"), timeout)


def _lidar_refuse_kaeru_expdb(name: str, data: bytes | None) -> None:
    if name == "expdb" and data is not None and data.startswith(LIDAR_KAERU_EXPDB_MAGIC):
        raise InstallerError(
            "expdb starts with the Kaeru magic; this unit already runs Kaeru, "
            "so neither backup nor drill may touch expdb")


def _lidar_gpt_disk_guid(gpt: bytes) -> str:
    """Return the GPT disk identifier that names this unit's eMMC.

    It sits in the user area, outside both boot areas, so it survives a chain
    write and the zeroed area 2 that a full BOOT0 replacement leaves behind.
    boot1 itself cannot prove the unit because restoring it is the point.
    """
    if len(gpt) < 92 or gpt[:8] != b"EFI PART":
        raise InstallerError("the GPT area has no EFI PART header; the unit identity is unreadable")
    header_size = struct.unpack_from("<I", gpt, 12)[0]
    if header_size < 92 or header_size > len(gpt):
        raise InstallerError("the GPT header size is invalid; the unit identity is unreadable")
    return gpt[56:72].hex()


def _lidar_backup_record(value: Any, area: str, size: int) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"file", "size", "sha256"}:
        raise InstallerError(f"manifest: {area} must name file, size and sha256")
    if value["size"] != size:
        raise InstallerError(
            f"manifest: {area} size {value['size']} does not match the backup set size {size}")
    name = value["file"]
    if (not isinstance(name, str) or not name or len(name) > 200
            or "/" in name or "\\" in name or name.startswith(".")):
        raise InstallerError(f"manifest: refusing unsafe file name {name!r}")
    if not isinstance(value["sha256"], str) or not SHA256.fullmatch(value["sha256"]):
        raise InstallerError("manifest: expected a lowercase hex64 sha256")
    return {"file": name, "size": size, "sha256": value["sha256"]}


def lidar_verify_backup(backup_dir: Path | str, manifest_path: Path | str) -> dict[str, dict[str, Any]]:
    """Check presence, exact size and sha256 of every file the manifest pins."""
    manifest_path = Path(manifest_path)
    try:
        value = json.loads(manifest_path.read_text(encoding="utf-8"))
    except OSError as error:
        raise InstallerError(f"backup manifest is missing or unreadable: {manifest_path}") from error
    except json.JSONDecodeError as error:
        raise InstallerError(f"manifest {manifest_path} is not JSON: {error}") from error
    if not isinstance(value, dict) or set(value) != {"schema", "device", "unit", "files"}:
        raise InstallerError("manifest: expected exactly schema, device, unit and files")
    if value["schema"] != LIDAR_BACKUP_SCHEMA:
        raise InstallerError(f"manifest: schema must be {LIDAR_BACKUP_SCHEMA!r}")
    device = value["device"]
    if not isinstance(device, dict) or set(device) != {
            "hwcode", "flash_bytes", "boot_area_bytes"}:
        raise InstallerError("manifest: device must name hwcode, flash_bytes and boot_area_bytes")
    if (device["hwcode"] != "0x8167" or device["flash_bytes"] != LIDAR_FLASH_BYTES
            or device["boot_area_bytes"] != LIDAR_BOOT_AREA_BYTES):
        raise InstallerError("manifest: device geometry is not the Lidar geometry")
    unit = value["unit"]
    if (not isinstance(unit, dict) or set(unit) != {"gpt_disk_guid"}
            or not isinstance(unit["gpt_disk_guid"], str)
            or not re.fullmatch(r"[0-9a-f]{32}", unit["gpt_disk_guid"])):
        raise InstallerError("manifest: unit must name the 16-byte gpt_disk_guid")
    files = value["files"]
    if not isinstance(files, dict):
        raise InstallerError("manifest: files must be an object")
    expected = {name for name, _size in LIDAR_BACKUP_SET}
    if set(files) != expected:
        raise InstallerError(
            "manifest: backup entries differ from the Lidar set: "
            + ", ".join(sorted(set(files) ^ expected)))
    parsed = {name: _lidar_backup_record(files[name], name, size)
              for name, size in LIDAR_BACKUP_SET}
    findings: list[str] = []
    for area, record in parsed.items():
        path = Path(backup_dir) / record["file"]
        try:
            stat = path.stat()
        except OSError:
            findings.append(f"{area}: {record['file']} is not present")
            continue
        if not path.is_file() or path.is_symlink():
            findings.append(f"{area}: {record['file']} is not a regular file")
        elif stat.st_size != record["size"]:
            findings.append(f"{area}: {record['file']} is {stat.st_size} bytes, "
                            f"expected {record['size']}")
        elif _sha256(path) != record["sha256"]:
            findings.append(f"{area}: {record['file']} is {_sha256(path)}, "
                            f"manifest pins {record['sha256']}")
    if findings:
        raise InstallerError("backup set is not usable: " + "; ".join(findings))
    gpt_guid = _lidar_gpt_disk_guid(
        (Path(backup_dir) / parsed["gpt"]["file"]).read_bytes())
    if gpt_guid != unit["gpt_disk_guid"]:
        raise InstallerError(
            "manifest: gpt file holds a different disk identifier than unit.gpt_disk_guid")
    lidar_require_reviewed_donors(parsed)
    return parsed


def lidar_verified_preloader_file(path: Path | str) -> Path:
    """Check an owner-supplied 2019 preloader against the pinned digest before use.

    Only the digest is logged, never the path. Any other file is refused.
    """
    path = Path(path)
    _safe_regular(path)
    digest = _sha256(path)
    if digest != LIDAR_PRELOADER_SHA256:
        raise InstallerError(
            f"--lidar-preloader sha256:{digest} is not the pinned 2019 build "
            f"{LIDAR_PRELOADER_SHA256}; nothing was written")
    print(f"PRELOADER: supplied 2019 preloader verified, sha256:{digest}.", flush=True)
    return path


def lidar_select_preloader(backup_dir: Path | str,
                           records: dict[str, dict[str, Any]],
                           supplied: Path | str | None = None) -> Path:
    """Return the verified 2019 preloader to write over boot area 1.

    The unit's own BOOT0 is used when it is the pinned build. Only otherwise is
    the owner-supplied file (``--lidar-preloader``) used, and it must match the
    pinned digest. Both boot areas must already be in the verified backup, so
    the full backup exists before anything is written. Any other generation is
    unsupported, and converting a 2023-preloader unit can brick against RPMB
    anti-rollback, so say so before the drill's first write.
    """
    for area in ("boot0", "boot1"):
        if area not in records:
            raise InstallerError(
                f"the verified backup has no {area} entry; a full backup of both boot "
                "areas is required before any chain write")
    boot0 = Path(backup_dir) / records["boot0"]["file"]
    digest = _sha256(boot0)
    if digest == LIDAR_PRELOADER_SHA256:
        return boot0
    if supplied is None:
        raise InstallerError(
            f"this unit's BOOT0 preloader is sha256:{digest}, not the pinned 2019 "
            f"build {LIDAR_PRELOADER_SHA256}. Supply your own copy of that build with "
            "--lidar-preloader PATH; nothing was written")
    print(
        "PRELOADER WARNING: this unit does not hold the pinned 2019 preloader; it may "
        "carry the newer 2023 build, which enforces RPMB anti-rollback. Writing the "
        "2019 preloader over it can brick the unit if the RPMB counter is newer. The "
        "full backup of both boot areas has been verified; continuing because "
        "--lidar-preloader was supplied.", flush=True)
    return lidar_verified_preloader_file(supplied)


def lidar_backup(chain_dir: Path | str, backup_dir: Path | str, *, timeout: float = 1200) -> Path:
    """Read every boot-chain area twice, pin it in a manifest, and verify it.

    A manifest already in the directory is never overwritten; the caller
    verifies and reuses it instead. A second read of every area must hash to
    the first, so a flaky BROM read refuses the run before anything is written.
    """
    backup_dir = Path(backup_dir)
    manifest_path = backup_dir / LIDAR_BACKUP_MANIFEST
    if manifest_path.exists():
        raise InstallerError(f"{manifest_path} already exists; a backup is never overwritten")
    if backup_dir.exists() and any(backup_dir.iterdir()):
        raise InstallerError(f"{backup_dir} is not empty; use a new backup directory")
    identity = lidar_brom_identity(chain_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    records: dict[str, dict[str, Any]] = {}
    for area, size in LIDAR_BACKUP_SET:
        path = backup_dir / f"{area}.bin"
        first = lidar_brom_read(chain_dir, area, size, timeout=timeout)
        _lidar_refuse_kaeru_expdb(area, first)
        _lidar_write_bytes(path, first)
        second = lidar_brom_read(chain_dir, area, size, timeout=timeout)
        if hashlib.sha256(first).digest() != hashlib.sha256(second).digest():
            raise InstallerError(
                f"{area}: a fresh second readback does not hash to the first read; "
                "the backup is not trustworthy")
        records[area] = {"file": path.name, "size": size,
                         "sha256": hashlib.sha256(first).hexdigest()}
        print(f"BACKUP STAGE: {area} {size} bytes sha256:"
              f"{records[area]['sha256']}", flush=True)
    lidar_require_reviewed_donors(records)
    manifest = {
        "schema": LIDAR_BACKUP_SCHEMA,
        "device": {"hwcode": "0x8167", "flash_bytes": identity["flash_bytes"],
                   "boot_area_bytes": identity["boot_area_bytes"]},
        "unit": {"gpt_disk_guid": _lidar_gpt_disk_guid(
            (backup_dir / records["gpt"]["file"]).read_bytes())},
        "files": records,
    }
    _lidar_write_json(manifest_path, manifest)
    lidar_verify_backup(backup_dir, manifest_path)
    print(f"BACKUP STAGE: manifest verified at {manifest_path}. Keep this directory safe: "
          "it holds this unit's own stock boot chain.", flush=True)
    return manifest_path


def lidar_drill(chain_dir: Path | str, backup_dir: Path | str, manifest_path: Path | str,
                report_path: Path | str, *, timeout: float = 1200) -> Path:
    """Prove a restore: rewrite every backed-up area with its own bytes, then read back.

    boot1 is read and compared but never written. Any mismatch refuses the run
    before the chain write, so the backup is known to be restorable first.
    """
    backup_dir = Path(backup_dir)
    manifest_path = Path(manifest_path)
    report_path = Path(report_path)
    files = lidar_verify_backup(backup_dir, manifest_path)
    contents = {name: (backup_dir / record["file"]).read_bytes()
                for name, record in files.items()}
    _lidar_refuse_kaeru_expdb("expdb", contents["expdb"])
    sizes = dict(LIDAR_BACKUP_SET)
    boot1 = lidar_brom_read(chain_dir, "boot1", sizes["boot1"], timeout=timeout)
    if boot1 != contents["boot1"]:
        raise InstallerError("drill boot1 (never written): readback does not match the backup")
    for name in LIDAR_DRILL_ORDER:
        expected = contents[name]
        size = sizes[name]
        actual = lidar_brom_read(chain_dir, name, size, timeout=timeout)
        if actual != expected:
            raise InstallerError(f"drill pre-check {name}: readback does not match the backup")
        if name == "boot0":
            lidar_brom_write(chain_dir, "boot0", LIDAR_SECTOR_BYTES,
                             expected[LIDAR_SECTOR_BYTES:], timeout=timeout)
            actual = lidar_brom_read(chain_dir, "boot0", size, timeout=timeout)
            if actual[LIDAR_SECTOR_BYTES:] != expected[LIDAR_SECTOR_BYTES:]:
                raise InstallerError("drill boot0 body: readback does not match the backup")
            lidar_brom_write(chain_dir, "boot0", 0, expected[:LIDAR_SECTOR_BYTES],
                             timeout=timeout)
            actual = lidar_brom_read(chain_dir, "boot0", size, timeout=timeout)
        else:
            lidar_brom_write(chain_dir, name, 0, expected, timeout=timeout)
            actual = lidar_brom_read(chain_dir, name, size, timeout=timeout)
        if actual != expected:
            raise InstallerError(f"drill {name}: readback does not match the backup")
        print(f"DRILL STAGE: {name} rewritten with its own bytes and read back.", flush=True)
    boot1 = lidar_brom_read(chain_dir, "boot1", sizes["boot1"], timeout=timeout)
    if boot1 != contents["boot1"]:
        raise InstallerError("drill boot1 (never written): the drill changed it")
    report = {
        "schema": LIDAR_DRILL_SCHEMA,
        "ok": True,
        "manifest_sha256": _sha256(manifest_path),
        "areas": list(LIDAR_DRILL_ORDER),
        "boot1": "verified-unchanged",
    }
    _lidar_write_json(report_path, report)
    print(f"DRILL STAGE: restore drill passed; report at {report_path}.", flush=True)
    return report_path


def lidar_stock_boot_gate(report_path: Path | str, *, prompt=input) -> None:
    """Require the operator to confirm the unit still boots stock after the drill."""
    print("STOCK-BOOT CHECK:", flush=True)
    print("  1. Unplug USB and remove the unit's power.", flush=True)
    print("  2. Apply power without USB and watch for a normal stock startup.", flush=True)
    print("  3. Remove power, then hold the Action button and apply power "
          "to re-enter BROM.", flush=True)
    try:
        answer = prompt(f"Type {LIDAR_STOCK_BOOT_TOKEN!r} after the stock unit started "
                        "normally: ").strip()
    except EOFError as error:
        raise InstallerError(
            "the stock-boot check needs an interactive terminal; no chain write is "
            "authorized without it") from error
    if answer != LIDAR_STOCK_BOOT_TOKEN:
        raise InstallerError("stock boot was not confirmed; no chain write is authorized")
    _lidar_write_json(Path(report_path), {
        "schema": LIDAR_STOCK_BOOT_SCHEMA, "ok": True,
        "confirmed_at": time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()),
    })


def lidar_backup_and_drill(chain_dir: Path | str, backup_dir: Path | str, *,
                           prompt=input, timeout: float = 1200,
                           preloader: Path | str | None = None) -> Path:
    """Identify, back up (or verify an existing backup), drill, then require a stock boot.

    The installer runs the sequence itself so the one-step install cannot skip
    the backup.
    """
    backup_dir = require_backup_outside_checkout(backup_dir)
    print("BACKUP STAGE: put the unit into MT8167 BROM download mode "
          "(hold the Action button and apply power), then keep it connected.", flush=True)
    if sys.stdin.isatty():
        input("Press Enter once the unit is in BROM... ")
    manifest_path = backup_dir / LIDAR_BACKUP_MANIFEST
    if manifest_path.exists():
        print(f"BACKUP STAGE: reusing the backup at {backup_dir}.", flush=True)
    else:
        lidar_brom_identity(chain_dir)
        manifest_path = lidar_backup(chain_dir, backup_dir, timeout=timeout)
    records = lidar_verify_backup(backup_dir, manifest_path)
    lidar_select_preloader(backup_dir, records, preloader)
    print(f"BACKUP STAGE: backup verified at {backup_dir}.", flush=True)
    lidar_drill(chain_dir, backup_dir, manifest_path, backup_dir / LIDAR_DRILL_REPORT,
                timeout=timeout)
    lidar_stock_boot_gate(backup_dir / LIDAR_STOCK_BOOT_REPORT, prompt=prompt)
    return manifest_path


LIDAR_RESTORE_TOKEN = "restore-stock-boot-chain"
# The restore writes these areas in this order, boot0's sector 0 last, as the
# drill does. Boot area 2 (boot1) is written only from this unit's own backup:
# the GPT disk identifier matches the one recorded at backup time, and the
# backup's boot1 file matches its manifest digest.
LIDAR_RESTORE_ORDER = ("gpt", "gpt_backup", "expdb", "tee1", "boot1", "boot0")


def lidar_restore_stock(chain_dir: Path | str, backup_dir: Path | str, *,
                        prompt=input, timeout: float = 1200) -> None:
    """Write the verified stock backup back over GPT, expdb, tee1, BOOT0 and BOOT1.

    The backup manifest and every area's hash are checked first, and the
    operator must type LIDAR_RESTORE_TOKEN before the first write. The unit is
    matched to the backup by the GPT disk identifier recorded at backup time;
    boot1's own current bytes are not the identity, because restoring them is
    the point. Each area is read back and compared after it is written.
    """
    backup_dir = require_backup_outside_checkout(backup_dir)
    chain_dir = validate_lidar_chain_tools(chain_dir)
    manifest_path = backup_dir / LIDAR_BACKUP_MANIFEST
    records = lidar_verify_backup(backup_dir, manifest_path)
    unit = json.loads(manifest_path.read_text(encoding="utf-8"))["unit"]
    sizes = dict(LIDAR_BACKUP_SET)
    contents = {name: (backup_dir / records[name]["file"]).read_bytes()
                for name in LIDAR_RESTORE_ORDER}
    _lidar_refuse_kaeru_expdb("expdb", contents["expdb"])
    if hashlib.sha256(contents["boot1"]).hexdigest() != records["boot1"]["sha256"]:
        raise InstallerError(
            "restore boot1: the backup file does not match its manifest digest; "
            "nothing was written")
    print("RESTORE STAGE: put the unit into MT8167 BROM download mode "
          "(hold the Action button and apply power), then keep it connected.", flush=True)
    if sys.stdin.isatty():
        input("Press Enter once the unit is in BROM... ")
    lidar_brom_identity(chain_dir)
    # GPT sits outside both boot areas, so it survives a chain write and a
    # zeroed area 2. Comparing it, not boot1's current bytes, proves the unit.
    current_gpt = lidar_brom_read(chain_dir, "gpt", sizes["gpt"], timeout=timeout)
    if _lidar_gpt_disk_guid(current_gpt) != unit["gpt_disk_guid"]:
        raise InstallerError(
            "restore: this unit's GPT disk identifier does not match the backup; "
            "the backup is from a different unit. Nothing was written")
    try:
        answer = prompt(f"Type {LIDAR_RESTORE_TOKEN!r} to write the stock backup back over "
                        "GPT, expdb, tee1, BOOT0 area 1 and BOOT1 area 2: ").strip()
    except EOFError as error:
        raise InstallerError(
            "the restore needs an interactive terminal; nothing was written") from error
    if answer != LIDAR_RESTORE_TOKEN:
        raise InstallerError("restore was not confirmed; nothing was written")
    for name in LIDAR_RESTORE_ORDER:
        data = contents[name]
        if name == "boot0":
            lidar_brom_write(chain_dir, "boot0", LIDAR_SECTOR_BYTES,
                             data[LIDAR_SECTOR_BYTES:], timeout=timeout)
            body = lidar_brom_read(chain_dir, "boot0", sizes["boot0"], timeout=timeout)
            if body[LIDAR_SECTOR_BYTES:] != data[LIDAR_SECTOR_BYTES:]:
                raise InstallerError(
                    "restore boot0 body: readback does not match the backup; the chain is incomplete")
            lidar_brom_write(chain_dir, "boot0", 0, data[:LIDAR_SECTOR_BYTES], timeout=timeout)
        else:
            lidar_brom_write(chain_dir, name, 0, data, timeout=timeout,
                             restore=name == "boot1")
        actual = lidar_brom_read(chain_dir, name, sizes[name], timeout=timeout)
        if actual != data:
            raise InstallerError(
                f"restore {name}: readback does not match the backup; the chain is incomplete")
        print(f"RESTORE STAGE: {name} written and read back.", flush=True)
    _append_log("RESTORE: stock backup written and read back (GPT, expdb, tee1, BOOT0 area 1, BOOT1 area 2).")


def lidar_restore_action(state_root: Path | str, install_id: str,
                         lidar_backup_dir: Path | str | None) -> dict[str, str]:
    """The lidar-restore action: the chain directory and backup of this install ID."""
    backup_root = (Path(lidar_backup_dir) if lidar_backup_dir is not None
                   else default_lidar_backup_dir(state_root, install_id))
    lidar_restore_stock(default_lidar_chain_dir(state_root, install_id), backup_root)
    return {"phase": "LIDAR_RESTORED"}


def default_lidar_chain_dir(state_root: Path | str, install_id: str) -> Path:
    """Host-side chain directory for this install ID; never inside the checkout."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", install_id):
        raise InstallerError("unsafe install id")
    return Path(state_root) / "lidar-chain" / install_id


def require_lidar_chain_toolchain() -> None:
    """Refuse before cloning anything when the chain build's host tools are absent."""
    missing = [name for name in LIDAR_CHAIN_HOST_TOOLS if shutil.which(name) is None]
    if not missing:
        return
    raise InstallerError(
        "HOST PREFLIGHT: building the Lidar chain needs the Arm GNU Toolchain "
        "15.2.Rel1 (x86_64) with both the arm-none-linux-gnueabihf- and "
        "arm-none-eabi- programs on PATH, plus git, make and python3 with venv "
        "and pip. Missing: " + ", ".join(missing)
        + ". Add the toolchain to PATH and rerun.")


def _fetch_lidar_source(name: str, destination: Path, *, timeout: float = 600) -> Path:
    """Fetch one pinned chain source and check that HEAD is the pinned commit."""
    spec = LIDAR_CHAIN_SOURCES[name]
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    _run_command(["git", "init", "--quiet", str(destination)], 60)
    _run_command(["git", "-C", str(destination), "remote", "add", "origin", spec["url"]], 60)
    shallow = _run_command(
        ["git", "-C", str(destination), "fetch", "--quiet", "--depth", "1", "origin",
         spec["commit"]], timeout, check=False)
    if shallow.returncode != 0:
        # Not every server serves an arbitrary commit shallowly; fetch the refs.
        _run_command(["git", "-C", str(destination), "fetch", "--quiet", "origin"], timeout)
    _run_command(["git", "-C", str(destination), "checkout", "--quiet", "--detach",
                  spec["commit"]], 60)
    head = _run_command(["git", "-C", str(destination), "rev-parse", "HEAD"],
                        60).stdout.strip()
    if head != spec["commit"]:
        raise InstallerError(
            f"pinned {name} source checked out {head}, expected {spec['commit']}")
    return destination


def lidar_chain_venv(build_root: Path, *, timeout: float = 1200) -> Path:
    """A private venv with Kaeru's and Koboreru's pinned Python packages."""
    venv = build_root / "venv"
    reqs_text = "\n".join(LIDAR_CHAIN_REQUIREMENTS) + "\n"
    wanted = reqs_text + f"# liblk={LIDAR_CHAIN_SOURCES['liblk']['commit']}\n"
    receipt = venv / "libreecho-requirements.txt"
    if ((venv / "bin" / "python").is_file() and receipt.is_file()
            and receipt.read_text(encoding="utf-8") == wanted):
        return venv
    if venv.exists():
        shutil.rmtree(venv)
    try:
        _run_command([sys.executable, "-m", "venv", str(venv)], 300)
    except InstallerError as error:
        raise InstallerError(
            "HOST PREFLIGHT: python3 cannot create a virtualenv for the Lidar "
            "chain helpers; install python3-venv and pip") from error
    requirements = build_root / "requirements.txt"
    requirements.write_text(reqs_text, encoding="utf-8")
    _run_command([str(venv / "bin" / "python"), "-m", "pip", "install",
                  "--disable-pip-version-check", "--require-hashes", "--no-deps",
                  "--requirement", str(requirements)], timeout)
    liblk_src = _fetch_lidar_source("liblk", build_root / "liblk", timeout=timeout)
    purelib = _run_command(
        [str(venv / "bin" / "python"), "-c",
         "import sysconfig; print(sysconfig.get_path('purelib'))"],
        60).stdout.strip()
    if not purelib:
        raise InstallerError("HOST PREFLIGHT: cannot locate purelib in Lidar chain venv")
    dest_pkg = Path(purelib) / "liblk"
    if dest_pkg.exists():
        shutil.rmtree(dest_pkg)
    dest_pkg.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(liblk_src / "liblk", dest_pkg)
    receipt.write_text(wanted, encoding="utf-8")
    return venv


def lidar_prepare_chain_tools(chain_dir: Path | str, *, timeout: float = 1800) -> Path:
    """Fetch the pinned amonet tree and build the BROM tools before the backup.

    The backup reads the unit through ``modules/lidar_brom.py``, so these tools
    must exist before the donors are available. The Kaeru and Koboreru images
    are built later, from those donors.
    """
    require_lidar_chain_toolchain()
    chain_dir = require_backup_outside_checkout(chain_dir)
    build_root = chain_dir / "build"
    if build_root.exists():
        shutil.rmtree(build_root)
    build_root.mkdir(parents=True)
    amonet = _fetch_lidar_source("amonet", build_root / "amonet", timeout=timeout)
    _run_command(["git", "-C", str(amonet), "submodule", "update", "--init",
                  "--depth", "1", "idmetool"], timeout)
    _run_command(["make", "-C", str(amonet / "brom-payload"), "SOC=mt8167"],
                 timeout, env=dict(os.environ))
    modules = chain_dir / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    for source in sorted((amonet / "modules").glob("*.py")):
        shutil.copyfile(source, modules / source.name)
    writer = amonet / "bootrom-step.sh"
    if not writer.is_file():
        raise InstallerError(f"pinned amonet tree has no {writer.name}")
    shutil.copyfile(writer, chain_dir / writer.name)
    built = amonet / "brom-payload" / "build" / "mt8167"
    destination = chain_dir / "brom-payload" / "build" / "mt8167"
    destination.mkdir(parents=True, exist_ok=True)
    for name in LIDAR_BROM_PAYLOAD_FILES:
        source = built / name
        if not source.is_file():
            raise InstallerError(
                f"amonet payload build produced no {name}; the pinned tree or the "
                "arm-none-eabi toolchain is incomplete")
        shutil.copyfile(source, destination / name)
    print(f"CHAIN BUILD: amonet BROM tools staged from pinned commit "
          f"{LIDAR_CHAIN_SOURCES['amonet']['commit']}.", flush=True)
    return chain_dir


def lidar_build_chain_images(chain_dir: Path | str, backup_dir: Path | str, *,
                             timeout: float = 1800,
                             preloader: Path | str | None = None) -> Path:
    """Patch Kaeru and Koboreru from the unit's own backup, then stage the preloader.

    The reviewed donor check is ``lidar_verify_backup``; an unreviewed lk_a or
    tee1 is refused before either build starts, exactly as on the lab path.
    """
    require_lidar_chain_toolchain()
    chain_dir = require_backup_outside_checkout(chain_dir)
    backup_dir = Path(backup_dir)
    records = lidar_verify_backup(backup_dir, backup_dir / LIDAR_BACKUP_MANIFEST)
    build_root = chain_dir / "build"
    if not build_root.is_dir():
        raise InstallerError(
            f"the chain tools were not staged in {chain_dir}; run the chain "
            "preparation before building the images")
    env = dict(os.environ)
    venv = lidar_chain_venv(build_root, timeout=timeout)
    env["PATH"] = str(venv / "bin") + os.pathsep + env.get("PATH", "")
    kaeru = _fetch_lidar_source("kaeru", build_root / "kaeru", timeout=timeout)
    koboreru = _fetch_lidar_source("amonet-koboreru", build_root / "amonet-koboreru",
                                   timeout=timeout)

    lk_a = backup_dir / records["lk_a"]["file"]
    print(f"CHAIN BUILD: patching Kaeru from this unit's lk_a "
          f"sha256:{records['lk_a']['sha256']}.", flush=True)
    _run_command(["bash", "build.sh", "lidar", str(lk_a)], timeout, cwd=kaeru,
                 env=dict(env, CROSS_COMPILE=LIDAR_KAERU_CROSS_COMPILE))
    built_kaeru = kaeru / "lidar-kaeru.bin"
    if not built_kaeru.is_file():
        raise InstallerError("Kaeru's build.sh produced no lidar-kaeru.bin")
    shutil.copyfile(built_kaeru, chain_dir / "lidar-kaeru.bin")

    tees = koboreru / "tees"
    tees.mkdir(exist_ok=True)
    shutil.copyfile(backup_dir / records["tee1"]["file"], tees / "tee_lidar.img")
    print(f"CHAIN BUILD: patching Koboreru from this unit's tee1 "
          f"sha256:{records['tee1']['sha256']}.", flush=True)
    _run_command(["bash", "build.sh", "lidar"], timeout, cwd=koboreru, env=env)
    built_tee = koboreru / "tee-payload-lidar.img"
    if not built_tee.is_file():
        raise InstallerError("Koboreru's build.sh produced no tee-payload-lidar.img")
    shutil.copyfile(built_tee, chain_dir / "tee-payload.bin")

    preloader_source = lidar_select_preloader(backup_dir, records, preloader)
    shutil.copyfile(preloader_source, chain_dir / "preloader.img")
    print("CHAIN BUILD: Kaeru, Koboreru and the unit's 2019 preloader staged in "
          f"{chain_dir}.", flush=True)
    return chain_dir


def run_lidar_bootrom_step(chain_dir: Path | str, *, backup_dir: Path | str,
                           timeout: float = 1200) -> None:
    """Run the chain writer from its directory and check its final result.

    The writer owns the exact write order (expdb, tee1, BOOT0 area 1 with sector
    0 last) and its own readback verification. It also re-checks the backup
    manifest and restore-drill report before the first write, so both are passed
    here. It prints the final marker only after all of that; anything else means
    the chain is incomplete.
    """
    chain_dir = Path(chain_dir)
    backup_dir = Path(backup_dir)
    writer = chain_dir / "modules" / "lidar_chain.py"
    _safe_regular(writer)
    require_host_commands("python3")
    print(
        "BOOTCHAIN STAGE: put the unit into MT8167 BROM download mode "
        "(hold the Action button and apply power), then keep it connected.",
        flush=True,
    )
    if sys.stdin.isatty():
        input("Press Enter once the unit is in BROM... ")
    command = [
        "python3", str(writer),
        "--preloader", str(chain_dir / "preloader.img"),
        "--kaeru", str(chain_dir / "lidar-kaeru.bin"),
        "--tee", str(chain_dir / "tee-payload.bin"),
        "--backup", str(backup_dir),
        "--drill-report", str(backup_dir / LIDAR_DRILL_REPORT),
        "--yes",
    ]
    result = _run_command(command, timeout, cwd=chain_dir, stdin=subprocess.DEVNULL)
    output = result.stdout + "\n" + result.stderr
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if not lines or lines[-1] != LIDAR_BOOTROM_MARKER:
        raise InstallerError(
            f"lidar_chain.py did not finish with {LIDAR_BOOTROM_MARKER!r}; "
            "the boot chain is incomplete and nothing else will be written"
        )


def install_lidar_chain(
    chain_dir: Path | str,
    *,
    backup_dir: Path | str,
    fastboot_bin: str,
    fastboot_serial: str,
    fastboot_timeout: float,
    bootrom_timeout: float = 1200,
) -> str:
    """Check the owner-built chain, run its BROM flow, require Kaeru LIDAR."""
    chain_dir = validate_lidar_chain(chain_dir)
    run_lidar_bootrom_step(chain_dir, backup_dir=backup_dir, timeout=bootrom_timeout)
    print("BOOTCHAIN STAGE: chain installed; waiting for Kaeru fastboot.", flush=True)
    serial = wait_for_fastboot_serial(
        fastboot_bin, fastboot_serial, fastboot_timeout,
        notice="BOOTCHAIN STAGE: waiting for the Kaeru fastboot USB device.",
    )
    verify_fastboot_product(fastboot_bin, serial, "lidar")
    return serial


def check_expdb_chain_generation(prefix: bytes | None) -> str:
    """Return the chain generation for expdb[0:16], or refuse the write."""
    if prefix is None or len(prefix) < EXPDB_PREFIX_BYTES:
        got = 0 if prefix is None else len(prefix)
        raise InstallerError(
            f"expdb[0:{EXPDB_PREFIX_BYTES}] is unreadable (got {got} bytes); "
            "refusing to write flash"
        )
    if prefix.startswith(FASTBOOT_PLEASE):
        raise InstallerError(
            "expdb begins with FASTBOOT_PLEASE: the boot chain is already broken; "
            "refusing to write flash"
        )
    if prefix[:len(MTK_IMAGE_MAGIC)] != MTK_IMAGE_MAGIC:
        raise InstallerError(
            f"expdb[0:{len(MTK_IMAGE_MAGIC)}] is {prefix[:len(MTK_IMAGE_MAGIC)].hex()}, "
            f"expected MTK magic {MTK_IMAGE_MAGIC.hex()} (amonet v2.0.0 Kaeru "
            "payload); refusing to write flash"
        )
    return KAERU_CHAIN_GENERATION


def require_lidar_expdb_generation(fastboot_bin: str, serial: str) -> str:
    """Establish the Lidar chain generation before a flash write."""
    _append_log("EXPDB GUARD: reading expdb[0:16] before a flash write")
    probe = _run_command([fastboot_bin, "-s", serial, "oem", "fetch-enable"], 20, check=False)
    if probe.returncode != 0:
        raise InstallerError(
            "cannot enable Kaeru fetch for the expdb chain check; refusing to write flash"
        )
    generation = check_expdb_chain_generation(
        _read_lidar_fastboot_range("expdb", 0, EXPDB_PREFIX_BYTES, serial))
    print(f"FASTBOOT STAGE: expdb[0:{EXPDB_PREFIX_BYTES}] is {generation}; "
          "chain generation verified before write.", flush=True)
    return generation


def _require_flash_chain(fastboot_bin: str, serial: str, target: str | None) -> None:
    """The Lidar chain check runs before every flash write; others are unchanged."""
    if target == "lidar":
        require_lidar_expdb_generation(fastboot_bin, serial)


def _flash_fastboot_partition(fastboot_bin: str, serial: str, partition: str,
                              image: Any, timeout: float, target: str | None = None) -> None:
    _require_flash_chain(fastboot_bin, serial, target)
    _run_command([fastboot_bin, "-s", serial, "flash", partition, str(image)], timeout)


def _adb_expdb_node(adb_bin: str, serial: str) -> str | None:
    """Resolve the expdb block node from sysfs PARTNAME; exactly one match or None."""
    result = _run_command(
        [adb_bin, "-s", serial, "shell", "grep -l '^PARTNAME=expdb$' /sys/class/block/*/uevent"], 15, check=False)
    if result.returncode != 0:
        return None
    nodes = {line.strip().split("/")[-2] for line in result.stdout.splitlines()
             if re.fullmatch(r"/sys/class/block/[A-Za-z0-9]+/uevent", line.strip())}
    return nodes.pop() if len(nodes) == 1 else None


def _adb_recovery_is_verified(adb_bin: str, serial: str, target: str) -> bool:
    """Board, recovery marker, sysfs-resolved expdb and its Kaeru chain must all verify before reboot."""
    if _adb_shell_text(adb_bin, serial, "getprop ro.product.device") != ADB_DEVICE_PROP.get(target):
        return False
    marker = _adb_shell_text(adb_bin, serial, "getprop ro.twrp.version")
    if not re.fullmatch(r"[A-Za-z0-9._+-]{1,64}", marker):
        return False
    node = _adb_expdb_node(adb_bin, serial)
    if node is None:
        return False

    def read(offset: int, count: int) -> bytes | None:
        result = _run_command(
            [adb_bin, "-s", serial, "shell", "od", "-v", "-An", "-tx1", "-j", str(offset), "-N", str(count), f"/dev/block/{node}"],
            15, check=False)
        tokens = result.stdout.split()
        if result.returncode != 0 or len(tokens) != count or not all(re.fullmatch(r"[0-9a-f]{2}", t) for t in tokens):
            return None
        return bytes(int(t, 16) for t in tokens)

    return _expdb_kaeru_chain_ok(read)


def _adb_libreecho_expdb_reader(adb_bin: str, serial: str, node: str) -> Any:
    """Read-only expdb reader on a running LibreEcho, as the migration kit's hdr_at (dd bs=8 | od).

    Offsets and counts must be multiples of 8 (every header offset in the chain is round8).
    Any short, unreadable or malformed read returns None.
    """
    def read(offset: int, count: int) -> bytes | None:
        if offset % 8 or count % 8 or count <= 0:
            return None
        result = _run_command(
            [adb_bin, "-s", serial, "shell",
             f"dd if=/dev/{node} bs=8 skip={offset // 8} count={count // 8} 2>/dev/null | od -An -v -tx1"],
            15, check=False)
        tokens = result.stdout.split()
        if result.returncode != 0 or len(tokens) != count or not all(re.fullmatch(r"[0-9a-f]{2}", t) for t in tokens):
            return None
        return bytes(int(t, 16) for t in tokens)
    return read


def _expdb_reboot_hazard(read: Any) -> str | None:
    """Classify expdb for a reboot request on a pre-Platform-#209 image (issue #325).

    Returns None only for a legacy Amonet v1 chain (FASTBOOT_PLEASE marker or zeroed head, and
    no Kaeru header where the migration kit puts it), where the old OS's marker write is the
    intended behaviour. Otherwise returns why a reboot request must not be issued: "kaeru"
    (an intact LK -> Kaeru chain), "clobbered" (Kaeru header without its LK header, the #325
    state), "unrecognised" or "unreadable". Fails closed.
    """
    if _expdb_kaeru_chain_ok(read):
        return "kaeru"
    head = read(0, 16)
    if head is None:
        return "unreadable"
    if head[:15] != EXPDB_LEGACY_MARKER and head != bytes(16):
        return "unrecognised"
    block = read(MIGRATION_KIT_KAERU_OFFSET, LK_HEADER_MIN)
    if block is None:
        return "unreadable"
    kaeru = _parse_lk_header(block)
    if kaeru is not None and kaeru["name"] == b"kaeru" and kaeru["ext"] == LK_EXT_MAGIC:
        return "clobbered"
    return None


def _adb_reboot_request_writes_expdb(adb_bin: str, serial: str) -> bool:
    """True unless the running image provably has no reboot-request expdb writer (Platform #209).

    Images before Platform #209 carry the FASTBOOT_PLEASE literal in /init; later images do not.
    An unreadable or unparsable probe counts as a writer (fail closed).
    """
    output = _adb_shell_text(adb_bin, serial, IMAGE_REBOOT_PROBE)
    values = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    print(f"REINSTALL: running image profile={values.get('profile', 'unknown')!s} "
          f"init_expdb_markers={values.get('init_markers', '') or 'unknown'}.", flush=True)
    return values.get("init_markers", "").strip() != "0"


def _refuse_unsafe_reinstall_reboot(adb_bin: str, serial: str) -> None:
    """Never let a pre-#209 image turn the reinstall reboot into an expdb write over Kaeru (#325)."""
    if not _adb_reboot_request_writes_expdb(adb_bin, serial):
        return
    node = _adb_expdb_node(adb_bin, serial)
    hazard = "unreadable" if node is None else _expdb_reboot_hazard(
        _adb_libreecho_expdb_reader(adb_bin, serial, node))
    if hazard is None:
        print("REINSTALL: older LibreEcho image on a legacy Amonet chain (no Kaeru payload in expdb); "
              "its reboot-to-bootloader path is safe here.", flush=True)
        return
    _append_log(f"REINSTALL refused adb reboot: pre-#209 image, expdb={hazard}")
    if hazard == "clobbered":
        raise InstallerError(
            "this unit runs a LibreEcho image from before 30 September 2026 and its expdb holds a "
            "damaged Kaeru chain (the LK header at offset 0 has been overwritten; issue #325). Nothing "
            "was rebooted or written. Do not reboot or power off this unit: it will not boot again. "
            "Ask for help in issue #325; if it already loops in USB download mode ('Failed to load LK'), "
            "follow Recovery in tools/radar-kaeru-migration/README.md."
        )
    reason = {
        "kaeru": "its expdb holds the Kaeru chain",
        "unrecognised": "its expdb content is not a recognised chain",
        "unreadable": "its expdb could not be read to rule out a Kaeru chain",
    }[hazard]
    raise InstallerError(
        "refusing to reboot this unit to fastboot through adb: it runs a LibreEcho image from before "
        "30 September 2026, whose reboot-to-bootloader path writes FASTBOOT_PLEASE over the start of "
        f"expdb, and {reason}. That write leaves the unit unable to boot (issue #325). Nothing was "
        "rebooted or written. " + MANUAL_FASTBOOT_ROUTE
    )


def release_suffix(tag):
    """Version or build id of a release tag, accepting radar-puffin-* and libreecho-* alike."""
    match = RELEASE.fullmatch(tag) if isinstance(tag, str) else None
    if match is None:
        raise InstallerError("invalid release tag")
    return match.group("suffix")


def target_asset_prefix(tag, target="radar_puffin"):
    if target not in TARGET_INDEX:
        raise InstallerError("unknown target")
    # Assets are named from the slug and version or build id, so an old tag and
    # its product-neutral equivalent name the same files.
    return "libreecho-" + TARGET_INDEX[target]["release_slug"] + "-" + release_suffix(tag)


def verify_fastboot_product(fastboot_bin: str, serial: str, target=None, override=None) -> str:
    result = _run_command([fastboot_bin, "-s", serial, "getvar", "product"], 20, check=False)
    output = f"{result.stdout}\n{result.stderr}"
    match = re.search(r"product:\s*([A-Za-z0-9_-]+)\b", output, re.IGNORECASE)
    if result.returncode != 0 or match is None:
        # A USB/transport failure or empty answer is not evidence of the wrong board.
        # Never let an explicit cross-flash override stand in for an unread product.
        raise FastbootTransportError(
            f"fastboot product could not be read from {serial} (rc={result.returncode}); retry before any identity decision"
        )
    product = match.group(1).upper()
    detected = next((t for t, d in TARGET_INDEX.items() if product in d["fastboot_products"]), None)
    if override is not None:
        if override not in TARGET_INDEX or (target is not None and target != override):
            raise InstallerError("invalid cross-flashed LK target override")
        if detected != override:
            print(f"WARNING: boot-chain identity differs from board: product={product} explicit-target={override}", flush=True)
        return override
    if detected is None or (target is not None and detected != target):
        raise InstallerError("boot-chain product and release target mismatch; explicit --target required for cross-flashed LK")
    return detected


def _userdata_write_budget(target: str | None) -> int:
    """Programmed-data limit for a target's sparse userdata image."""
    return USERDATA_WRITE_BUDGETS.get(target or "", USERDATA_WRITE_BUDGET_BYTES)


def _validate_android_sparse_image(path: Path, expected_bytes: int,
                                   budget: int = USERDATA_WRITE_BUDGET_BYTES) -> int:
    """Validate sparse geometry and bound the bytes LK must physically program."""
    data = path.read_bytes()
    if len(data) < 28:
        raise InstallerError("generated userdata sparse image has a truncated header")
    magic, major, minor, file_header_size, chunk_header_size, block_size, total_blocks, total_chunks, _ = struct.unpack_from(
        "<IHHHHIIII", data
    )
    if block_size == 0:
        raise InstallerError("generated userdata image has a zero sparse block size")
    expected_blocks, remainder = divmod(expected_bytes, block_size)
    if (
        magic != 0xED26FF3A
        or major != 1
        or minor != 0
        or file_header_size != 28
        or chunk_header_size != 12
        or block_size != 4096
        or remainder
        or total_blocks != expected_blocks
        or total_chunks < 1
    ):
        raise InstallerError("generated userdata image has an invalid Android sparse header")
    offset = file_header_size
    expanded_blocks = 0
    programmed_bytes = 0
    has_dont_care = False
    for _ in range(total_chunks):
        if offset + chunk_header_size > len(data):
            raise InstallerError("generated userdata image has a truncated sparse chunk")
        chunk_type, _, chunk_blocks, total_size = struct.unpack_from("<HHII", data, offset)
        payload_size = total_size - chunk_header_size
        if total_size < chunk_header_size or offset + total_size > len(data):
            raise InstallerError("generated userdata image has an invalid sparse chunk size")
        if chunk_type == 0xCAC1:  # RAW
            if payload_size != chunk_blocks * block_size:
                raise InstallerError("generated userdata image has an invalid RAW chunk")
            programmed_bytes += chunk_blocks * block_size
        elif chunk_type == 0xCAC2:  # FILL
            if payload_size != 4:
                raise InstallerError("generated userdata image has an invalid FILL chunk")
            programmed_bytes += chunk_blocks * block_size
        elif chunk_type == 0xCAC3:  # DONT_CARE
            if payload_size != 0:
                raise InstallerError("generated userdata image has an invalid DONT_CARE chunk")
            has_dont_care = True
        elif chunk_type == 0xCAC4:  # CRC32
            if payload_size != 4 or chunk_blocks != 0:
                raise InstallerError("generated userdata image has an invalid CRC32 chunk")
        else:
            raise InstallerError("generated userdata image has an unknown sparse chunk type")
        expanded_blocks += chunk_blocks
        offset += total_size
    if offset != len(data) or expanded_blocks != total_blocks:
        raise InstallerError("generated userdata image has inconsistent sparse geometry")
    if not has_dont_care or programmed_bytes > budget:
        raise InstallerError(
            f"generated userdata image would make LK program too much data (limit={budget} bytes); "
            "sparse skip mode failed"
        )
    return programmed_bytes


def _validate_userdata_partition_size(size: int, target: str | None = None) -> int:
    """Return the ext4 filesystem size for the live userdata partition size."""
    supported = USERDATA_SUPPORTED_BYTES | USERDATA_TARGET_BYTES.get(target or "", frozenset())
    if size in supported or USERDATA_MIN_BYTES <= size <= USERDATA_MAX_BYTES:
        return size - size % 4096
    raise InstallerError(
        f"userdata partition size unsupported: need {USERDATA_MIN_BYTES:#x}..{USERDATA_MAX_BYTES:#x} "
        f"bytes, got {size:#x}"
    )


def _userdata_free_block_map(metadata: str, expected_bytes: int) -> bytearray:
    """Parse C-locale dumpe2fs output, accepting only complete group free lists.

    The unindented filesystem-wide 'Free blocks:' field is a COUNT, not a
    block number. Per-group free counts, ranges and total coverage must agree.
    Host SEEK_HOLE/SEEK_DATA information is never a filesystem allocation map.
    """
    blocks, remainder = divmod(expected_bytes, 4096)
    if remainder or blocks < 1:
        raise InstallerError("invalid userdata block geometry")

    def header(name: str) -> int:
        matches = re.findall(r"^" + re.escape(name) + r":[ \t]+([0-9]+)[ \t]*$", metadata, re.M)
        if len(matches) != 1:
            raise InstallerError(f"dumpe2fs missing or duplicate {name!r} header")
        return int(matches[0])

    if header("Block size") != 4096 or header("Block count") != blocks or header("First block") != 0:
        raise InstallerError("dumpe2fs geometry does not match userdata")
    expected_free = header("Free blocks")
    if not 0 < expected_free < blocks:
        raise InstallerError("dumpe2fs reported an invalid free-block count")
    free = bytearray(blocks)
    group = None
    next_group = 0
    next_block = 0
    group_free = None
    list_seen = False

    def finish_group() -> None:
        if group is not None:
            if group_free is None or not list_seen:
                raise InstallerError("dumpe2fs omitted a userdata block-group free list")
            start, end = group
            if sum(free[start:end + 1]) != group_free:
                raise InstallerError("dumpe2fs block-group free count mismatch")

    for line in metadata.splitlines():
        match = re.match(r"^Group ([0-9]+): \(Blocks ([0-9]+)-([0-9]+)\)", line)
        if line.startswith("Group "):
            if match is None:
                raise InstallerError("dumpe2fs reported an invalid block-group header")
            finish_group()
            number, start, end = map(int, match.groups())
            if number != next_group or start != next_block or not start <= end < blocks:
                raise InstallerError("dumpe2fs block-group coverage is inconsistent")
            group = (start, end)
            next_group += 1
            next_block = end + 1
            group_free = None
            list_seen = False
            continue
        if group is None:
            continue
        count = re.match(r"^\s+([0-9]+) free blocks,", line)
        if count:
            if group_free is not None:
                raise InstallerError("dumpe2fs repeated a block-group free count")
            group_free = int(count[1])
        # Only the INDENTED per-group field is an allocation range list.
        ranges = re.fullmatch(r"[ \t]+Free blocks:[ \t]*(.*)", line)
        if ranges is None:
            continue
        if list_seen:
            raise InstallerError("dumpe2fs repeated a block-group free list")
        list_seen = True
        previous = group[0] - 1
        if not ranges[1].strip():
            continue
        for item in ranges[1].split(","):
            bounds = re.fullmatch(r"([0-9]+)(?:-([0-9]+))?", item.strip())
            if bounds is None:
                raise InstallerError("dumpe2fs reported an invalid free-block range")
            start = int(bounds[1])
            end = int(bounds[2] or bounds[1])
            if not group[0] <= start <= end <= group[1] or start <= previous:
                raise InstallerError("dumpe2fs free-block range is overlapping or outside its group")
            free[start:end + 1] = b"\1" * (end - start + 1)
            previous = end
    finish_group()
    if next_block != blocks or sum(free) != expected_free or free[0]:
        raise InstallerError("dumpe2fs free-block map is incomplete or inconsistent")
    return free

def _write_userdata_sparse(raw: Path, sparse: Path, expected_bytes: int, metadata: str,
                           budget: int = USERDATA_WRITE_BUDGET_BYTES) -> int:
    """Write Android RAW/DONT_CARE chunks from ext4 allocation, not host holes.

    Every allocated block is copied byte-for-byte, INCLUDING zeroed inode
    tables, bitmaps, journal and directory padding. Only ext4-free blocks are
    skipped, so stale bytes on the target cannot become live metadata.
    """
    if raw.stat().st_size != expected_bytes:
        raise InstallerError("generated userdata filesystem has the wrong raw size")
    free = _userdata_free_block_map(metadata, expected_bytes)
    programmed_bytes = (len(free) - sum(free)) * 4096
    if programmed_bytes > budget:
        raise InstallerError(
            f"userdata allocated blocks exceed LK write budget: {programmed_bytes} bytes; "
            f"limit={budget}; refusing to flash"
        )
    runs = []
    start = 0
    while start < len(free):
        end = start + 1
        while end < len(free) and free[end] == free[start]:
            end += 1
        runs.append((start, end, bool(free[start])))
        start = end
    # Exclusive creation prevents accidental reuse of an older output image.
    with raw.open("rb") as source, sparse.open("xb") as output:
        output.write(struct.pack("<IHHHHIIII", 0xED26FF3A, 1, 0, 28, 12,
                                 4096, len(free), len(runs), 0))
        for start, end, unused in runs:
            length = (end - start) * 4096
            output.write(struct.pack("<HHII", 0xCAC3 if unused else 0xCAC1, 0,
                                     end - start, 12 if unused else 12 + length))
            if unused:
                continue
            source.seek(start * 4096)
            while length:
                data = source.read(min(length, 1024 * 1024))
                if not data:
                    raise InstallerError("userdata image truncated while copying allocated blocks")
                output.write(data)
                length -= len(data)
        output.flush()
        os.fsync(output.fileno())
    return programmed_bytes

# ext4 features the userdata image must not carry. "orphan_file" only exists in
# e2fsprogs >= 1.47; older mke2fs rejects the whole -O list if it is named, but
# also cannot create it, so its disable is dropped when the host tool predates it.
USERDATA_EXT4_DISABLED_FEATURES = ("^64bit", "^metadata_csum", "^metadata_csum_seed")
USERDATA_EXT4_OPTIONAL_DISABLES = ("^orphan_file",)
USERDATA_FEATURE_PROBE_BYTES = 16 * 1024 * 1024
# mke2fs default geometry scales with filesystem size, and every block it
# allocates (journal, inode tables, reserved GDT) is programmed by LK, which is
# capped at the 64 MiB budget above. The reviewed 1.09-1.33 GB layouts allocate
# ~50-54 MiB with defaults and keep them unchanged. A larger userdata, such as a
# Radar unit with a larger eMMC (0x137ffbe00 bytes, 152 MiB with defaults),
# gets a size-independent geometry matching a stock Radar filesystem: a 32 MiB
# journal and ~80k inodes, without the offline-resize GDT reservation that
# nothing on the device uses. That allocates ~53 MiB at every size up to
# USERDATA_MAX_BYTES.
USERDATA_DEFAULT_GEOMETRY_MAX_BYTES = (max(USERDATA_RADAR_STOCK_BYTES, USERDATA_BISCUIT_STOCK_BYTES) // 4096) * 4096
USERDATA_LARGE_JOURNAL_MIB = 32
USERDATA_LARGE_INODES = 81920


def _userdata_mke2fs_argv(mke2fs: Path, features: str, size: int, raw: Path) -> list[str]:
    """Return the userdata mke2fs command, bounding metadata on large partitions."""
    geometry: list[str] = []
    if size > USERDATA_DEFAULT_GEOMETRY_MAX_BYTES:
        features += ",^resize_inode"
        geometry = ["-J", f"size={USERDATA_LARGE_JOURNAL_MIB}", "-N", str(USERDATA_LARGE_INODES)]
    # mke2fs drops very short final groups. Spread the blocks across the
    # same number of groups, rounding group size up to a multiple of eight.
    blocks = size // 4096
    if 0 < blocks % 32768 < 4096:
        groups = (blocks + 32767) // 32768
        per_group = ((blocks + groups * 8 - 1) // (groups * 8)) * 8
        geometry.extend(["-g", str(per_group)])
    return [str(mke2fs), "-F", "-t", "ext4", "-b", "4096", "-L", "LIBREECHO_DATA",
            "-m", "0", "-O", features, *geometry,
            "-E", "lazy_itable_init=0,lazy_journal_init=0", str(raw)]


def _userdata_ext4_features(mke2fs: Path, scratch: Path, timeout: float) -> str:
    """Return the mke2fs -O list, omitting disables this mke2fs does not know."""
    features = list(USERDATA_EXT4_DISABLED_FEATURES)
    probe = scratch / "feature-probe.ext4"
    for feature in USERDATA_EXT4_OPTIONAL_DISABLES:
        with probe.open("wb") as stream:
            stream.truncate(USERDATA_FEATURE_PROBE_BYTES)
        result = _run_command(
            [str(mke2fs), "-F", "-q", "-t", "ext4", "-b", "4096",
             "-O", ",".join(features + [feature]), str(probe)],
            timeout,
            check=False,
        )
        if result.returncode == 0:
            features.append(feature)
        elif "Invalid filesystem option set" in (result.stderr or "") + (result.stdout or ""):
            print(
                f"HOST NOTE: this mke2fs predates the {feature.lstrip('^')} ext4 feature and "
                "cannot create it; formatting without that option.",
                flush=True,
            )
        else:
            detail = ((result.stderr or result.stdout) or "").strip()[-500:]
            raise InstallerError(f"mke2fs feature probe failed ({result.returncode}): {detail}")
    probe.unlink(missing_ok=True)
    return ",".join(features)


def format_userdata_in_fastboot(fastboot_bin: str, serial: str, timeout: float,
                                target: str | None = None) -> None:
    """Build and flash a compatible sparse ext4 filesystem to userdata."""
    _require_flash_chain(fastboot_bin, serial, target)
    print("FASTBOOT STAGE: validating target product and partition geometry.", flush=True)
    detected = verify_fastboot_product(fastboot_bin, serial)
    partition_size = _fastboot_partition_size(fastboot_bin, serial, "userdata")
    if partition_size is None:
        raise InstallerError("fastboot did not report partition size: userdata")
    size = _validate_userdata_partition_size(partition_size, detected)
    print(
        f"FASTBOOT STAGE: formatting only userdata as ext4 ({size} of {partition_size} bytes); "
        "boot, system, persist, and expdb are not being formatted.",
        flush=True,
    )
    tool_root = Path(fastboot_bin).resolve().parent
    mke2fs = tool_root / "mke2fs"
    dumpe2fs = tool_root / "dumpe2fs"
    if not (mke2fs.is_file() and dumpe2fs.is_file()):
        raise InstallerError("staged userdata image tools disappeared after host preflight")
    with tempfile.TemporaryDirectory(prefix="userdata-image-", dir=tool_root) as temporary:
        root = Path(temporary)
        raw = root / "userdata.ext4"
        sparse = root / "userdata.sparse.img"
        features = _userdata_ext4_features(mke2fs, root, 60)
        with raw.open("wb") as stream:
            stream.truncate(size)
        _run_command(_userdata_mke2fs_argv(mke2fs, features, size, raw), max(timeout, 300))
        # env affects only this child process, not the caller's global locale.
        metadata = _run_command(
            ["env", "LC_ALL=C", str(dumpe2fs), str(raw)], max(timeout, 300)
        ).stdout
        budget = _userdata_write_budget(detected)
        expected_programmed = _write_userdata_sparse(raw, sparse, size, metadata, budget)
        programmed_bytes = _validate_android_sparse_image(sparse, size, budget)
        if programmed_bytes != expected_programmed:
            raise InstallerError("userdata sparse write accounting mismatch")
        print(
            f"FASTBOOT STAGE: generated validated sparse ext4 image ({sparse.stat().st_size} bytes); "
            f"LK will program only {programmed_bytes} bytes and skip {size - programmed_bytes} "
            "ext4-free bytes. Flashing only userdata.",
            flush=True,
        )
        _run_command_with_heartbeat(
            [fastboot_bin, "-s", serial, "flash", "userdata", str(sparse)],
            max(timeout, USERDATA_FLASH_TIMEOUT),
            "FASTBOOT STAGE: userdata write still in progress; do not disconnect USB",
        )
    print("FASTBOOT STAGE: userdata filesystem format complete.", flush=True)


def verify_adb_payload_readback(adb_bin: str, serial: str, slot: str, expected_sha256: str, timeout: float = 60,
                                target: str | None = None) -> None:
    if slot not in {"a", "b"}:
        raise InstallerError("invalid readback slot")
    part = "10" if slot == "a" else "11"
    expected_name = f"boot_{slot}_x"
    # Same node on both chains: boot_X_x (legacy Amonet) or boot_X (pinned Kaeru).
    accepted_names = _readback_names(target, slot)
    uevent = _run_command(
        [adb_bin, "-s", serial, "shell", "cat", f"/sys/class/block/mmcblk0p{part}/uevent"],
        timeout,
    ).stdout
    names = set(re.findall(r"^PARTNAME=(\S+)\s*$", uevent, re.MULTILINE))
    if len(names) != 1 or not names <= accepted_names or f"PARTN={part}" not in uevent:
        raise InstallerError(f"payload partition identity mismatch: mmcblk0p{part}")
    result = _run_command(
        [adb_bin, "-s", serial, "shell", "sha256sum", f"/dev/mmcblk0p{part}"],
        timeout,
    )
    digest = re.search(r"\b([0-9a-f]{64})\b", result.stdout, re.IGNORECASE)
    if digest is None or digest.group(1).lower() != expected_sha256.lower():
        actual = next(iter(names))
        if actual == expected_name:
            # Legacy `_x` GPT behind an LK without the `_x` redirect (a unit on the Kaeru
            # chain, e.g. converted by an old radar-kaeru-migration kit, or an Echo Dot,
            # issue #378): `flash boot_X` landed in the ~110 MiB wrapper and p10/p11
            # still hold the old image.
            raise InstallerError(
                f"{expected_name} readback hash mismatch: the image fastboot wrote is not in "
                f"mmcblk0p{part}. If this unit runs the Kaeru chain, its partition table still "
                f"has the legacy _x layout. {_KAERU_X_GPT_FIX_STEPS}"
            )
        raise InstallerError(f"{actual} readback hash mismatch")


def collect_adb_diagnostics(adb_bin: str, serial: str, timeout: float = 30, reason: str = "post-ADB") -> None:
    """Capture read-only target state for sharing after bring-up or failure."""
    _append_log(f"ADB_DIAGNOSTICS begin reason={reason!r} serial={serial!r}")
    commands = (
        ("id", ["id"]),
        ("uname", ["uname", "-a"]),
        ("cmdline", ["cat", "/proc/cmdline"]),
        ("mounts", ["cat", "/proc/mounts"]),
        ("userdata-node", ["ls", "-l", "/dev/mmcblk0p16", "/data"]),
        ("userdata-blkid", ["blkid", "/dev/mmcblk0p16"]),
        ("partitions", ["cat", "/proc/partitions"]),
        ("dmesg-storage", ["dmesg"]),
        ("bootctl-status", [BOOTCTL, "status"]),
        ("boot-health", ["cat", "/data/libreecho/update/boot-health"]),
        ("boot-history", ["cat", "/data/libreecho/update/boot-history"]),
        ("boot-count", ["cat", "/data/libreecho/update/boot-count"]),
        ("update-records", ["ls", "-l", "/data/libreecho/update"]),
        ("init-verdicts", ["sh", "-c", "dmesg | grep libreecho-init | tail -n 60"]),
    )
    for label, remote in commands:
        result = _run_command([adb_bin, "-s", serial, "shell", *remote], timeout, check=False)
        _append_log(f"ADB_DIAGNOSTIC {label} rc={result.returncode}")
        if label == "dmesg-storage":
            lines = [
                line for line in (result.stdout + "\n" + result.stderr).splitlines()
                if re.search(r"mmc|ext4|f2fs|userdata|mount|superblock|I/O error", line, re.IGNORECASE)
            ]
            _append_log("ADB_DIAGNOSTIC dmesg-storage-filtered:\n" + "\n".join(lines[-200:]))
        elif label in BOOT_DIAGNOSTIC_LABELS:
            # The boot-slot records are the only evidence that survives a device
            # which stops booting, so the archive carries them verbatim.
            lines = (result.stdout + "\n" + result.stderr).splitlines()
            _append_log(f"ADB_DIAGNOSTIC {label} output:\n" + "\n".join(lines[:120]))
    _append_log("ADB_DIAGNOSTICS end")


def _boot_slot_field(status: str, key: str) -> str | None:
    match = re.search(rf"^{re.escape(key)}=(.+)$", status, re.MULTILINE)
    return match.group(1).strip() if match else None


def _boot_slot_preflight(adb_bin: str, serial: str, timeout: float) -> tuple[bool, str]:
    """Wait for the plane a slot confirmation needs, then verify it is still up."""
    deadline = time.monotonic() + BOOT_SLOT_PREFLIGHT_TIMEOUT
    while True:
        result = _run_command(
            [adb_bin, "-s", serial, "shell", "cut", "-d.", "-f1", "/proc/uptime"],
            timeout, check=False,
        )
        raw = result.stdout.strip()
        if raw.isdigit():
            if int(raw) >= BOOT_SLOT_PREFLIGHT_UPTIME_SECONDS:
                break
        elif result.returncode != 0 or not raw:
            # A booted device always answers this. No answer means the recovery
            # plane this write depends on is not up, so refuse rather than wait.
            return False, "uptime-unavailable"
        if time.monotonic() >= deadline:
            return False, f"uptime-below-{BOOT_SLOT_PREFLIGHT_UPTIME_SECONDS}s"
        time.sleep(5)
    for endpoint in ("ep0", "ep1", "ep2"):
        result = _run_command(
            [adb_bin, "-s", serial, "shell", "test", "-e", f"/dev/usb-ffs/adb/{endpoint}"],
            timeout, check=False,
        )
        if result.returncode != 0:
            return False, f"adb-functionfs-{endpoint}"
    result = _run_command(
        [adb_bin, "-s", serial, "shell", "/etc/init.d/libreecho-web.init", "status"],
        timeout, check=False,
    )
    if result.returncode != 0:
        return False, "web-service"
    return True, "ok"


def verify_boot_slot(adb_bin: str, serial: str, timeout: float = 60) -> dict[str, str]:
    """Confirm the running boot slot from the host while ADB is still available.

    The preloader refuses a slot whose retry counter reaches zero while its
    success flag is 0, and only `libreecho-bootctl confirm` clears that counter:
    an install that leaves the slot unconfirmed produces a device that stops
    booting after a handful of restarts with no ADB and no way in. The device
    confirms itself once its health gate passes, but that gate can legitimately
    fail on a slow or degraded optional service, so the host closes the loop.

    The write is gated on the same boot/recovery-plane preflight the reviewed
    device-side confirm path uses. A refusal is reported with the raw bootloader
    state rather than skipped, and it never fails the install: the device is
    usable now, and the operator needs the evidence and the instruction.
    """
    observations: dict[str, str] = {}
    preflight_ok, preflight_reason = _boot_slot_preflight(adb_bin, serial, timeout)
    observations["preflight"] = "ok" if preflight_ok else preflight_reason
    status = _run_command([adb_bin, "-s", serial, "shell", BOOTCTL, "status"], timeout, check=False)
    text = status.stdout + "\n" + status.stderr
    selected = _boot_slot_field(text, "selected_slot")
    observations["bootctl_status"] = "read" if status.returncode == 0 else "unavailable"
    observations["selected_slot"] = selected if selected in {"a", "b"} else "unavailable"
    for label, key in (("slot_a_tries", "slot_a_tries"), ("slot_a_success", "slot_a_success"),
                       ("slot_b_tries", "slot_b_tries"), ("slot_b_success", "slot_b_success")):
        observations[label] = _boot_slot_field(text, key) or "unavailable"
    _append_log("BOOT_SLOT observations: " + json.dumps(observations, sort_keys=True))
    if selected not in {"a", "b"}:
        print("BOOT SLOT: the bootloader did not report a selected slot; "
              "collect the evidence archive before rebooting.", flush=True)
        _append_log("BOOT_SLOT unverified: selected slot not reported:\n" + "\n".join(text.splitlines()[:40]))
        return observations
    success = observations.get(f"slot_{selected}_success", "unavailable")
    tries = observations.get(f"slot_{selected}_tries", "unavailable")
    if success == "1":
        print(f"BOOT SLOT: slot {selected} is confirmed (bootloader tries={tries}).", flush=True)
        observations["confirmed"] = "true"
        observations["confirmed_by"] = "device"
        return observations
    if not preflight_ok:
        print(
            f"BOOT SLOT: WARNING slot {selected} is NOT confirmed (success={success}, tries={tries}) "
            f"and the preflight refused a write ({preflight_reason}). The device will stop booting once "
            f"the bootloader runs out of tries. Collect the evidence archive, then reinstall the image.",
            flush=True,
        )
        observations["confirmed"] = "false"
        observations["confirmed_by"] = "refused"
        _append_log("BOOT_SLOT unconfirmed, preflight refused: " + preflight_reason)
        return observations
    confirm = _run_command(
        [adb_bin, "-s", serial, "shell", BOOTCTL, "confirm", selected], timeout, check=False,
    )
    _append_log(
        f"BOOT_SLOT confirm rc={confirm.returncode} stdout={confirm.stdout.strip()!r} "
        f"stderr={confirm.stderr.strip()!r}"
    )
    readback = _run_command([adb_bin, "-s", serial, "shell", BOOTCTL, "status"], timeout, check=False)
    readback_text = readback.stdout + "\n" + readback.stderr
    if _boot_slot_field(readback_text, f"slot_{selected}_success") == "1":
        print(f"BOOT SLOT: slot {selected} confirmed by the installer (success=1, tries=0).", flush=True)
        observations["confirmed"] = "true"
        observations["confirmed_by"] = "installer"
        return observations
    print(
        f"BOOT SLOT: WARNING slot {selected} could not be confirmed (success={success}, tries={tries}). "
        "The device will stop booting once the bootloader runs out of tries; collect the evidence "
        "archive and reinstall the image before rebooting repeatedly.",
        flush=True,
    )
    observations["confirmed"] = "false"
    observations["confirmed_by"] = "failed"
    _append_log("BOOT_SLOT confirm failed; readback:\n" + "\n".join(readback_text.splitlines()[:40]))
    return observations


def _capture_evidence_command(argv: list[str], destination: Path, timeout: float = 20) -> None:
    """Capture a best-effort diagnostic command without masking the install error."""
    try:
        result = subprocess.run(argv, text=True, capture_output=True, timeout=timeout)
        destination.write_text(
            f"$ {' '.join(argv)}\nreturncode={result.returncode}\n\n"
            f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}\n",
            encoding="utf-8",
        )
        _append_log(f"FAILURE_EVIDENCE {destination.name} rc={result.returncode}")
    except (OSError, subprocess.TimeoutExpired) as error:
        destination.write_text(
            f"$ {' '.join(argv)}\ncollection failed: {type(error).__name__}: {error}\n",
            encoding="utf-8",
        )
        _append_log(f"FAILURE_EVIDENCE {destination.name} collection failed: {error}")


def collect_failure_evidence(args: argparse.Namespace, reason: str) -> Path | None:
    """Collect available host/device evidence and package it into one archive."""
    parent = ACTIVE_LOG_PATH.parent if ACTIVE_LOG_PATH is not None else Path.cwd()
    archive_path = parent / "libreecho-installer-evidence.tar.gz"
    try:
        with tempfile.TemporaryDirectory(prefix="libreecho-evidence-", dir=parent) as temporary:
            root = Path(temporary)
            (root / "failure.txt").write_text(f"reason={reason}\nargv={sys.argv!r}\n", encoding="utf-8")

            host_commands = (
                ("host-uname.txt", ["uname", "-a"]),
                ("host-id.txt", ["id"]),
                ("host-usb.txt", ["lsusb"]),
                ("host-serial-devices.txt", ["sh", "-c", "ls -l /dev/ttyACM* /dev/ttyUSB* 2>&1"]),
                ("host-dmesg-usb.txt", ["sh", "-c", "dmesg | tail -200"]),
                ("host-modules.txt", ["lsmod"]),
                ("host-processes.txt", ["ps", "-ef"]),
            )
            for filename, command in host_commands:
                if shutil.which(command[0]) is not None:
                    _capture_evidence_command(command, root / filename)

            fastboot = str(getattr(args, "fastboot_bin", "fastboot"))
            fastboot_serials: list[str] = []
            if shutil.which(fastboot) is not None or Path(fastboot).is_file():
                devices = root / "fastboot-devices.txt"
                _capture_evidence_command([fastboot, "devices"], devices)
                try:
                    text = devices.read_text(encoding="utf-8")
                    # Skip the "$ fastboot devices" header _capture_evidence_command writes,
                    # otherwise "$" is taken as a serial ("fastboot -s $ getvar all").
                    fastboot_serials = [
                        line.split()[0] for line in text.splitlines()
                        if len(line.split()) >= 2 and line.split()[1] == "fastboot" and not line.startswith("$")
                    ]
                except OSError:
                    pass
                requested = getattr(args, "fastboot_serial", "auto")
                if requested != "auto" and requested not in fastboot_serials:
                    fastboot_serials.append(requested)
                for serial in dict.fromkeys(fastboot_serials):
                    safe = re.sub(r"[^A-Za-z0-9._-]", "_", serial)
                    _capture_evidence_command([fastboot, "-s", serial, "getvar", "all"], root / f"fastboot-{safe}-getvar-all.txt")

            adb = str(getattr(args, "adb_bin", "adb"))
            adb_serials: list[str] = []
            if shutil.which(adb) is not None or Path(adb).is_file():
                devices = root / "adb-devices.txt"
                _capture_evidence_command([adb, "devices", "-l"], devices)
                try:
                    adb_serials = [line.split()[0] for line in devices.read_text(encoding="utf-8").splitlines() if len(line.split()) >= 2 and line.split()[1] == "device"]
                except OSError:
                    pass
                for serial in dict.fromkeys(adb_serials):
                    safe = re.sub(r"[^A-Za-z0-9._-]", "_", serial)
                    for name, remote in (("props", ["getprop"]), ("mounts", ["cat", "/proc/mounts"]), ("partitions", ["cat", "/proc/partitions"]), ("cmdline", ["cat", "/proc/cmdline"]), ("dmesg", ["dmesg"])):
                        _capture_evidence_command([adb, "-s", serial, "shell", *remote], root / f"adb-{safe}-{name}.txt", timeout=30)

            cache_root = Path(getattr(args, "cache_root", ""))
            if cache_root.is_dir():
                for amonet_log in cache_root.glob("**/modules/amonet.log"):
                    if amonet_log.is_file() and amonet_log.stat().st_size <= 2 * 1024 * 1024:
                        shutil.copy2(amonet_log, root / f"amonet-{amonet_log.parent.parent.name}.log")

            if ACTIVE_LOG_PATH is not None and ACTIVE_LOG_PATH.is_file():
                shutil.copy2(ACTIVE_LOG_PATH, root / "libreecho-installer.log")
            with tarfile.open(archive_path, "w:gz") as archive:
                archive.add(root, arcname="libreecho-installer-evidence")
        os.chmod(archive_path, 0o600)
        _append_log(f"FAILURE_EVIDENCE archive={archive_path}")
        return archive_path
    except (OSError, tarfile.TarError) as error:
        _append_log(f"FAILURE_EVIDENCE archive creation failed: {error}")
        return None


def wait_for_transport(probe: list[str], expected: str, timeout: float, label: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(1.0, deadline - time.monotonic())
        try:
            result = subprocess.run(probe, text=True, capture_output=True, timeout=remaining)
        except subprocess.TimeoutExpired:
            result = None
        if result is not None and result.returncode == 0 and result.stdout.strip() == expected:
            return
        time.sleep(1)
    raise InstallerError(f"timed out waiting for {label}")


# The first boot of a freshly written image can take longer than a normal ADB
# reconnect (seen on 0.13.19: ADB arrived after the installer gave up).
FIRST_BOOT_ADB_TIMEOUT = 300


def wait_for_first_boot_adb(adb_bin: str, serial: str, timeout: float, release: str, slots: str) -> None:
    """Wait for ADB after the boot image is written; on timeout explain how to resume."""
    try:
        wait_for_transport([adb_bin, "-s", serial, "get-state"], "device",
                           max(timeout, FIRST_BOOT_ADB_TIMEOUT), "ADB")
    except InstallerError as error:
        raise InstallerError(
            f"{error} after the first boot. The boot image is already written (phase BOOT_WRITTEN), "
            "and the first boot can be slow. Nothing needs reflashing. Once `adb devices` lists the "
            f"Echo, resume with: ./run-one-shot.sh {release} --continue --fastboot-serial {serial} "
            f"--slots {slots} --execute-hardware"
        ) from error


def adb_forward_command(adb_bin: str, serial: str, local_port: int) -> list[str]:
    if not 1024 <= local_port <= 65535:
        raise InstallerError("local port must be between 1024 and 65535")
    return [adb_bin, "-s", serial, "forward", f"tcp:{local_port}", "tcp:8080"]


SETUP_RECONNECT_TIMEOUT = 600.0
SETUP_SUPERVISE_LIMIT = 4 * 60 * 60.0
SETUP_POLL_INTERVAL = 3.0


def probe_setup_state(local_port: int, timeout: float = 4.0) -> bool | None:
    """Return the device's setup_completed flag through the USB forward, or None if unreachable."""
    url = f"http://127.0.0.1:{local_port}/api/v1/config"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - loopback forward only
            document = json.loads(response.read(65536).decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    data = document.get("data") if isinstance(document, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("setup_completed"), bool):
        return None
    return data["setup_completed"]


def adb_device_online(adb_bin: str, serial: str, timeout: float = 10.0) -> bool:
    try:
        result = subprocess.run([adb_bin, "-s", serial, "get-state"], text=True,
                                capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout.strip() == "device"


def restore_setup_forward(adb_bin: str, serial: str, local_port: int) -> bool:
    try:
        result = subprocess.run(adb_forward_command(adb_bin, serial, local_port), text=True,
                                capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def reconnect_hint(serial: str, local_port: int) -> str:
    return (f"adb -s {serial} wait-for-device && adb -s {serial} forward tcp:{local_port} tcp:8080, "
            f"then open http://127.0.0.1:{local_port}/setup.html")


def supervise_setup(
    adb_bin: str,
    serial: str,
    local_port: int,
    open_browser: bool,
    *,
    reconnect_timeout: float = SETUP_RECONNECT_TIMEOUT,
    limit: float = SETUP_SUPERVISE_LIMIT,
    poll_interval: float = SETUP_POLL_INTERVAL,
    probe=probe_setup_state,
    online=adb_device_online,
    forward=restore_setup_forward,
    browser=webbrowser.open,
    sleep=time.sleep,
    clock=time.monotonic,
) -> str:
    """Keep the setup page reachable until first-run setup completes.

    The adb forward lives on this computer and is dropped whenever the Echo
    reboots (for example after accepting device Wi-Fi firmware). Watch the
    bound serial, restore the forward when the device returns, and reopen the
    setup page. Never writes to the device.
    """
    url = f"http://127.0.0.1:{local_port}/setup.html"
    print("SETUP: keeping the setup page connected until setup is finished. "
          "Leave this window open; press Ctrl-C to stop (the device is not affected).", flush=True)
    start = clock()
    lost_since: float | None = None
    rebooted = False
    try:
        while True:
            state = probe(local_port)
            if state is True:
                print("SETUP: first-run setup is complete; the installer is done.", flush=True)
                return "completed"
            now = clock()
            if state is False:
                if lost_since is not None:
                    print(f"SETUP: device is back; setup page reconnected at {url}", flush=True)
                    if open_browser and rebooted:
                        browser(url)
                    lost_since = None
                    rebooted = False
            else:
                device_up = online(adb_bin, serial)
                if lost_since is None:
                    lost_since = now
                    if not device_up:
                        print("SETUP: device is rebooting; waiting for it to come back...", flush=True)
                if not device_up:
                    rebooted = True
                elif not forward(adb_bin, serial, local_port):
                    print("SETUP: could not restore the USB forward yet; retrying.", flush=True)
                if now - lost_since >= reconnect_timeout:
                    raise InstallerError(
                        f"the device did not come back within {int(reconnect_timeout)} seconds. "
                        f"When it is back, run: {reconnect_hint(serial, local_port)}")
            if now - start >= limit:
                print("SETUP: stopped waiting for setup to finish. To reconnect later run: "
                      + reconnect_hint(serial, local_port), flush=True)
                return "timed-out"
            sleep(poll_interval)
    except KeyboardInterrupt:
        print("\nSETUP: stopped watching. If the device reboots before setup is finished, run: "
              + reconnect_hint(serial, local_port), flush=True)
        return "detached"


def validate_public_boot_image(path: Path, expected_sha256: str,
                               target: str = "radar_puffin") -> None:
    """Accept only the complete verified Android-v0 image for the target's boot contract."""
    _safe_regular(path)
    if path.stat().st_size != BOOT_BYTES or _sha256(path) != expected_sha256:
        raise InstallerError("published boot image digest or size mismatch")
    with path.open("rb") as stream:
        header = stream.read(576)
    if (len(header) != 576 or header[:8] != b"ANDROID!"
            or not struct.unpack_from("<I", header, 8)[0]
            or not header[64:576].startswith(BOOTOPT_TARGETS.get(target, BOOTOPT))):
        raise InstallerError("published boot image has an unsupported boot contract")


def _safe_name(name: str) -> None:
    if not PUBLIC_NAME.fullmatch(name) or Path(name).name != name:
        raise InstallerError(f"unsafe public asset name: {name!r}")


def _exact_keys(value: Any, expected: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != expected:
        raise InstallerError(f"malformed {label}")
    return value


def _asset(value: Any, label: str) -> dict[str, Any]:
    record = _exact_keys(value, {"name", "size", "sha256"}, label)
    if (not isinstance(record["name"], str) or not isinstance(record["size"], int)
            or record["size"] < 1 or not isinstance(record["sha256"], str)):
        raise InstallerError(f"malformed {label}")
    _safe_name(record["name"])
    if not SHA256.fullmatch(record["sha256"]):
        raise InstallerError(f"malformed {label} digest")
    return record


def validate_manifest(value: Any) -> dict[str, Any]:
    manifest = _exact_keys(
        value,
        {"schema", "release", "board", "soc", "image_profile", "service_profile", "boot", "ota_public_key", "features", "amonet"},
        "install manifest",
    )
    if (manifest["schema"] != SCHEMA or not isinstance(manifest["release"], str)
            or not RELEASE.fullmatch(manifest["release"])
            or manifest["board"] not in TARGET_INDEX
            or manifest["soc"] != TARGET_INDEX[manifest["board"]]["soc"]
            or manifest["image_profile"] != "ota" or manifest["service_profile"] != "production"):
        raise InstallerError("unsupported install manifest")
    manifest["boot"] = _asset(manifest["boot"], "boot record")
    manifest["ota_public_key"] = _asset(manifest["ota_public_key"], "OTA public-key record")
    features = manifest["features"]
    if not isinstance(features, list):
        raise InstallerError("malformed feature list")
    seen: set[str] = {manifest["boot"]["name"]}
    for feature in features:
        record = _exact_keys(feature, {"name", "payload", "manifest"}, "feature record")
        if not isinstance(record["name"], str) or not re.fullmatch(r"[a-z0-9._-]+", record["name"]):
            raise InstallerError("malformed feature name")
        record["payload"] = _asset(record["payload"], "feature payload")
        record["manifest"] = _asset(record["manifest"], "feature manifest")
        for asset in (record["payload"], record["manifest"]):
            if asset["name"] in seen:
                raise InstallerError("duplicate bundle member in manifest")
            seen.add(asset["name"])
    if manifest["board"] in AMONET_PINS:
        amonet = _exact_keys(manifest["amonet"], {"archive", "archive_sha256", "archive_size"}, "amonet record")
        pin = AMONET_PINS[manifest["board"]]
        if amonet != {"archive": pin["archive"], "archive_sha256": pin["archive_sha256"], "archive_size": pin["archive_size"]}:
            raise InstallerError("manifest Amonet record does not match the pinned ZIP for this target")
    elif manifest["amonet"] not in ({}, {"archive": "", "archive_sha256": "", "archive_size": 0}):
        # A target with no pinned Amonet archive has no boot-chain payload. Any
        # archive identity in the bundle is a lie about what will be written.
        raise InstallerError("manifest Amonet record is not empty for a target with no Amonet payload")
    return manifest


def _bundle_members(manifest: dict[str, Any]) -> dict[str, dict[str, Any] | None]:
    members: dict[str, dict[str, Any] | None] = {
        "manifest.json": None,
        manifest["boot"]["name"]: manifest["boot"],
        manifest["ota_public_key"]["name"]: manifest["ota_public_key"],
    }
    for feature in manifest["features"]:
        members[feature["payload"]["name"]] = feature["payload"]
        members[feature["manifest"]["name"]] = feature["manifest"]
    return members


def _checksums(path: Path, expected_names: set[str] | None) -> dict[str, str]:
    _safe_regular(path)
    records: dict[str, str] = {}
    for line in path.read_text(encoding="ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9._-]+)", line)
        if not match:
            raise InstallerError("malformed checksum entry")
        digest, name = match.groups()
        if name in records:
            raise InstallerError("duplicate checksum entry")
        records[name] = digest
    if expected_names is not None and set(records) != expected_names:
        raise InstallerError("checksum inventory mismatch")
    return records


def _copy_atomic(source: Path, destination: Path) -> None:
    _safe_regular(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_name(destination.name + ".part")
    with source.open("rb") as input_stream, part.open("wb") as output_stream:
        shutil.copyfileobj(input_stream, output_stream)
        output_stream.flush()
        os.fsync(output_stream.fileno())
    os.replace(part, destination)


def _verify_bundle(bundle: Path, manifest: dict[str, Any], destination: Path) -> None:
    expected = _bundle_members(manifest)
    temporary = Path(tempfile.mkdtemp(prefix="bundle.", dir=destination.parent))
    try:
        with tarfile.open(bundle, "r") as archive:
            members = archive.getmembers()
            names: set[str] = set()
            for member in members:
                _safe_name(member.name)
                if not member.isreg() or member.name in names:
                    raise InstallerError("unsafe or duplicate bundle member")
                names.add(member.name)
            if names != set(expected):
                raise InstallerError("bundle member inventory mismatch")
            for member in members:
                output = temporary / member.name
                source = archive.extractfile(member)
                if source is None:
                    raise InstallerError("bundle member cannot be read")
                with source, output.open("wb") as stream:
                    shutil.copyfileobj(source, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                record = expected[member.name]
                if record is not None and (output.stat().st_size != record["size"] or _sha256(output) != record["sha256"]):
                    raise InstallerError("bundle member digest or size mismatch")
        if destination.exists():
            shutil.rmtree(destination)
        os.replace(temporary, destination)
    except (OSError, tarfile.TarError) as error:
        raise InstallerError(f"cannot verify bundle: {error}") from error
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)


def _state_path(state_root: Path, install_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", install_id):
        raise InstallerError("unsafe install id")
    return state_root / install_id / "state.json"


def _read_state(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise InstallerError("malformed installer state") from error
    if (not isinstance(value, dict) or not {"phase", "release", "bundle_sha256"}.issubset(value)
            or set(value) - {"phase", "release", "bundle_sha256", "userdata_formatted", "device_serial", "slots", "board", "payload_sha256"}
            or not isinstance(value["phase"], str)
            or value["phase"] not in ONE_SHOT_PHASES or not isinstance(value["release"], str)
            or not RELEASE.fullmatch(value["release"])
            or not isinstance(value["bundle_sha256"], str) or not SHA256.fullmatch(value["bundle_sha256"])
            or ("userdata_formatted" in value and not isinstance(value["userdata_formatted"], bool))
            or ("device_serial" in value and (not isinstance(value["device_serial"], str)
                or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value["device_serial"])))
            or ("slots" in value and (not isinstance(value["slots"], str)
                or value["slots"] not in {"a", "b", "both"}))
            or ("payload_sha256" in value and (not isinstance(value["payload_sha256"], str)
                or not SHA256.fullmatch(value["payload_sha256"])))):
        raise InstallerError("malformed installer state")
    if "board" in value and value["board"] not in TARGET_INDEX:
        raise InstallerError("malformed installer state target")
    return value


def _write_state(path: Path, state: dict[str, Any]) -> None:
    # Keep device/slot binding and format evidence only within this exact bundle.
    # Starting a fresh installation explicitly resets the prior transaction.
    state = dict(state)
    if state.get("phase") != "RELEASE_READY" and path.exists():
        try:
            previous = _read_state(path)
        except InstallerError:
            previous = {}
        if (previous.get("release") == state.get("release")
                and previous.get("bundle_sha256") == state.get("bundle_sha256")):
            for key in ("userdata_formatted", "device_serial", "slots", "board"):
                if key not in state and key in previous:
                    state[key] = previous[key]
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(path.parent, 0o700)
    temporary = path.with_name(path.name + ".part")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(state, stream, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def _target_ota_plan(target: str, release_tag: str) -> dict[str, Any]:
    """The immutable v3 control fields for a target.

    architecture is the userspace value every LibreEcho OTA manifest carries
    (build/ci/ota_v3_product.py:59), not the kernel arch: Lidar runs an arm64
    kernel with armv7 userspace (release/targets/lidar.json).
    """
    index = TARGET_INDEX[target]
    return {
        'schema': 'libreecho-product-target-plan-v3', 'format': 'libreecho-ota-v3',
        'manifest_version': 1, 'board': target, 'soc': index['soc'], 'architecture': 'armv7',
        'image_profile': 'ota', 'transaction_type': 'system', 'release': release_tag,
        'service_profile': 'production', 'commit_policy': 'after-slot-confirm',
        'minimum_updater_schema': 3, 'boot_filename': 'boot.img', 'boot_size': 16777216,
    }


def _target_metadata_assets(release_dir: Path, prefix: str, release_tag: str, plan: dict, inventory: dict) -> set[str]:
    """Standalone host-side v3 closure; distribution has no Product modules."""
    features = ('airplay2', 'tts', 'wakeword', 'stt', 'assistant')
    fields = ('asset', 'size', 'sha256', 'manifest_asset', 'manifest_size', 'manifest_sha256', 'daemon_path', 'daemon_sha256')
    top = ('format', 'manifest_version', 'board', 'soc', 'architecture', 'image_profile', 'transaction_type', 'transaction_id', 'release', 'version', 'update_channel', 'service_profile', 'minimum_updater_schema', 'commit_policy', 'boot_filename', 'boot_size', 'boot_sha256', 'feature_ids')
    expected_keys = set(top) - {'feature_ids'} | {'schema', 'features', 'config_schema'}
    matches = [t for t, d in TARGET_INDEX.items() if prefix.startswith(f"libreecho-{d['release_slug']}-")]
    if len(matches) != 1:
        raise InstallerError('v3 target plan does not match a known asset prefix')
    target = matches[0]
    slug = TARGET_INDEX[target]['release_slug']
    fixed = _target_ota_plan(target, release_tag)
    if set(plan) != expected_keys or any(type(plan.get(k)) is not type(v) or plan.get(k) != v for k, v in fixed.items()):
        raise InstallerError('invalid immutable v3 target plan')
    if (not VERSION.fullmatch(str(plan['version'])) or plan['update_channel'] not in ('dev', 'stable')
            or type(plan['config_schema']) is not int or not 1 <= plan['config_schema'] < 2**31
            or not re.fullmatch(r'[0-9a-f]{64}', str(plan['boot_sha256']))):
        raise InstallerError('invalid v3 version, boot or config schema')
    records = plan['features']
    if not isinstance(records, list) or [r.get('feature_id') for r in records if isinstance(r, dict)] != list(features):
        raise InstallerError('v3 target must contain all five features')
    material = {k: v for k, v in plan.items() if k != 'transaction_id'}
    if plan['transaction_id'] != 'txn-' + hashlib.sha256(json.dumps(material, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:24]:
        raise InstallerError('v3 transaction identity mismatch')
    assets = []
    daemon_names = ('libreecho-audio-engine', 'libreecho-ttsd', 'libreecho-waked', 'libreecho-sttd', 'libreecho-agentd')
    for record, daemon in zip(records, daemon_names):
        if (set(record) != set(fields) | {'feature_id'} or record['daemon_path'] != 'usr/local/sbin/' + daemon
                or not re.fullmatch(r'[0-9a-f]{64}', str(record['daemon_sha256']))):
            raise InstallerError('invalid v3 feature fields or daemon')
        fid = record['feature_id']
        for kind, stem, suffix in (('payload', '', 'payload.squashfs'), ('manifest', 'manifest_', 'manifest.json')):
            name, sha, size = (record[stem + key] for key in ('asset', 'sha256', 'size'))
            if (not re.fullmatch(r'[0-9a-f]{64}', str(sha)) or type(size) is not int or not 0 < size < 2**63
                    or name != f'libreecho-{slug}-base-{fid}-{sha}.{suffix}'):
                raise InstallerError('v3 asset is not content-addressed')
            path = release_dir / name
            _safe_regular(path)
            if path.stat().st_size != size or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
                raise InstallerError('v3 target asset identity mismatch')
            assets.append(dict(feature_id=fid, kind=kind, name=name, size=size, sha256=sha))
    assets.sort(key=lambda r: r['name'])
    if inventory != dict(schema='libreecho-product-target-assets-v3', board=target, release=release_tag, assets=assets):
        raise InstallerError('v3 inventory differs from target')
    completeness_path = release_dir / f'libreecho-{slug}-release-completeness.json'
    _safe_regular(completeness_path)
    completeness = json.loads(completeness_path.read_text())
    refs = [{**a, 'role': 'target', 'source_release': release_tag, 'source_asset': a['name']} for a in assets]
    if completeness != dict(schema='libreecho-release-completeness-v1', target=target, references=refs):
        raise InstallerError('v3 completeness is not owned by this release')
    # Pin the OTA and recovery route to the same exact manifest serialization.
    ordered = [(k, ','.join(features) if k == 'feature_ids' else plan[k]) for k in top]
    for record in records:
        ordered.extend((f'feature_{record["feature_id"]}_{k}', record[k]) for k in fields)
    ordered.append(('config_schema', plan['config_schema']))
    raw = ''.join(f'{k}={v}\n' for k, v in ordered).encode('ascii')
    ota = release_dir / f'{prefix}.ota.tar'
    _safe_regular(ota)
    with tarfile.open(ota, 'r:') as archive:
        members = archive.getmembers()
        if [m.name for m in members] != ['manifest', 'manifest.sig', 'boot.img'] or any(not m.isfile() for m in members) or members[0].size > 65536:
            raise InstallerError('invalid v3 OTA control member set')
        if archive.extractfile('manifest').read() != raw:
            raise InstallerError('v3 OTA differs from recovery target')
    names = {f'{prefix}-feature-plan.json', f'{prefix}-feature-assets.json', completeness_path.name, *(a['name'] for a in assets)}
    names.update(f'{prefix}-{fid}.{suffix}' for fid in features for suffix in ('squashfs', 'manifest.json'))
    if target == 'radar_puffin':
        names.update({'libreecho-install.zip', 'bundle.manifest'})
    return names


def _v2_metadata_assets(release_dir: Path, prefix: str, release_tag: str) -> set[str]:
    """Checksum-covered OTA v2 metadata and signed replacement asset names.

    A published OTA v2 release adds the signed feature asset inventory, its
    binding feature plan, and every feature replacement asset to the release's
    ``SHA256SUMS`` beyond the initial-install set. The inventory is the
    authoritative list of those extra names, so validate it here and allow only
    what it names rather than accepting arbitrary checksum-covered files.
    Releases without the inventory contribute nothing.

    Stable tags name the numeric version, so the inventory must repeat it.
    Development and nightly tags name a product commit instead, so the
    inventory's own version is bound to the published plan and to the
    ``libreecho-radar-puffin-<version>-`` namespace every replacement asset
    must use.
    """
    inventory_path = release_dir / f"{prefix}-feature-assets.json"
    if not inventory_path.exists():
        return set()
    _safe_regular(inventory_path)
    plan_path = release_dir / f"{prefix}-feature-plan.json"
    _safe_regular(plan_path)
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise InstallerError("published feature asset inventory is unreadable") from error
    if isinstance(inventory, dict) and inventory.get('schema') == 'libreecho-product-target-assets-v3':
        return _target_metadata_assets(release_dir, prefix, release_tag, plan, inventory)
    if (not isinstance(inventory, dict)
            or inventory.get("schema") != "libreecho-product-feature-assets-v1"
            or inventory.get("transaction_type") != "system"
            or inventory.get("activation") != "reboot"):
        raise InstallerError("published feature asset inventory is invalid")
    version = inventory.get("release")
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise InstallerError("published feature asset inventory is invalid")
    if (not isinstance(plan, dict)
            or plan.get("schema") != "libreecho-product-feature-plan-v1"
            or plan.get("transaction_type") != "system"
            or plan.get("activation") != "reboot"
            or plan.get("release") != version):
        raise InstallerError("published feature plan does not match the inventory")
    tag_suffix = release_suffix(release_tag) if RELEASE.fullmatch(str(release_tag)) else ""
    if tag_suffix.startswith("v"):
        if tag_suffix != "v" + version:
            raise InstallerError("published feature asset inventory is invalid")
    elif not tag_suffix.startswith(("build-", "nightly-")):
        raise InstallerError("published feature asset inventory needs a stable or dev release")
    assets = inventory.get("assets")
    if not isinstance(assets, list):
        raise InstallerError("published feature asset inventory is malformed")
    slug = "biscuit" if prefix.startswith("libreecho-biscuit-") else "radar-puffin"
    target = "biscuit" if slug == "biscuit" else "radar_puffin"
    if plan.get("board", "radar_puffin") != target or inventory.get("board", "radar_puffin") != target:
        raise InstallerError("published feature target mismatch")
    namespace = f"libreecho-{slug}-{version}-"
    names = {plan_path.name, inventory_path.name}
    for item in assets:
        name = item.get("name") if isinstance(item, dict) else None
        if (not isinstance(name, str) or not name
                or Path(name).name != name or not PUBLIC_NAME.fullmatch(name)
                or not name.startswith(namespace)):
            raise InstallerError("published feature asset inventory is malformed")
        names.add(name)
    completeness_path = release_dir / f'libreecho-{slug}-release-completeness.json'
    if completeness_path.exists():
        _safe_regular(completeness_path)
        completeness = json.loads(completeness_path.read_text(encoding='utf-8'))
        if completeness.get('schema') != 'libreecho-release-completeness-v1' or not isinstance(completeness.get('references'), list):
            raise InstallerError('published release completeness provenance is malformed')
        wanted = {}
        for record in plan.get('features', []):
            fid = record['feature_id']
            for kind in ('payload', 'manifest'):
                wanted[(fid, 'base', kind)] = record[f'base_{kind}_sha256']
                if record['action'] != 'preserve':
                    wanted[(fid, 'target', kind)] = record['sha256' if kind == 'payload' else 'manifest_sha256']
        seen = set()
        for item in completeness['references']:
            key = (item.get('feature_id'), item.get('role'), item.get('kind'))
            name = item.get('name')
            if key not in wanted or key in seen or item.get('sha256') != wanted[key]:
                raise InstallerError('completeness provenance does not match feature plan')
            if not isinstance(name, str) or Path(name).name != name or not PUBLIC_NAME.fullmatch(name):
                raise InstallerError('unsafe completeness asset name')
            if item['role'] == 'base':
                suffix = 'payload.squashfs' if item['kind'] == 'payload' else 'manifest.json'
                expected_name = f"libreecho-{slug}-base-{item['feature_id']}-{item['sha256']}.{suffix}"
                if name != expected_name:
                    raise InstallerError('completeness base namespace mismatch')
            elif name not in names:
                raise InstallerError('completeness target is absent from OTA inventory')
            seen.add(key)
            names.add(name)
        if seen != set(wanted):
            raise InstallerError('incomplete release base provenance')
        names.add(completeness_path.name)
        if target == 'radar_puffin':
            # The legacy unqualified aliases exist for Radar only.
            names.update({'libreecho-install.zip', 'bundle.manifest'})
        # Candidate assets stay published under their old names even when the
        # install tar selects the signed preserved base instead of the candidate.
        names.update(f'{prefix}-{fid}.{suffix}' for fid in ('airplay2', 'tts', 'wakeword', 'stt', 'assistant')
                     for suffix in ('squashfs', 'manifest.json'))
    return names


def _prepare(release_dir: Path, cache_root: Path, release_tag: str, target: str = "radar_puffin") -> tuple[dict[str, Any], Path]:
    if not RELEASE.fullmatch(release_tag):
        raise InstallerError("invalid release tag")
    if not release_dir.is_dir() or release_dir.is_symlink():
        raise InstallerError("unsafe release directory")
    prefix = target_asset_prefix(release_tag, target)
    bundle = release_dir / f"{prefix}-initial-install.tar"
    checksums = release_dir / f"{prefix}-SHA256SUMS"
    _safe_regular(bundle)
    _safe_regular(checksums)
    with tarfile.open(bundle, "r") as archive:
        manifest_member = archive.getmember("manifest.json")
        if not manifest_member.isreg():
            raise InstallerError("manifest is not a regular bundle member")
        stream = archive.extractfile(manifest_member)
        if stream is None:
            raise InstallerError("manifest cannot be read")
        with stream:
            manifest = validate_manifest(json.load(stream))
    if manifest["board"] != target:
        raise InstallerError("install manifest and selected target mismatch")
    if manifest["release"] != release_tag:
        raise InstallerError("release tag does not match bundle manifest")
    expected = {
        bundle.name,
        f"{prefix}-installer.py",
        f"{prefix}-ota-public-key.hex",
        f"{prefix}-release-notes.md",
        manifest["boot"]["name"],
    }
    for feature in manifest["features"]:
        expected.update((feature["payload"]["name"], feature["manifest"]["name"]))
    ota_asset = release_dir / f"{prefix}.ota.tar"
    if ota_asset.exists():
        _safe_regular(ota_asset)
        expected.add(ota_asset.name)
    records = _checksums(checksums, None)
    optional = {
        f"libreecho-{TARGET_INDEX[target]['release_slug']}-dev.ota.tar",
        f"{prefix}-build.json",
        f"{prefix}-run-one-shot.sh",
    }
    if release_suffix(release_tag).startswith(("nightly-", "build-")):
        optional.update({f"{prefix}-build.json", f"{prefix}-verification.txt", f"{prefix}-run-one-shot.sh"})
    if release_suffix(release_tag).startswith("v"):
        optional.add(f"libreecho-{TARGET_INDEX[target]['release_slug']}-stable.ota.tar")
    optional |= _v2_metadata_assets(release_dir, prefix, release_tag)
    unexpected = set(records) - expected - optional
    if not expected.issubset(records) or unexpected:
        raise InstallerError("checksum inventory mismatch")
    for name, digest in records.items():
        candidate = release_dir / name
        _safe_regular(candidate)
        if _sha256(candidate) != digest:
            raise InstallerError(f"checksum mismatch: {name}")
    cache = cache_root / release_tag
    downloads = cache / "downloads"
    # Continuation must revalidate the same complete release inventory, including
    # optional checksum-covered metadata, even after a local source disappears.
    if release_dir.resolve() != downloads.resolve():
        for name in records:
            _copy_atomic(release_dir / name, downloads / name)
        _copy_atomic(checksums, downloads / checksums.name)
    _verify_bundle(downloads / bundle.name, manifest, cache / "bundle")
    return manifest, downloads / bundle.name


def install(
    release_dir: Path | str,
    cache_root: Path | str = Path.home() / ".cache/libreecho-installer",
    state_root: Path | str = Path.home() / ".local/state/libreecho-installer",
    install_id: str = "default",
    release_tag: str | None = None,
) -> dict[str, str]:
    release_dir = Path(release_dir)
    cache_root = Path(cache_root)
    state_root = Path(state_root)
    if release_tag is None:
        raise InstallerError("release tag is required")
    cache_root.mkdir(parents=True, exist_ok=True)
    lock_path = cache_root / ".lock"
    with lock_path.open("w") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise InstallerError("another installer is already running") from error
        manifest, bundle = _prepare(release_dir, cache_root, release_tag)
        state = {"phase": PHASE, "release": manifest["release"], "bundle_sha256": _sha256(bundle)}
        _write_state(_state_path(state_root, install_id), state)
        return state


def one_shot(
    release_dir: Path | str | None,
    amonet_zip: Path | str | None,
    *,
    release_repository: str = RELEASE_REPOSITORY,
    download_root: Path | str = Path.home() / ".cache/libreecho-installer/downloads",
    cache_root: Path | str = Path.home() / ".cache/libreecho-installer",
    state_root: Path | str = Path.home() / ".local/state/libreecho-installer",
    install_id: str = "default",
    release_tag: str,
    fastboot_bin: str = "fastboot",
    adb_bin: str = "adb",
    fastboot_serial: str = "auto",
    slots: str = "both",
    local_port: int = 18080,
    brick_timeout: float = 120,
    fastboot_timeout: float = 120,
    adb_timeout: float = 180,
    open_browser: bool = True,
    execute_hardware: bool = False,
    install_host_deps: bool = False,
    lidar_backup_dir: Path | str | None = None,
    build_lidar_chain: bool = False,
    lidar_preloader: Path | str | None = None,
    allow_unaccepted_target: bool = False,
    emulator_root: Path | str | None = None,
    emulator_kernel: Path | str | None = None,
    emulator_initramfs: Path | str | None = None,
    setup: dict[str, Any] | None = None,
    target: str | None = None,
    wait_for_setup: bool = False,
    reinstall: bool = False,
) -> dict[str, str]:
    """Unlock with the pinned fastbrick payload, install boot payloads, and open first-boot setup.

    ``reinstall`` is the explicit, destructive path for a unit that already has
    (part of) an installation: the saved state is archived, userdata is
    reformatted and both boot slots are rewritten. It never sends the brick
    again and never discards an unresolved brick marker.
    """
    # The owner's preloader is checked before anything else runs.
    if lidar_preloader is not None:
        lidar_verified_preloader_file(lidar_preloader)
    if not execute_hardware:
        raise InstallerError("one-shot requires --execute-hardware")
    if slots not in {"a", "b", "both"}:
        raise InstallerError("slots must be a, b, or both")
    adb_forward_command(adb_bin, fastboot_serial, local_port)
    cache_root = Path(cache_root)
    state_root = Path(state_root)
    cache_root.mkdir(parents=True, exist_ok=True)
    if emulator_root is not None:
        emulator_root = Path(emulator_root)
        tool = emulator_root / "emulator_tool.py"
        _safe_regular(tool)
        if emulator_kernel is None or emulator_initramfs is None:
            raise InstallerError("emulator mode requires --emulator-kernel and --emulator-initramfs")
        fastboot_bin = str(emulator_root / "mock-fastboot")
        adb_bin = str(emulator_root / "mock-adb")
        require_host_commands("bash", str(tool))
    else:
        require_host_commands(fastboot_bin, adb_bin)
        fastboot_bin = prepare_fastboot_tools(
            fastboot_bin, cache_root, install_host_deps=install_host_deps
        )
    state_root = Path(state_root)
    cache_root.mkdir(parents=True, exist_ok=True)
    lock_path = cache_root / ".lock"
    with lock_path.open("w") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise InstallerError("another installer is already running") from error
        if not release_tag:
            raise InstallerError("one-shot requires --release-tag")
        target_override = target
        if target is None and reinstall and emulator_root is None and not fastboot_devices_safe(fastboot_bin):
            raise InstallerError("--reinstall from a running device needs --target (run-one-shot.sh reads it from saved state)")
        if target is None:
            devices = fastboot_devices(fastboot_bin)
            if len(devices) != 1:
                raise InstallerError("no unambiguous stock fastboot identity available; specify --target for BROM/cross-flashed LK")
            target = verify_fastboot_product(fastboot_bin, select_fastboot_serial(fastboot_bin, fastboot_serial))
        if target not in TARGET_INDEX:
            raise InstallerError("unknown target")
        require_target_hardware_acceptance(target, allow_unaccepted=allow_unaccepted_target)
        _require_lidar_pyusb(target)
        if release_dir is None:
            release_dir = download_release(release_tag, release_repository, download_root, target)
        else:
            release_dir = Path(release_dir)
        manifest, bundle = _prepare(release_dir, cache_root, release_tag, target)
        boot = cache_root / release_tag / "bundle" / manifest["boot"]["name"]
        validate_public_boot_image(boot, manifest["boot"]["sha256"], target)
        state_path = _state_path(state_root, install_id)
        bundle_sha = _sha256(bundle)
        # Durable state is never discarded by a fresh run. An unresolved brick marker (any release
        # or bundle) and any completed or partly completed installation require explicit
        # continuation. A new --install-id is the only explicit intent for a separate installation.
        previous_serial: str | None = None
        reinstalling = False
        if state_path.exists():
            previous = _read_state(state_path)
            if previous["phase"] in UNRECONCILED_BRICK_PHASES:
                raise InstallerError(
                    f"install {install_id} has an unresolved brick marker ({previous['phase']}) for "
                    f"release {previous['release']}; run continue-one-shot to reconcile it. A fresh one-shot "
                    "will not discard it and will not re-send the brick."
                )
            if previous["phase"] != "RELEASE_READY" and not reinstall:
                raise InstallerError(
                    f"install {install_id} already has a {previous['phase']} installation for "
                    f"{previous['release']}; run continue-one-shot for the same release, or one-shot with "
                    "--reinstall to erase userdata and install this release again"
                )
            if reinstall and previous["phase"] != "RELEASE_READY":
                previous_serial = previous.get("device_serial")
                if (previous_serial and fastboot_serial != "auto" and fastboot_serial != previous_serial):
                    raise InstallerError(
                        f"install {install_id} belongs to another device; use a new --install-id for this one")
                reinstalling = True
                archived = archive_install_state(state_path)
                print(f"REINSTALL: previous {previous['phase']} state for {previous['release']} archived as "
                      f"{archived.name}; userdata will be erased and both boot slots rewritten.", flush=True)
        elif reinstall:
            print("REINSTALL: no saved state for this install id; continuing as a normal one-shot.", flush=True)
        if reinstall and emulator_root is None:
            enter_fastboot_for_reinstall(adb_bin, fastboot_bin,
                                         previous_serial if fastboot_serial == "auto" and previous_serial
                                         else fastboot_serial,
                                         fastboot_timeout)
            if fastboot_serial == "auto" and previous_serial:
                fastboot_serial = previous_serial
        _write_state(state_path, {"phase": "RELEASE_READY", "board": target, "release": release_tag, "bundle_sha256": bundle_sha, "userdata_formatted": False})
        serial: str | None = None
        if emulator_root is not None:
            emulator_root = Path(emulator_root)
            tool = emulator_root / "emulator_tool.py"
            _safe_regular(tool)
            os.environ["LIBREECHO_EMULATOR_ROOT"] = str(emulator_root)
            os.environ["LIBREECHO_EMULATOR_BOOT"] = str(boot)
            if emulator_kernel is None or emulator_initramfs is None:
                raise InstallerError("emulator mode requires --emulator-kernel and --emulator-initramfs")
            os.environ["LIBREECHO_EMULATOR_KERNEL"] = str(emulator_kernel)
            os.environ["LIBREECHO_EMULATOR_INITRAMFS"] = str(emulator_initramfs)
            for name, mode in (("mock-fastboot", "mock-fastboot"), ("mock-adb", "mock-adb")):
                wrapper = emulator_root / name
                wrapper.write_text(f'#!/bin/sh\nexport LIBREECHO_EMULATOR_TOOL={mode}\nexec "{tool}" "$@"\n', encoding="utf-8")
                wrapper.chmod(0o755)
            fastboot_bin = str(emulator_root / "mock-fastboot")
            adb_bin = str(emulator_root / "mock-adb")
            _run_command([str(tool)], brick_timeout)
        else:
            if target == "lidar" and lidar_bootchain_required(fastboot_bin, fastboot_serial):
                # A stock Lidar has no fastboot path to Kaeru; the chain's BROM
                # flow is the only way in. The chain is built here from this
                # unit's own lk_a and tee1 after the backup.
                if not build_lidar_chain:
                    raise InstallerError(
                        "this Lidar unit is still on the stock boot chain; pass "
                        "--build-lidar-chain to build Kaeru, Koboreru and the "
                        "preloader here from this unit's own stock lk_a and tee1. "
                        "A unit already on Kaeru needs no option."
                    )
                # Backup and restore drill come before the chain writer's first
                # write; the same gate order as the lab flow. The backup holds
                # this unit's own stock lk_a/tee1 donors and stays on the host.
                backup_root = (Path(lidar_backup_dir) if lidar_backup_dir is not None
                               else default_lidar_backup_dir(state_root, install_id))
                # The BROM tools must exist before the backup reads the unit;
                # the images are patched from that backup afterwards.
                chain_dir = default_lidar_chain_dir(state_root, install_id)
                lidar_prepare_chain_tools(chain_dir)
                validate_lidar_chain_tools(chain_dir)
                lidar_backup_and_drill(chain_dir, backup_root, preloader=lidar_preloader)
                lidar_build_chain_images(chain_dir, backup_root, preloader=lidar_preloader)
                validate_lidar_chain(chain_dir)
                install_lidar_chain(
                    chain_dir, backup_dir=backup_root,
                    fastboot_bin=fastboot_bin, fastboot_serial=fastboot_serial,
                    fastboot_timeout=fastboot_timeout,
                )
            serial = select_fastboot_serial(fastboot_bin, fastboot_serial)
            verify_fastboot_product(fastboot_bin, serial, target, target_override)
            plan = plan_fastbrick(fastboot_bin, serial, target, amonet_zip, cache_root)
            if plan is not None and reinstalling:
                raise InstallerError(
                    "--reinstall found a locked bootloader without Kaeru; it never sends the brick payload. "
                    "Run continue-one-shot, or report this device state")
            if plan is not None:
                lk_build, staged = plan
                payload_sha = _sha256(staged)
                # Only the brick uses the reviewed, hash-pinned packaged fastboot; the system
                # binary still handles the formatter and normal flashes. Staging happens before
                # the latch, so a staging failure sends nothing.
                if amonet_zip is None:
                    raise InstallerError("a fastbrick plan requires the pinned Amonet archive")
                brick_fastboot = str(stage_amonet_host_fastboot(Path(amonet_zip), target, Path(cache_root)))
                # Device-bound latch first: refuses any second brick to this unit, whatever install-id.
                claim_brick_latch(state_root, serial, target, release_tag, bundle_sha)
                # Durable latch: written and fsynced before the first brick byte leaves.
                _write_state(state_path, {"phase": "BRICK_SUBMITTED", "release": release_tag, "bundle_sha256": bundle_sha,
                                          "board": target, "device_serial": serial, "payload_sha256": payload_sha,
                                          "userdata_formatted": False})
                print(f"FASTBOOT STAGE: sending pinned fastbrick payload for LK build {lk_build}.", flush=True)
                outcome = brick_fastboot_payload(brick_fastboot, serial, staged, brick_timeout)
                # Always "unknown": the send is never proof of success. Reconcile from device facts
                # within the bounded handoff; on failure the BRICK_SUBMITTED latch is retained.
                print("FASTBOOT STAGE: brick outcome unknown; reconciling from device facts without re-sending.", flush=True)
                try:
                    handoff_serial = wait_for_post_brick_fastboot(
                        fastboot_bin, adb_bin, serial, target, fastboot_timeout, override=target_override)
                except InstallerError as error:
                    raise InstallerError(
                        f"{error}; brick outcome unknown; not re-sending the brick; "
                        "run continue-one-shot to reconcile from device facts"
                    ) from error
                confirm_post_brick_identity(fastboot_bin, serial, handoff_serial, target, target_override)
        bound = {"device_serial": serial} if serial else {}
        _write_state(state_path, {"phase": "AMONET_HANDOFF", "release": release_tag, "bundle_sha256": bundle_sha,
                                  "board": target, **bound})
        if slots not in {"a", "b", "both"}:
            raise InstallerError("slots must be a, b, or both")
        selected = ("a", "b") if slots == "both" else (slots,)
        print("FASTBOOT STAGE: waiting for the unlocked fastboot device.", flush=True)
        serial = wait_for_fastboot_serial(fastboot_bin, fastboot_serial, fastboot_timeout)
        print(f"FASTBOOT STAGE: detected device {serial}; starting validated fastboot operations.", flush=True)
        _write_state(state_path, {"phase": "AMONET_HANDOFF", "release": release_tag,
                                  "bundle_sha256": bundle_sha, "userdata_formatted": False,
                                  "device_serial": serial, "slots": slots})
        verify_fastboot_product(fastboot_bin, serial, target, target_override)
        # The geometry proof is read-only; run it first so a unit on the wrong
        # chain is refused before its userdata is formatted.
        print("FASTBOOT STAGE: verifying boot payload partition geometry.", flush=True)
        _verify_fastboot_payload_geometry(fastboot_bin, serial, target)
        format_userdata_in_fastboot(fastboot_bin, serial, fastboot_timeout, target)
        _write_state(state_path, {"phase": "AMONET_HANDOFF", "release": release_tag, "bundle_sha256": bundle_sha, "userdata_formatted": True})
        _write_state(state_path, {"phase": "FASTBOOT_READY", "release": release_tag, "bundle_sha256": bundle_sha})
        for slot in selected:
            print(f"FASTBOOT STAGE: flashing verified boot payload to boot_{slot}.", flush=True)
            _flash_fastboot_partition(fastboot_bin, serial, f"boot_{slot}", boot,
                                      fastboot_timeout, target)
        _write_state(state_path, {"phase": "BOOT_WRITTEN", "release": release_tag, "bundle_sha256": bundle_sha})
        print("FASTBOOT STAGE: rebooting into the installed LibreEcho boot image.", flush=True)
        reboot_to_installed_system(fastboot_bin, serial, fastboot_timeout)
        print("FASTBOOT STAGE: waiting for ADB after reboot.", flush=True)
        wait_for_first_boot_adb(adb_bin, serial, adb_timeout, release_tag, slots)
        print("ADB STAGE: device online; collecting read-only post-bring-up diagnostics.", flush=True)
        collect_adb_diagnostics(adb_bin, serial, min(adb_timeout, 30), "post-ADB bring-up")
        _write_state(state_path, {"phase": "ADB_READY", "release": release_tag, "bundle_sha256": bundle_sha})
        print("PAYLOAD STAGE: verifying boot_a_x and boot_b_x readback.", flush=True)
        for slot in selected:
            verify_adb_payload_readback(adb_bin, serial, slot, manifest["boot"]["sha256"], adb_timeout, target)
        _write_state(state_path, {"phase": "READBACK_VERIFIED", "release": release_tag, "bundle_sha256": bundle_sha})
        print("PAYLOAD STAGE: beginning verified feature payload staging.", flush=True)
        try:
            stage_device_features(adb_bin, serial, cache_root, manifest, adb_timeout)
        except InstallerError:
            print("PAYLOAD STAGE: failed; collecting read-only ADB diagnostics.", flush=True)
            collect_adb_diagnostics(adb_bin, serial, min(adb_timeout, 30), "feature staging failure")
            raise
        _write_state(state_path, {"phase": "FEATURES_STAGED", "release": release_tag, "bundle_sha256": bundle_sha})
        return _complete_install(adb_bin, serial, cache_root, release_dir, manifest, target, setup, adb_timeout,
                                 local_port, open_browser, state_path, release_tag, bundle_sha, wait_for_setup)


def _fastboot_partition_size(fastboot_bin: str, serial: str, partition: str) -> int | None:
    """Return the advertised size, or None when LK reports the partition as absent.

    LK answers an unknown partition with an empty value. The value must be read
    from the same line only: a whitespace-spanning match would consume the next
    line and parse e.g. "Finished" as 0xf.
    """
    result = _run_command([fastboot_bin, "-s", serial, "getvar", f"partition-size:{partition}"], 20, check=False)
    output = f"{result.stdout}\n{result.stderr}"
    match = re.search(rf"^(?:\(bootloader\)\s*)?partition-size:{re.escape(partition)}:[ \t]*(\S*)[ \t]*$",
                      output, re.IGNORECASE | re.MULTILINE)
    if match is None:
        raise InstallerError(f"fastboot did not report partition size: {partition}")
    value = match.group(1)
    if not value:
        return None
    if not re.fullmatch(r"(?:0x)?[0-9a-fA-F]+", value):
        raise InstallerError(f"fastboot reported a malformed partition size for {partition}: {value!r}")
    return int(value, 16)


_KAERU_X_GPT_FIX_STEPS = (
    "Convert only the partition table with the Kaeru migration kit "
    "(tools/radar-kaeru-migration), using a kit that includes the issue #325 reboot guard "
    "(LibreEcho #327; older kits reboot through the old OS and leave the unit unable to boot), "
    "with LibreEcho running and ADB connected: first ./migrate.sh -s SERIAL --gpt-fix --dry-run, "
    "then ./migrate.sh -s SERIAL --gpt-fix --verify, which ends with the unit in Kaeru fastboot. "
    "Keep it there and rerun one-shot with --reinstall and a new --install-id from fastboot. "
    "Do not use adb to reboot the running old LibreEcho to bootloader or fastboot, and do not boot "
    "it again after the kit: the old OS overwrites the Kaeru chain in expdb (issue #325). "
    "This applies to the Echo 2nd Gen (radar_puffin) and the Echo Dot (biscuit); on an Echo Dot "
    "never run the kit's full boot-chain migration, which is for the Echo 2nd Gen only."
)


def _refuse_kaeru_on_legacy_x_layout(fastboot_bin: str, serial: str, target: str | None) -> None:
    """Stop before any write when the `_x` stores sit behind a Kaeru LK (issue #378).

    Only legacy Amonet redirects `flash boot_X` into `boot_X_x`. Kaeru resolves the
    name boot_X, which on this table is the ~110 MiB wrapper (p17/p18), so the image
    would boot from the wrapper while bootctl, OTA and the readback use p10/p11.
    A stock-LK refusal of `oem kaeru-version` is the legacy chain; anything that is
    not a clear refusal fails closed.
    """
    try:
        kaeru = identify_kaeru(fastboot_bin, serial)
    except InstallerError as error:
        raise InstallerError(
            "boot payload partitions are the legacy _x layout, but whether this unit runs the Kaeru "
            "chain could not be determined (oem kaeru-version gave no clear answer); nothing was "
            "written, refusing to flash boot_a/boot_b") from error
    if kaeru is None:
        return
    board = {"radar_puffin": "Echo 2nd Gen (radar_puffin)", "biscuit": "Echo Dot (biscuit)"}.get(
        target or "", target or "this unit")
    raise InstallerError(
        f"{board} runs the Kaeru chain ({kaeru}) on the legacy _x partition table. Kaeru has no _x "
        "redirect, so flash boot_a/boot_b would write the old p17/p18 wrappers instead of "
        f"boot_a_x/boot_b_x. Nothing was written. {_KAERU_X_GPT_FIX_STEPS}")


def _verify_fastboot_payload_geometry(fastboot_bin: str, serial: str, target: str | None = None) -> str:
    """Prove which reviewed chain is present before `flash boot_X` is issued.

    The 16 MiB OS store is the same device node on both chains; only the name
    differs. Legacy Amonet redirects `flash boot_X` into `boot_X_x` and keeps the
    ~110 MiB wrapper in boot_X. The pinned Kaeru chain has no _x stores and
    boot_X *is* the 16 MiB store. The `_x` layout behind a Kaeru LK has no
    redirect and is refused. Anything else fails closed.
    """
    sizes = {name: _fastboot_partition_size(fastboot_bin, serial, name)
             for name in ("boot_a_x", "boot_b_x", "boot_a", "boot_b")}
    stores_x = (sizes["boot_a_x"], sizes["boot_b_x"])
    if TARGET_PIN_RULES.get(target) == "already-converted" and stores_x != (None, None):
        raise InstallerError(
            f"{target} has no legacy _x boot stores; this unit reports {sizes}, "
            "so it is not the expected Kaeru GPT. Nothing was written."
        )
    if stores_x == (BOOT_BYTES, BOOT_BYTES):
        # Legacy redirect chain: boot_a/boot_b must be the larger wrapper, never a store.
        wrappers = (sizes["boot_a"], sizes["boot_b"])
        if not all(size is not None and size > BOOT_BYTES for size in wrappers):
            raise InstallerError(f"legacy Amonet layout has unexpected wrapper geometry: {sizes}")
        _refuse_kaeru_on_legacy_x_layout(fastboot_bin, serial, target)
        return "amonet"
    if stores_x == (None, None) and (sizes["boot_a"], sizes["boot_b"]) == (BOOT_BYTES, BOOT_BYTES):
        return "pinned"
    raise InstallerError(f"boot payload partitions match no reviewed layout: {sizes}")


def archive_install_state(state_path: Path) -> Path:
    """Keep a superseded state file next to the new one; never delete installer evidence."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    archived = state_path.with_name(f"{state_path.name}.before-reinstall-{stamp}")
    index = 1
    while archived.exists():
        archived = state_path.with_name(f"{state_path.name}.before-reinstall-{stamp}-{index}")
        index += 1
    os.replace(state_path, archived)
    return archived


def enter_fastboot_for_reinstall(adb_bin: str, fastboot_bin: str, requested: str, timeout: float) -> None:
    """Bring an installed, running unit to fastboot for --reinstall; no-op if already there.

    Uses the same reviewed ``adb reboot bootloader`` request as userdata repair
    (bootctl writes Kaeru's one-shot command to misc only). A device that is not
    unique and bound is never selected. On an image from before Platform #209 that
    request makes /init write FASTBOOT_PLEASE to expdb, which destroys a Kaeru chain
    (issue #325); such an image is rebooted only when expdb provably holds a legacy
    Amonet chain, and otherwise the user is sent to the manual fastboot route.
    """
    present = fastboot_devices_safe(fastboot_bin)
    if (requested == "auto" and len(present) == 1) or (requested != "auto" and requested in present):
        return
    if requested == "auto" and present:
        raise InstallerError("several fastboot devices are present; pass --fastboot-serial")
    serial = select_adb_serial(adb_bin, requested)
    _refuse_unsafe_reinstall_reboot(adb_bin, serial)
    print(f"REINSTALL: running LibreEcho device {serial} found; requesting a reboot to fastboot.", flush=True)
    _run_command([adb_bin, "-s", serial, "reboot", "bootloader"], 20, check=False)
    try:
        wait_for_fastboot_serial(fastboot_bin, serial, timeout,
                                 notice="REINSTALL: waiting for the device to enter fastboot.")
    except InstallerError as error:
        raise InstallerError(
            f"{error}; the device did not enter fastboot by itself. Enter fastboot manually "
            "(see the install guide) and run the same --reinstall command again"
        ) from error


def resume_completed_transport(fastboot_bin: str, adb_bin: str, serial: str, target: str, timeout: float) -> None:
    """Return a bound, completed installation from fastboot to system without writes."""
    if serial in adb_devices_safe(adb_bin):
        return
    if serial not in fastboot_devices_safe(fastboot_bin):
        raise InstallerError("saved device is absent from ADB and fastboot; refusing to select another device")
    verify_fastboot_product(fastboot_bin, serial, target, None)
    if fastboot_getvar(fastboot_bin, serial, "unlock_status").strip().lower() not in {"true", "unlocked", "yes", "1"}:
        raise InstallerError("completed installation is on a locked bootloader; refusing resume")
    print("RESUME STAGE: verified bound fastboot device; returning to installed system without writes.", flush=True)
    # Kaeru's persistent mode marker survives a reboot. Continue boots the
    # selected slot directly and does not write or clear any partition.
    _run_command([fastboot_bin, "-s", serial, "continue"], 30, check=False)
    wait_for_transport([adb_bin, "-s", serial, "get-state"], "device", timeout, "ADB")


def continue_one_shot(
    *,
    cache_root: Path | str,
    state_root: Path | str,
    install_id: str,
    release_tag: str,
    fastboot_bin: str,
    adb_bin: str,
    fastboot_serial: str,
    slots: str,
    fastboot_timeout: float,
    adb_timeout: float,
    local_port: int,
    open_browser: bool,
    execute_hardware: bool,
    repair_userdata: bool = False,
    install_host_deps: bool = False,
    target: str | None = None,
    setup: dict[str, Any] | None = None,
    wait_for_setup: bool = False,
) -> dict[str, str]:
    if not execute_hardware:
        raise InstallerError("continuation requires --execute-hardware")
    cache_root = Path(cache_root)
    cache_root.mkdir(parents=True, exist_ok=True)
    with (cache_root / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise InstallerError("another installer is already running") from error
        state_path = _state_path(Path(state_root), install_id)
        state = _read_state(state_path)
        if not isinstance(release_tag, str) or not RELEASE.fullmatch(release_tag):
            raise InstallerError("invalid continuation release tag")
        if state["release"] != release_tag:
            raise InstallerError(
                f"continuation release tag does not match saved state: {release_tag} != {state['release']}; "
                "to install the newer release over this unit run one-shot with --reinstall (erases userdata)"
            )
        if state["phase"] not in {"AMONET_HANDOFF", "FASTBOOT_READY", "BOOT_WRITTEN", "ADB_READY",
                                  "READBACK_VERIFIED", "FEATURES_STAGED", "WEBUI_FORWARDED",
                                  "SETUP_DELIVERED", "INSTALL_COMPLETE",
                                  "BRICK_SUBMITTED", "AMONET_VERIFIED"}:
            raise InstallerError(f"cannot continue before Amonet handoff: {state['phase']}")
        bound_serial = state.get("device_serial")
        if bound_serial:
            if fastboot_serial not in {"auto", bound_serial}:
                raise InstallerError("requested device does not match the saved installation")
            fastboot_serial = bound_serial
        elif fastboot_serial == "auto":
            raise InstallerError("legacy state has no device binding; specify the original --fastboot-serial")
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", fastboot_serial):
            raise InstallerError("invalid continuation device serial")
        if "slots" in state and state["slots"] != slots:
            raise InstallerError("requested slots do not match the saved installation")
        adb_forward_command(adb_bin, fastboot_serial, local_port)
        release = state["release"]
        cache_root = Path(cache_root)
        release_sources = cache_root / "downloads" / release
        # Prefer a populated source directory. An empty leftover must not shadow the
        # verified cache under cache/<release>/downloads.
        populated = release_sources.is_dir() and any(release_sources.iterdir())
        if not populated:
            release_sources = cache_root / release / "downloads"
        saved_target = state.get("board", "radar_puffin")
        if target is not None and target != saved_target:
            raise InstallerError("continuation target differs from saved installation")
        manifest, bundle = _prepare(release_sources, cache_root, release, saved_target)
        if _sha256(bundle) != state["bundle_sha256"]:
            raise InstallerError("cached bundle hash changed since Amonet handoff")
        boot = cache_root / release / "bundle" / manifest["boot"]["name"]
        validate_public_boot_image(boot, manifest["boot"]["sha256"], saved_target)
        if slots not in {"a", "b", "both"}:
            raise InstallerError("slots must be a, b, or both")
        selected = ("a", "b") if slots == "both" else (slots,)
        phase = state["phase"]
        userdata_formatted = state.get("userdata_formatted", False)
        staged = phase in {"FEATURES_STAGED", "WEBUI_FORWARDED", "SETUP_DELIVERED", "INSTALL_COMPLETE"}
        if staged and not userdata_formatted:
            raise InstallerError("completed staging lacks userdata-format evidence; refusing destructive repair")
        needs_repair = phase in {"BOOT_WRITTEN", "ADB_READY", "READBACK_VERIFIED"} and not userdata_formatted
        require_host_commands(adb_bin)
        if staged:
            bound_serial = state.get("device_serial") or (fastboot_serial if fastboot_serial != "auto" else None)
            if not bound_serial:
                raise InstallerError("completed installation lacks a device binding")
            resume_completed_transport(fastboot_bin, adb_bin, bound_serial, saved_target, adb_timeout)
        # `BOOT_WRITTEN` is saved immediately before `fastboot reboot`. If the
        # installer exited before that reboot completed, the device is still in
        # fastboot and an ADB-only resume can never recover it. Probe for a
        # still-present fastboot device so the pending reboot is issued before
        # falling through to the ADB path; when fastboot is unavailable, keep the
        # existing ADB-only behaviour.
        fastboot_waiting = False
        if (phase == "BOOT_WRITTEN" and userdata_formatted
                and (shutil.which(fastboot_bin) is not None or Path(fastboot_bin).is_file())):
            try:
                fastboot_serials_present = fastboot_devices(fastboot_bin)
            except InstallerError:
                fastboot_serials_present = []
            # Only the requested target counts as the pending reboot. An
            # unrelated device sitting in fastboot must not divert this resume
            # into `select_fastboot_serial`, which would then fail for the saved
            # serial even though the saved device is already reachable in ADB.
            if fastboot_serial == "auto":
                fastboot_waiting = len(fastboot_serials_present) == 1
            else:
                fastboot_waiting = fastboot_serial in fastboot_serials_present
        if phase in UNRECONCILED_BRICK_PHASES:
            # A brick was submitted (or may have been). Its outcome is unknown, so it is
            # never re-sent. Continue only once the bound device answers as the expected
            # product with an unlocked bootloader; otherwise stop with an actionable message.
            if not state.get("device_serial") and fastboot_serial == "auto":
                raise InstallerError("unreconciled brick has no device binding; not re-sending the brick")
            require_host_commands("bash", fastboot_bin)
            fastboot_bin = prepare_fastboot_tools(fastboot_bin, cache_root, install_host_deps=install_host_deps)
            try:
                wait_for_post_brick_fastboot(fastboot_bin, adb_bin, fastboot_serial, saved_target, fastboot_timeout, override=target)
            except InstallerError as error:
                raise InstallerError(f"{error}; not re-sending the brick") from error
            _write_state(state_path, {**state, "phase": "AMONET_HANDOFF", "device_serial": fastboot_serial, "slots": slots})
            phase = "AMONET_HANDOFF"
            state = _read_state(state_path)
        if (phase in {"AMONET_HANDOFF", "FASTBOOT_READY"}
                or (needs_repair and repair_userdata) or fastboot_waiting):
            require_host_commands("bash", fastboot_bin)
            fastboot_bin = prepare_fastboot_tools(
                fastboot_bin, cache_root, install_host_deps=install_host_deps
            )
        if needs_repair:
            if not repair_userdata:
                raise InstallerError(
                    "saved run reached ADB before userdata was formatted; "
                    "rerun continue-one-shot with --repair-userdata to perform "
                    "the explicit fastboot userdata format before feature staging"
                )
            serial = select_adb_serial(adb_bin, fastboot_serial)
            _write_state(state_path, {**state, "device_serial": serial, "slots": slots})
            print(
                f"RECOVERY STAGE: exact ADB device {serial} selected; "
                "rebooting to fastboot to repair userdata.",
                flush=True,
            )
            _run_command([adb_bin, "-s", serial, "reboot", "bootloader"], 20)
            print("FASTBOOT STAGE: waiting for the repaired device.", flush=True)
            fastboot = wait_for_fastboot_serial(fastboot_bin, fastboot_serial, fastboot_timeout)
            print(f"FASTBOOT STAGE: detected device {fastboot}; formatting userdata.", flush=True)
            verify_fastboot_product(fastboot_bin, fastboot, saved_target, target)
            format_userdata_in_fastboot(fastboot_bin, fastboot, fastboot_timeout, saved_target)
            _write_state(state_path, {"phase": "READBACK_VERIFIED", "release": release, "bundle_sha256": state["bundle_sha256"], "userdata_formatted": True})
            print("FASTBOOT STAGE: rebooting after userdata repair.", flush=True)
            reboot_to_installed_system(fastboot_bin, fastboot, fastboot_timeout)
            print("ADB STAGE: waiting for ADB after userdata repair.", flush=True)
            wait_for_transport([adb_bin, "-s", fastboot, "get-state"], "device", adb_timeout, "ADB")
            serial = select_adb_serial(adb_bin, fastboot)
            collect_adb_diagnostics(adb_bin, serial, min(adb_timeout, 30), "post-userdata repair")
            for slot in selected:
                verify_adb_payload_readback(adb_bin, serial, slot, manifest["boot"]["sha256"], adb_timeout, saved_target)
            _write_state(state_path, {"phase": "READBACK_VERIFIED", "release": release, "bundle_sha256": state["bundle_sha256"], "userdata_formatted": True})
        elif phase in {"AMONET_HANDOFF", "FASTBOOT_READY"}:
            print("FASTBOOT STAGE: waiting for the unlocked fastboot device.", flush=True)
            serial = wait_for_fastboot_serial(fastboot_bin, fastboot_serial, fastboot_timeout)
            print(f"FASTBOOT STAGE: detected device {serial}; starting validated fastboot operations.", flush=True)
            _write_state(state_path, {**state, "device_serial": serial, "slots": slots})
            verify_fastboot_product(fastboot_bin, serial, saved_target, target)
            if not userdata_formatted and phase == "FASTBOOT_READY" and not repair_userdata:
                raise InstallerError("FASTBOOT_READY lacks userdata-format evidence; explicit --repair-userdata is required")
            # Read-only geometry/chain proof first: a refusal leaves userdata unformatted too.
            print("FASTBOOT STAGE: verifying boot payload partition geometry.", flush=True)
            _verify_fastboot_payload_geometry(fastboot_bin, serial, saved_target)
            if not userdata_formatted:
                format_userdata_in_fastboot(fastboot_bin, serial, fastboot_timeout, saved_target)
            _write_state(state_path, {"phase": "AMONET_HANDOFF", "release": release, "bundle_sha256": state["bundle_sha256"], "userdata_formatted": True})
            _write_state(state_path, {"phase": "FASTBOOT_READY", "release": release, "bundle_sha256": state["bundle_sha256"]})
            for slot in selected:
                print(f"FASTBOOT STAGE: flashing verified boot payload to boot_{slot}.", flush=True)
                _flash_fastboot_partition(fastboot_bin, serial, f"boot_{slot}", boot,
                                          fastboot_timeout, saved_target)
            _write_state(state_path, {"phase": "BOOT_WRITTEN", "release": release, "bundle_sha256": state["bundle_sha256"]})
            print("FASTBOOT STAGE: rebooting into the installed LibreEcho boot image.", flush=True)
            reboot_to_installed_system(fastboot_bin, serial, fastboot_timeout)
            print("FASTBOOT STAGE: waiting for ADB after reboot.", flush=True)
            wait_for_first_boot_adb(adb_bin, serial, adb_timeout, release, slots)
            print("ADB STAGE: device online; collecting read-only post-bring-up diagnostics.", flush=True)
            collect_adb_diagnostics(adb_bin, serial, min(adb_timeout, 30), "post-ADB bring-up")
            _write_state(state_path, {"phase": "ADB_READY", "release": release, "bundle_sha256": state["bundle_sha256"]})
            print("PAYLOAD STAGE: verifying boot_a_x and boot_b_x readback.", flush=True)
            for slot in selected:
                verify_adb_payload_readback(adb_bin, serial, slot, manifest["boot"]["sha256"], adb_timeout, saved_target)
            _write_state(state_path, {"phase": "READBACK_VERIFIED", "release": release, "bundle_sha256": state["bundle_sha256"]})
            print("PAYLOAD STAGE: beginning verified feature payload staging.", flush=True)
        else:
            if fastboot_waiting:
                print(
                    "FASTBOOT STAGE: device is still in fastboot after BOOT_WRITTEN; "
                    "issuing the pending reboot.",
                    flush=True,
                )
                pending_serial = select_fastboot_serial(fastboot_bin, fastboot_serial)
                reboot_to_installed_system(fastboot_bin, pending_serial, fastboot_timeout)
                print("FASTBOOT STAGE: waiting for ADB after the pending reboot.", flush=True)
                wait_for_first_boot_adb(adb_bin, pending_serial, adb_timeout, release, slots)
            serial = select_adb_serial(adb_bin, fastboot_serial)
            _write_state(state_path, {**state, "device_serial": serial, "slots": slots})
            print(
                f"Resuming from {phase}; no further flash or reboot will be attempted ({serial}).",
                flush=True,
            )
            # State from an earlier process is not current readback evidence.
            for slot in selected:
                verify_adb_payload_readback(adb_bin, serial, slot, manifest["boot"]["sha256"], adb_timeout, saved_target)
            _write_state(state_path, {**state, "phase": phase if staged else "READBACK_VERIFIED",
                                      "device_serial": serial, "slots": slots})
        v3 = load_v3_target(release_sources, release, saved_target)
        published = phase in {"SETUP_DELIVERED", "INSTALL_COMPLETE"} or (
            staged and v3 is not None and verify_v3_generation(adb_bin, serial, v3, min(adb_timeout, 60)))
        try:
            if published:
                print("PAYLOAD STAGE: signed generation already current; leaving features untouched.", flush=True)
            elif staged:
                # Never overwrite an already configured/running feature just to reopen a forward.
                for feature in manifest["features"]:
                    _run_command([adb_bin, "-s", serial, "shell", "test", "!", "-e",
                                  f"/data/libreecho/features/{feature['name']}/staging"], adb_timeout)
                verify_device_features(adb_bin, serial, manifest, adb_timeout)
            else:
                stage_device_features(adb_bin, serial, cache_root, manifest, adb_timeout)
        except InstallerError:
            print("PAYLOAD STAGE: failed; collecting read-only ADB diagnostics.", flush=True)
            collect_adb_diagnostics(adb_bin, serial, min(adb_timeout, 30), "feature staging failure")
            raise
        if not published:
            _write_state(state_path, {"phase": "FEATURES_STAGED", "release": release,
                                      "bundle_sha256": state["bundle_sha256"]})
        return _complete_install(adb_bin, serial, cache_root, release_sources, manifest, saved_target, setup,
                                 adb_timeout, local_port, open_browser, state_path, release, state["bundle_sha256"], wait_for_setup)


def _complete_install(
    adb_bin: str, serial: str, cache_root: Path | str, release_dir: Path | str, manifest: dict[str, Any],
    target: str, setup: dict[str, Any] | None, adb_timeout: float, local_port: int, open_browser: bool,
    state_path: Path, release: str, bundle_sha: str, wait_for_setup: bool = False,
) -> dict[str, str]:
    """Publish the generation, apply CLI setup or forward the web setup page, and wait for startup-ready."""
    try:
        result = finish_install(adb_bin, serial, cache_root, release_dir, manifest, target, setup, adb_timeout)
    except InstallerError:
        # startup-ready can legitimately never arrive when an optional service
        # fails; the slot must still be confirmed or the device stops booting.
        _verify_boot_slot_best_effort(adb_bin, serial, adb_timeout)
        raise
    _verify_boot_slot_best_effort(adb_bin, serial, adb_timeout)
    if setup is not None:
        phase = "SETUP_DELIVERED" if result == "delivered" else "INSTALL_COMPLETE"
        _write_state(state_path, {"phase": phase, "release": release, "bundle_sha256": bundle_sha})
        return {"phase": phase, "release": release, "bundle_sha256": bundle_sha, "serial": serial}
    _run_command(adb_forward_command(adb_bin, serial, local_port), 20)
    url = f"http://127.0.0.1:{local_port}/setup.html"
    _write_state(state_path, {"phase": "WEBUI_FORWARDED", "release": release, "bundle_sha256": bundle_sha})
    if open_browser:
        webbrowser.open(url)
    result = {"phase": "WEBUI_FORWARDED", "release": release, "bundle_sha256": bundle_sha, "serial": serial, "url": url}
    if wait_for_setup:
        result["setup"] = supervise_setup(adb_bin, serial, local_port, open_browser)
    return result


def _verify_boot_slot_best_effort(adb_bin: str, serial: str, adb_timeout: float) -> None:
    """Run the host slot check after the final boot; never mask the install result."""
    print("BOOT SLOT: verifying the running slot is confirmed.", flush=True)
    try:
        verify_boot_slot(adb_bin, serial, adb_timeout)
    except InstallerError as error:
        print(f"BOOT SLOT: verification could not complete: {error}", flush=True)
        collect_adb_diagnostics(adb_bin, serial, min(adb_timeout, 30), "boot slot verification failure")


def reconnect_setup(
    *,
    state_root: Path | str,
    install_id: str,
    adb_bin: str = "adb",
    fastboot_serial: str = "auto",
    adb_timeout: float = 180,
    local_port: int = 18080,
    open_browser: bool = True,
    wait_for_setup: bool = True,
) -> dict[str, str]:
    """Re-attach to an installed device after a reboot during setup.

    Only checks that the saved device is online, restores the USB forward and
    reopens setup; it never flashes, formats, reboots or stages payloads.
    """
    state_path = _state_path(Path(state_root), install_id)
    if not state_path.exists():
        raise InstallerError("no saved installation; run the one-shot installer first")
    state = _read_state(state_path)
    if state["phase"] != "WEBUI_FORWARDED":
        raise InstallerError(
            f"installation stopped at {state['phase']}; use continue-one-shot instead of reconnect")
    requested = fastboot_serial if fastboot_serial != "auto" else state.get("device_serial", "auto")
    adb_forward_command(adb_bin, requested, local_port)
    if requested != "auto":
        print(f"RECONNECT: waiting for device {requested}...", flush=True)
        wait_for_transport([adb_bin, "-s", requested, "get-state"], "device", adb_timeout, "ADB")
    serial = select_adb_serial(adb_bin, requested)
    _run_command(adb_forward_command(adb_bin, serial, local_port), 20)
    url = f"http://127.0.0.1:{local_port}/setup.html"
    print(f"RECONNECT: setup page forwarded at {url}", flush=True)
    if open_browser:
        webbrowser.open(url)
    result = {"phase": "WEBUI_FORWARDED", "release": state["release"],
              "bundle_sha256": state["bundle_sha256"], "serial": serial, "url": url}
    if wait_for_setup:
        result["setup"] = supervise_setup(adb_bin, serial, local_port, open_browser)
    return result


def stage_device_features(
    adb_bin: str,
    serial: str,
    cache_root: Path | str,
    manifest: dict[str, Any],
    timeout: float = 180,
) -> None:
    cache_root = Path(cache_root)
    release = manifest["release"]
    payload_root = cache_root / release / "bundle"
    root_script = cache_root / "stage-feature-root.sh"
    root_script.write_text(ROOT_FEATURE_STAGER, encoding="utf-8")
    root_script.chmod(0o755)
    # The stager has to exist ON THE DEVICE before `adb shell sh` can run it.
    # Everything else here is pushed to /tmp first; this file was not, so the
    # shell was handed a laptop path and every feature failed to stage.
    remote_script = "/tmp/libreecho-stage-feature-root.sh"
    _run_command([adb_bin, "-s", serial, "push", str(root_script), remote_script], timeout)
    for feature in manifest["features"]:
        name = feature["name"]
        payload = payload_root / feature["payload"]["name"]
        feature_manifest = payload_root / feature["manifest"]["name"]
        _safe_regular(payload)
        _safe_regular(feature_manifest)
        for path, record in ((payload, feature["payload"]), (feature_manifest, feature["manifest"])):
            if path.stat().st_size != record["size"] or _sha256(path) != record["sha256"]:
                raise InstallerError(f"feature {name} cached {path.name} changed before staging")
        remote_payload = f"/tmp/libreecho-{name}.squashfs"
        remote_manifest = f"/tmp/libreecho-{name}.manifest.json"
        print(f"Staging feature {name} ({feature['payload']['size']} bytes)...", flush=True)
        _run_command([adb_bin, "-s", serial, "push", str(payload), remote_payload], timeout)
        _run_command([adb_bin, "-s", serial, "push", str(feature_manifest), remote_manifest], timeout)
        config = cache_root / f"stage-{name}.conf"
        config.write_text(
            f"FEATURE_ID={name}\n"
            f"PAYLOAD_SHA256={feature['payload']['sha256']}\n"
            f"PAYLOAD_SIZE={feature['payload']['size']}\n"
            f"PAYLOAD_FILE={remote_payload}\n"
            f"MANIFEST_FILE={remote_manifest}\n"
            f"MANIFEST_SHA256={feature['manifest']['sha256']}\n"
            f"MANIFEST_SIZE={feature['manifest']['size']}\n",
            encoding="ascii",
        )
        config.chmod(0o600)
        _run_command([adb_bin, "-s", serial, "push", str(config), "/tmp/libreecho-feature-stage.conf"], timeout)
        result = _run_command([adb_bin, "-s", serial, "shell", "sh", remote_script], timeout, check=False)
        if result.returncode != 0 or f"FEATURE_STAGE_OK:{name}" not in result.stdout:
            if "FEATURE_STAGE_DATA_NOT_MOUNTED" in result.stdout:
                require_device_data_mounted(adb_bin, serial, timeout)
            detail = (result.stderr or result.stdout).strip()[-500:]
            raise InstallerError(f"feature staging failed for {name}: {detail}")
        verify_device_features(adb_bin, serial, {"features": [feature]}, timeout)
        print(f"Feature {name} staged and verified.", flush=True)
        config.unlink(missing_ok=True)


def verify_device_features(
    adb_bin: str, serial: str, manifest: dict[str, Any], timeout: float = 180,
) -> None:
    """Read back each installed payload and manifest; an upload acknowledgement is not proof."""
    for feature in manifest["features"]:
        for kind, filename in (("payload", "payload.squashfs"), ("manifest", "manifest.json")):
            path = f"/data/libreecho/features/{feature['name']}/{filename}"
            output = _run_command(
                [adb_bin, "-s", serial, "shell", "sha256sum", path], timeout, check=False,
            ).stdout.strip()
            digest = re.fullmatch(r"([0-9a-fA-F]{64})[ \t]+\*?" + re.escape(path), output)
            if digest is None or digest.group(1).lower() != feature[kind]["sha256"].lower():
                # An unmounted /data reads the root filesystem's empty directory;
                # report that cause instead of a misleading hash mismatch (#257).
                require_device_data_mounted(adb_bin, serial, timeout)
                raise InstallerError(f"feature {feature['name']} installed {kind} hash mismatch")


def require_device_data_mounted(adb_bin: str, serial: str, timeout: float = 30) -> None:
    """Fail with the real cause when the booted image did not mount userdata at /data.

    Without this, reading features from the root filesystem's empty /data
    directory is reported as a payload hash mismatch (LibreEcho #257).
    """
    try:
        probe = _run_command(
            [adb_bin, "-s", serial, "shell",
             "if grep -q ' /data ' /proc/mounts; then echo DATA_MOUNTED; else echo DATA_UNMOUNTED; fi; "
             "dmesg 2>/dev/null | grep -o 'libreecho-init: userdata-[a-z-]*' | tail -n 3"],
            min(timeout, 30), check=False,
        )
    except InstallerError:
        return  # diagnosis is best effort; the caller still reports its own failure
    if probe.returncode != 0 or "DATA_UNMOUNTED" not in (probe.stdout or "").split():
        return
    reasons = sorted(set(re.findall(r"userdata-[a-z-]+", probe.stdout)))
    detail = f" (device init reported: {', '.join(reasons)})" if reasons else ""
    raise InstallerError(
        "the installed LibreEcho image did not mount userdata at /data" + detail + "; installed "
        "features cannot be read. Use a LibreEcho release that supports this device's userdata "
        "partition, then run one-shot with --reinstall."
    )


def adb_reboot_confirmed(adb_bin: str, serial: str, timeout: float = 90) -> None:
    """Request a normal reboot over ADB and prove the device actually left this boot.

    LibreEcho adbd can print ``reboot failed: File exists`` with exit status 0
    even when the request was filed: AOSP's reboot service forks for ``vdc``,
    which LibreEcho lacks, so both processes file the same request and the
    second one sees the first one's file. The output alone is therefore not
    trusted either way; the boot id or the ADB transport must change.
    """
    before = _adb_shell_text(adb_bin, serial, "cat /proc/sys/kernel/random/boot_id")
    result = _run_command([adb_bin, "-s", serial, "reboot"], 30, check=False)
    output = f"{result.stdout}\n{result.stderr}".strip()
    if "reboot failed" in output:
        print(f"FINAL STAGE: adbd reported {output.splitlines()[-1]!r}; checking whether the device rebooted.",
              flush=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(2)
        state = _run_command([adb_bin, "-s", serial, "get-state"], 10, check=False)
        if state.returncode != 0 or state.stdout.strip() != "device":
            return
        now = _adb_shell_text(adb_bin, serial, "cat /proc/sys/kernel/random/boot_id")
        if before and now and now != before:
            return
    raise InstallerError(
        f"device did not reboot within {timeout:g}s after `adb reboot` ({output or 'no output'}); "
        "power-cycle it, then run continue-one-shot"
    )


V3_FEATURES = ("airplay2", "tts", "wakeword", "stt", "assistant")
V3_TRANSACTION_ID = re.compile(r"[A-Za-z0-9._+~:-]{1,96}")


def load_v3_target(release_dir: Path | str, release: str, target: str) -> dict[str, Any] | None:
    """The signed v3 target manifest and signature from the verified release OTA, or None for pre-v3.

    A v3 image only starts services from a whole signed generation, so the same
    signed bytes the OTA and recovery routes use are the only acceptable input.
    The OTA asset was already checksum-verified against the release inventory.
    """
    ota = Path(release_dir) / f"{target_asset_prefix(release, target)}.ota.tar"
    if not ota.exists():
        return None
    _safe_regular(ota)
    if not tarfile.is_tarfile(ota):
        return None
    with tarfile.open(ota, "r:") as archive:
        members = archive.getmembers()
        names = [m.name for m in members]
        if names[:2] != ["manifest", "manifest.sig"] or any(not m.isfile() for m in members[:2]):
            return None
        if members[0].size > 65536 or members[1].size > 4096:
            raise InstallerError("OTA control members are oversized")
        manifest_stream = archive.extractfile(members[0])
        signature_stream = archive.extractfile(members[1])
        if manifest_stream is None or signature_stream is None:
            raise InstallerError("OTA control members cannot be read")
        raw = manifest_stream.read()
        signature = signature_stream.read()
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as error:
        raise InstallerError("OTA manifest is not ASCII") from error
    values: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if not sep or key in values:
            raise InstallerError("OTA manifest grammar is invalid")
        values[key] = value
    if values.get("format") != "libreecho-ota-v3":
        return None
    if values.get("board") != target or values.get("release") != release:
        raise InstallerError("signed v3 target is bound to another board or release")
    transaction = values.get("transaction_id", "")
    if not V3_TRANSACTION_ID.fullmatch(transaction) or transaction in {".", ".."}:
        raise InstallerError("signed v3 target has an invalid transaction id")
    if values.get("feature_ids") != ",".join(V3_FEATURES):
        raise InstallerError("signed v3 target must carry all five features")
    features = {}
    for feature in V3_FEATURES:
        record = {}
        for key in ("sha256", "size", "manifest_sha256", "manifest_size"):
            value = values.get(f"feature_{feature}_{key}", "")
            if key.endswith("sha256") and not SHA256.fullmatch(value):
                raise InstallerError(f"signed v3 target has an invalid {feature} digest")
            if key.endswith("size") and not re.fullmatch(r"[1-9][0-9]{0,18}", value):
                raise InstallerError(f"signed v3 target has an invalid {feature} size")
            record[key] = value if key.endswith("sha256") else int(value)
        features[feature] = record
    if not SHA256.fullmatch(values.get("boot_sha256", "")):
        raise InstallerError("signed v3 target has an invalid boot digest")
    return {"transaction_id": transaction, "manifest": raw, "signature": signature,
            "manifest_sha256": hashlib.sha256(raw).hexdigest(), "boot_sha256": values["boot_sha256"],
            "features": features}


def _v3_matches_bundle(v3: dict[str, Any], manifest: dict[str, Any]) -> None:
    """The staged bundle payloads must be byte-for-byte the signed generation's payloads."""
    if v3["boot_sha256"] != manifest["boot"]["sha256"]:
        raise InstallerError("signed v3 target boot differs from the installed boot image")
    staged = {feature["name"]: feature for feature in manifest["features"]}
    if set(staged) != set(V3_FEATURES):
        raise InstallerError("bundle features differ from the signed v3 target")
    for name, record in v3["features"].items():
        feature = staged[name]
        if (feature["payload"]["sha256"] != record["sha256"] or feature["payload"]["size"] != record["size"]
                or feature["manifest"]["sha256"] != record["manifest_sha256"]
                or feature["manifest"]["size"] != record["manifest_size"]):
            raise InstallerError(f"bundle feature {name} differs from the signed v3 target")


def publish_v3_generation(
    adb_bin: str, serial: str, cache_root: Path | str, manifest: dict[str, Any], v3: dict[str, Any],
    timeout: float = 180,
) -> None:
    """Assemble the staged payloads into the signed whole generation and publish update/current.

    Without this a v3 image has verified payloads on disk but nothing it will
    mount: every feature reconciles as payload-missing, startup-ready is never
    written and the boot animation never ends.
    """
    _v3_matches_bundle(v3, manifest)
    cache_root = Path(cache_root)
    work = cache_root / manifest["release"] / "v3-generation"
    work.mkdir(parents=True, exist_ok=True)
    (work / "target.manifest").write_bytes(v3["manifest"])
    (work / "target.manifest.sig").write_bytes(v3["signature"])
    script = work / "publish-generation.sh"
    script.write_text(ROOT_GENERATION_PUBLISHER, encoding="utf-8")
    config = work / "publish-generation.conf"
    config.write_text(f"TX={v3['transaction_id']}\nMANIFEST_SHA256={v3['manifest_sha256']}\n", encoding="ascii")
    config.chmod(0o600)
    for local, remote in ((work / "target.manifest", "/tmp/libreecho-target.manifest"),
                          (work / "target.manifest.sig", "/tmp/libreecho-target.manifest.sig"),
                          (script, "/tmp/libreecho-publish-generation.sh"),
                          (config, "/tmp/libreecho-publish-generation.conf")):
        _run_command([adb_bin, "-s", serial, "push", str(local), remote], timeout)
    print(f"GENERATION STAGE: publishing signed generation {v3['transaction_id']}.", flush=True)
    result = _run_command([adb_bin, "-s", serial, "shell", "sh", "/tmp/libreecho-publish-generation.sh"],
                          timeout, check=False)
    if result.returncode != 0 or f"GENERATION_OK:{v3['transaction_id']}" not in result.stdout:
        detail = (result.stderr or result.stdout).strip()[-500:]
        raise InstallerError(f"signed generation publication failed: {detail}")
    print("GENERATION STAGE: generation verified by the device and published as current.", flush=True)


def verify_v3_generation(adb_bin: str, serial: str, v3: dict[str, Any], timeout: float = 60) -> bool:
    """True only when the device's own verifier accepts the published current generation."""
    tx = v3["transaction_id"]
    result = _run_command(
        [adb_bin, "-s", serial, "shell",
         f"[ \"$(cat /data/libreecho/update/current 2>/dev/null)\" = '{tx}' ] && "
         f"/usr/local/sbin/libreecho-generation verify /data/libreecho/generations/{tx} && echo GENERATION_CURRENT_OK"],
        timeout, check=False)
    return result.returncode == 0 and "GENERATION_CURRENT_OK" in result.stdout


def wait_for_startup_ready(adb_bin: str, serial: str, timeout: float) -> None:
    """After the final reboot, wait for the device's own all-services-ready marker."""
    wait_for_transport([adb_bin, "-s", serial, "get-state"], "device", timeout, "ADB")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = _adb_shell_text(adb_bin, serial, "cat /run/libreecho/startup-ready 2>/dev/null")
        if state.splitlines()[:1] == ["schema=1"]:
            return
        time.sleep(2)
    detail = _adb_shell_text(
        adb_bin, serial, "grep -E 'feature-reconcile|feature-transaction|startup' /tmp/init.log 2>/dev/null | tail -8")
    raise InstallerError(f"device booted but did not report startup-ready within {timeout:g}s: {detail}")


ROOT_GENERATION_PUBLISHER = r"""#!/bin/busybox sh
BB=/bin/busybox
CONFIG=/tmp/libreecho-publish-generation.conf
MANIFEST=/tmp/libreecho-target.manifest
SIGNATURE=/tmp/libreecho-target.manifest.sig
LIBRE=/data/libreecho
UPDATE=$LIBRE/update
GENERATIONS=$LIBRE/generations
LEGACY=$LIBRE/features
fail() { echo "GENERATION_$1"; $BB rm -f "$CONFIG" "$MANIFEST" "$SIGNATURE"; exit 1; }
TX=$($BB sed -n 's/^TX=//p' "$CONFIG" 2>/dev/null)
WANT=$($BB sed -n 's/^MANIFEST_SHA256=//p' "$CONFIG" 2>/dev/null)
case "$TX" in ''|.|..|*[!A-Za-z0-9._+~:-]*) fail TX_INVALID ;; esac
case "$WANT" in ''|*[!0-9a-f]*) fail MANIFEST_HASH_INVALID ;; esac
$BB grep -q ' /data ' /proc/mounts || fail DATA_NOT_MOUNTED
for path in "$LIBRE" "$UPDATE" "$GENERATIONS" "$LEGACY"; do [ ! -L "$path" ] || fail SYMLINK; done
[ "$($BB sha256sum "$MANIFEST" | $BB awk '{print $1}')" = "$WANT" ] || fail MANIFEST_HASH_MISMATCH
/usr/local/sbin/libreecho-target-manifest check "$MANIFEST" "$SIGNATURE" || fail SIGNATURE_INVALID
DEST=$GENERATIONS/$TX
PARTIAL=$GENERATIONS/$TX.partial
if [ -e "$UPDATE/current" ]; then
    [ "$($BB cat "$UPDATE/current")" = "$TX" ] || fail CURRENT_CONFLICT
    /usr/local/sbin/libreecho-generation verify "$DEST" || fail CURRENT_INVALID
    $BB rm -f "$CONFIG" "$MANIFEST" "$SIGNATURE"
    echo "GENERATION_OK:$TX"
    exit 0
fi
[ ! -e "$UPDATE/pending" ] || fail PENDING_PRESENT
$BB mkdir -p "$UPDATE" "$GENERATIONS" || fail DIRECTORY
if [ -e "$DEST" ]; then
    /usr/local/sbin/libreecho-generation verify "$DEST" || fail EXISTING_INVALID
else
    $BB rm -rf "$PARTIAL"
    for feature in airplay2 tts wakeword stt assistant; do
        for file in payload.squashfs manifest.json; do
            source=$LEGACY/$feature/$file
            [ -f "$source" ] && [ ! -L "$source" ] || fail "STAGED_MISSING:$feature/$file"
            $BB mkdir -p "$PARTIAL/features/$feature" || fail DIRECTORY
            $BB ln "$source" "$PARTIAL/features/$feature/$file" 2>/dev/null ||
                $BB cp "$source" "$PARTIAL/features/$feature/$file" || fail "LINK:$feature/$file"
        done
    done
    $BB cp "$MANIFEST" "$PARTIAL/target.manifest" || fail MANIFEST_COPY
    $BB cp "$SIGNATURE" "$PARTIAL/target.manifest.sig" || fail SIGNATURE_COPY
    printf '%s\n' "$WANT" > "$PARTIAL/COMPLETE.tmp" || fail COMPLETE_WRITE
    $BB sync || fail SYNC
    $BB mv "$PARTIAL/COMPLETE.tmp" "$PARTIAL/COMPLETE" || fail COMPLETE_RENAME
    $BB find "$PARTIAL" -type f -exec $BB chmod 0400 '{}' ';' || fail FILE_MODE
    $BB find "$PARTIAL" -type d -exec $BB chmod 0500 '{}' ';' || fail DIRECTORY_MODE
    $BB sync || fail SYNC
    $BB mv "$PARTIAL" "$DEST" || fail PUBLISH
    $BB sync || fail SYNC
    if ! /usr/local/sbin/libreecho-generation verify "$DEST"; then
        $BB chmod -R u+w "$DEST"; $BB rm -rf "$DEST"; $BB sync
        fail VERIFY_FAILED
    fi
fi
printf '%s\n' "$TX" > "$UPDATE/current.tmp" || fail CURRENT_WRITE
$BB chmod 0600 "$UPDATE/current.tmp" || fail CURRENT_MODE
$BB sync || fail SYNC
$BB mv "$UPDATE/current.tmp" "$UPDATE/current" || fail CURRENT_PUBLISH
$BB sync || fail SYNC
# The generation now owns the payloads (hard links); the v2 tree is never consulted by v3.
$BB rm -rf "$LEGACY"
$BB sync
$BB rm -f "$CONFIG" "$MANIFEST" "$SIGNATURE"
echo "GENERATION_OK:$TX"
"""


# --- CLI first-boot setup (parity with the web installer's provision contract v1) ---
PROVISION_SCHEMA = "libreecho-provision/1"
PROVISION_PATH = "/data/libreecho/config/provision.json"
PROVISION_MAX_BYTES = 4096
PROVISION_WAKE_ENGINES = ("executorch", "microwakeword")
PROVISION_WAKE_WORDS = ("Alexa",)
PROVISION_DEFAULTS = {"hostname": "libreecho", "volume": 64, "wake_word": "Alexa", "wake_sensitivity": 68,
                      "wake_engine": "microwakeword",
                      "security": "wpa2", "local_only": True, "telemetry": False}
_USERNAME = re.compile(r"[A-Za-z0-9._-]+")
_HOSTNAME = re.compile(r"[A-Za-z0-9-]+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _utf8_len(value: Any) -> int:
    return len(str(value).encode("utf-8"))


def validate_provision(form: dict[str, Any]) -> list[tuple[str, str]]:
    """Every reason the answers are not deliverable; the device's own rules, as the web installer applies them."""
    errors: list[tuple[str, str]] = []
    username, password = form.get("username"), form.get("password")
    if not isinstance(username, str) or not 1 <= _utf8_len(username) <= 31 or not _USERNAME.fullmatch(username):
        errors.append(("username", "Choose an admin username of 1-31 characters using only letters, numbers, dot, underscore and hyphen."))
    if not isinstance(password, str) or not 8 <= _utf8_len(password) <= 128:
        errors.append(("password", "The admin password must be 8-128 characters."))
    if password != form.get("password_confirm"):
        errors.append(("password_confirm", "The two admin passwords do not match."))
    ssid, security, wifi_password = form.get("ssid", ""), form.get("security"), form.get("wifi_password", "")
    if ssid:
        if not isinstance(ssid, str) or not 1 <= _utf8_len(ssid) <= 32 or _CONTROL.search(ssid):
            errors.append(("ssid", "The network name must be 1-32 characters with no control characters."))
        if security not in ("open", "wpa2"):
            errors.append(("security", "Choose WPA2 or open. There is no other security type this device accepts."))
        elif security == "open" and wifi_password != "":
            errors.append(("wifi_password", "An open network must not carry a Wi-Fi password."))
        elif security == "wpa2" and not (isinstance(wifi_password, str) and 8 <= _utf8_len(wifi_password) <= 63):
            errors.append(("wifi_password", "A WPA2 passphrase must be 8-63 characters."))
    hostname = form.get("hostname")
    if (not isinstance(hostname, str) or not 1 <= _utf8_len(hostname) <= 63 or not _HOSTNAME.fullmatch(hostname)
            or hostname.startswith("-") or hostname.endswith("-")):
        errors.append(("hostname", "The hostname must be 1-63 letters, numbers or hyphens, and cannot start or end with a hyphen."))
    elif any(isinstance(s, str) and s and s.lower() == hostname.lower() for s in (password, wifi_password)):
        errors.append(("hostname", "The hostname is the same as one of your passwords, and it is visible to everything on your network."))
    for key, label in (("volume", "Volume"), ("wake_sensitivity", "Wake sensitivity")):
        value = form.get(key)
        if type(value) is not int or not 0 <= value <= 100:
            errors.append((key, f"{label} must be a whole number from 0 to 100."))
    if form.get("wake_engine", "executorch") not in PROVISION_WAKE_ENGINES:
        errors.append(("wake_engine", "Choose executorch (openWakeWord) or microwakeword (TFLite Micro, default)."))
    if form.get("wake_word") not in PROVISION_WAKE_WORDS:
        errors.append(("wake_word", f"Choose a wake word this build ships ({', '.join(PROVISION_WAKE_WORDS)})."))
    for key in ("local_only", "telemetry"):
        if type(form.get(key)) is not bool:
            errors.append((key, f"{key} must be chosen."))
    return errors


def build_users_line(username: str, password: str, salt: str | None = None) -> str:
    """`folded:sha256:<salt>:<sha256(salt:password)>`, the daemon's own users-file record."""
    salt = salt if salt is not None else secrets.token_hex(32)
    if not SHA256.fullmatch(salt):
        raise InstallerError("credential salt is not 64 lowercase hex characters")
    digest = hashlib.sha256(f"{salt}:{password}".encode("utf-8")).hexdigest()
    return f"{username.lower()}:sha256:{salt}:{digest}"


def build_provision_document(form: dict[str, Any], release: str, target: str, *, salt: str | None = None) -> bytes:
    errors = validate_provision(form)
    if errors:
        raise InstallerError(f"fix the setup answers first: {errors[0][1]}")
    if not RELEASE.fullmatch(release) or target not in TARGET_INDEX:
        raise InstallerError("setup must be bound to an exact release and target")
    document: dict[str, Any] = {
        "schema": PROVISION_SCHEMA,
        "binding": {"release": release, "target": TARGET_INDEX[target]["release_slug"]},
        "admin": {"users_line": build_users_line(form["username"], form["password"], salt)},
    }
    if form.get("ssid"):
        document["wifi"] = {"ssid": form["ssid"], "security": form["security"],
                            "password": "" if form["security"] == "open" else form["wifi_password"]}
    document["settings"] = {
        "hostname": form["hostname"], "volume": form["volume"], "wake_word": form["wake_word"],
        "wake_engine": form.get("wake_engine", "executorch"),  # legacy answer files
        "wake_sensitivity": form["wake_sensitivity"], "privacy_local_only": form["local_only"],
        "privacy_telemetry": form["telemetry"],
    }
    raw = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(raw) > PROVISION_MAX_BYTES:
        raise InstallerError(f"setup document is {len(raw)} bytes; the device accepts at most {PROVISION_MAX_BYTES}")
    return raw


def confirm_reinstall(assume_yes: bool, ask=input, interactive: bool | None = None) -> None:
    """--reinstall erases userdata: require a typed confirmation or an explicit --yes."""
    print("REINSTALL: this ERASES all LibreEcho data on the device (settings, Wi-Fi, setup, features) "
          "and installs the selected release again. The unlock/brick step is not repeated.", flush=True)
    if assume_yes:
        return
    if interactive is None:
        interactive = sys.stdin.isatty()
    if not interactive:
        raise InstallerError("--reinstall needs an interactive confirmation or --yes")
    if ask("Type ERASE to continue: ").strip() != "ERASE":
        raise InstallerError("reinstall cancelled; nothing was changed")


def _ask_yes(prompt: str, default: bool, ask=input) -> bool:
    while True:
        answer = ask(f"{prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
        if answer == "":
            return default
        if answer in ("y", "yes", "n", "no"):
            return answer.startswith("y")


def collect_setup_answers(ask=input, ask_secret=None, out=print) -> dict[str, Any]:
    """Interactive terminal version of the web installer's Configure step. Re-asks until valid."""
    import getpass
    ask_secret = ask_secret or getpass.getpass

    def text(prompt: str, default: str | None = None) -> str:
        answer = ask(f"{prompt}{f' [{default}]' if default is not None else ''}: ").strip()
        return default if answer == "" and default is not None else answer

    def yes(prompt: str, default: bool) -> bool:
        return _ask_yes(prompt, default, ask)

    def number(prompt: str, default: int) -> int | str:
        answer = text(prompt, str(default))
        return int(answer) if re.fullmatch(r"[0-9]{1,3}", answer) else answer

    out("\nFirst-boot setup (the same settings as the web installer). Passwords are not echoed or logged.")
    form: dict[str, Any] = {}
    while True:
        form["username"] = text("Admin username", form.get("username") or "admin")
        form["password"] = ask_secret("Admin password (8-128 characters): ")
        form["password_confirm"] = ask_secret("Confirm admin password: ")
        form["ssid"] = text("Wi-Fi network name (blank to join Wi-Fi later from the device)", form.get("ssid", ""))
        form["security"], form["wifi_password"] = PROVISION_DEFAULTS["security"], ""
        if form["ssid"]:
            form["security"] = "wpa2" if yes("Is the network secured with WPA2?", True) else "open"
            if form["security"] == "wpa2":
                form["wifi_password"] = ask_secret("Wi-Fi passphrase (8-63 characters): ")
        form["hostname"] = text("Device hostname", form.get("hostname") or PROVISION_DEFAULTS["hostname"])
        form["volume"] = number("Speaker volume 0-100", PROVISION_DEFAULTS["volume"])
        form["wake_engine"] = text("Wake engine: executorch (openWakeWord), microwakeword (TFLite Micro, default)",
                                   form.get("wake_engine", PROVISION_DEFAULTS["wake_engine"]))
        form["wake_word"] = text(f"Wake word ({', '.join(PROVISION_WAKE_WORDS)})", PROVISION_DEFAULTS["wake_word"])
        form["wake_sensitivity"] = number("Wake sensitivity 0-100", PROVISION_DEFAULTS["wake_sensitivity"])
        form["local_only"] = yes("Keep all processing local-only?", PROVISION_DEFAULTS["local_only"])
        form["telemetry"] = yes("Send anonymous diagnostic telemetry?", PROVISION_DEFAULTS["telemetry"])
        errors = validate_provision(form)
        if not errors:
            wifi = f"{form['ssid']} ({form['security']})" if form["ssid"] else "not configured (set up on the device later)"
            out(f"Setup: admin={form['username']} wifi={wifi} hostname={form['hostname']} volume={form['volume']} "
                f"wake={form['wake_word']}@{form['wake_sensitivity']} engine={form['wake_engine']} local_only={form['local_only']} "
                f"telemetry={form['telemetry']}")
            if yes("Use these settings?", True):
                return form
            continue
        for _field, message in errors:
            out(f"  - {message}")
        out("Please answer again.")


def deliver_provision(adb_bin: str, serial: str, document: bytes, cache_root: Path | str, timeout: float = 60) -> str:
    """Atomically write provision.json (mode 0600) for the device daemon to apply on its next boot.

    Returns "delivered", or "already-complete" when the owner has finished setup
    and the device would discard it. Refuses an image that cannot apply it, so a
    plaintext Wi-Fi passphrase is never left on a device that would not consume it.
    """
    probe = _run_command([adb_bin, "-s", serial, "shell",
                          "grep -q ' /data ' /proc/mounts && echo DATA_OK; "
                          "grep -c libreecho-provision/1 /usr/local/sbin/libreecho-web 2>/dev/null; "
                          "[ -e /data/libreecho/config/web-config.json.setup-complete ] && echo SETUP_DONE"],
                         timeout, check=False)
    lines = probe.stdout.split()
    if "DATA_OK" not in lines:
        raise InstallerError("/data is not mounted; setup was not delivered")
    if "SETUP_DONE" in lines:
        return "already-complete"
    if not any(re.fullmatch(r"[1-9][0-9]*", token) for token in lines):
        raise InstallerError("this LibreEcho image cannot apply CLI setup; use the web setup page instead")
    work = Path(cache_root) / "provision"
    work.mkdir(parents=True, exist_ok=True)
    os.chmod(work, 0o700)
    local = work / "provision.json"
    fd = os.open(local, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(document)
        tmp = PROVISION_PATH + ".tmp"
        _run_command([adb_bin, "-s", serial, "shell", "mkdir -p /data/libreecho/config"], timeout)
        _run_command([adb_bin, "-s", serial, "push", str(local), tmp], timeout)
        _run_command([adb_bin, "-s", serial, "shell", f"chmod 600 {tmp} && mv -f {tmp} {PROVISION_PATH} && sync"], timeout)
        size = _adb_shell_text(adb_bin, serial, f"wc -c < {PROVISION_PATH}")
    finally:
        local.unlink(missing_ok=True)
    if size != str(len(document)):
        raise InstallerError("setup file did not read back at its full size; treat it as NOT delivered")
    return "delivered"


def finish_install(
    adb_bin: str, serial: str, cache_root: Path | str, release_dir: Path | str, manifest: dict[str, Any],
    target: str, setup: dict[str, Any] | None, adb_timeout: float,
) -> str:
    """Publish the v3 generation, deliver CLI setup, reboot and wait for startup-ready."""
    v3 = load_v3_target(release_dir, manifest["release"], target)
    reboot = False
    if v3 is not None and not verify_v3_generation(adb_bin, serial, v3, min(adb_timeout, 60)):
        publish_v3_generation(adb_bin, serial, cache_root, manifest, v3, adb_timeout)
        reboot = True
    setup_result = "web"
    if setup is not None:
        document = build_provision_document(setup, manifest["release"], target)
        setup_result = deliver_provision(adb_bin, serial, document, cache_root, min(adb_timeout, 60))
        if setup_result == "already-complete":
            print("SETUP STAGE: the device has already completed setup; your answers were not applied.", flush=True)
        else:
            print("SETUP STAGE: setup delivered; the device applies it on the next boot.", flush=True)
            reboot = True
    if reboot:
        print("FINAL STAGE: rebooting into the completed installation.", flush=True)
        adb_reboot_confirmed(adb_bin, serial)
    if v3 is None:
        # Pre-v3 images have no generation gate; keep their historical hand-off.
        if reboot:
            wait_for_transport([adb_bin, "-s", serial, "get-state"], "device", max(adb_timeout, 300), "ADB")
        return setup_result
    print("FINAL STAGE: waiting for every LibreEcho service to report ready.", flush=True)
    wait_for_startup_ready(adb_bin, serial, max(adb_timeout, 300))
    print("FINAL STAGE: startup-ready reported; the boot animation has finished.", flush=True)
    return setup_result


ROOT_FEATURE_STAGER = r"""#!/bin/busybox sh
set -e
BB=/bin/busybox
CONFIG=/tmp/libreecho-feature-stage.conf
[ -r "$CONFIG" ] || { echo FEATURE_STAGE_CONFIG_MISSING; exit 1; }
FEATURE_ID=
PAYLOAD_SHA256=
PAYLOAD_SIZE=
PAYLOAD_FILE=
MANIFEST_FILE=
MANIFEST_SHA256=
MANIFEST_SIZE=
while IFS='=' read -r key value; do
    case "$key" in
        FEATURE_ID) FEATURE_ID=$value ;;
        PAYLOAD_SHA256) PAYLOAD_SHA256=$value ;;
        PAYLOAD_SIZE) PAYLOAD_SIZE=$value ;;
        PAYLOAD_FILE) PAYLOAD_FILE=$value ;;
        MANIFEST_FILE) MANIFEST_FILE=$value ;;
        MANIFEST_SHA256) MANIFEST_SHA256=$value ;;
        MANIFEST_SIZE) MANIFEST_SIZE=$value ;;
    esac
done < "$CONFIG"
case "$FEATURE_ID" in ''|.|..|*[!a-z0-9._-]*) echo FEATURE_STAGE_ID_INVALID; exit 1 ;; esac
[ -f "$PAYLOAD_FILE" ] || { echo FEATURE_STAGE_PAYLOAD_MISSING; exit 1; }
[ -f "$MANIFEST_FILE" ] && [ ! -L "$MANIFEST_FILE" ] || { echo FEATURE_STAGE_MANIFEST_MISSING; exit 1; }
case "$MANIFEST_SHA256" in ''|*[!0-9a-f]*) echo FEATURE_STAGE_MANIFEST_HASH_INVALID; exit 1 ;; esac
[ "${#MANIFEST_SHA256}" -eq 64 ] || { echo FEATURE_STAGE_MANIFEST_HASH_INVALID; exit 1; }
case "$MANIFEST_SIZE" in ''|*[!0-9]*) echo FEATURE_STAGE_MANIFEST_SIZE_INVALID; exit 1 ;; esac
[ "$MANIFEST_SIZE" -gt 0 ] || { echo FEATURE_STAGE_MANIFEST_SIZE_INVALID; exit 1; }
# The installed image must have mounted userdata itself. Mounting it here would
# hide a boot-time /data failure until the final reboot (LibreEcho #257).
$BB grep -q ' /data ' /proc/mounts 2>/dev/null || { echo FEATURE_STAGE_DATA_NOT_MOUNTED; exit 1; }
$BB mount -o remount,rw /data 2>/dev/null || true
actual=$($BB sha256sum "$PAYLOAD_FILE" | $BB awk '{print $1}')
[ "$actual" = "$PAYLOAD_SHA256" ] || { echo FEATURE_STAGE_PAYLOAD_HASH_MISMATCH; exit 1; }
actual_size=$($BB stat -c %s "$PAYLOAD_FILE" 2>/dev/null)
[ "$actual_size" = "$PAYLOAD_SIZE" ] || { echo FEATURE_STAGE_PAYLOAD_SIZE_MISMATCH; exit 1; }
actual=$($BB sha256sum "$MANIFEST_FILE" | $BB awk '{print $1}')
[ "$actual" = "$MANIFEST_SHA256" ] || { echo FEATURE_STAGE_MANIFEST_HASH_MISMATCH; exit 1; }
actual_size=$($BB stat -c %s "$MANIFEST_FILE" 2>/dev/null)
[ "$actual_size" = "$MANIFEST_SIZE" ] || { echo FEATURE_STAGE_MANIFEST_SIZE_MISMATCH; exit 1; }
DEST=/data/libreecho/features/$FEATURE_ID
$BB mkdir -p "$DEST/staging"
$BB cp "$PAYLOAD_FILE" "$DEST/staging/payload.squashfs.new"
staged=$($BB sha256sum "$DEST/staging/payload.squashfs.new" | $BB awk '{print $1}')
[ "$staged" = "$PAYLOAD_SHA256" ] || { echo FEATURE_STAGE_COPY_HASH_MISMATCH; exit 1; }
# Prepare and verify BOTH files while the staging marker prevents activation.
$BB cp "$MANIFEST_FILE" "$DEST/staging/manifest.json.new"
staged=$($BB sha256sum "$DEST/staging/manifest.json.new" | $BB awk '{print $1}')
[ "$staged" = "$MANIFEST_SHA256" ] || { echo FEATURE_STAGE_MANIFEST_COPY_HASH_MISMATCH; exit 1; }
$BB rm -f "$DEST/payload.squashfs.previous"
if [ -f "$DEST/payload.squashfs" ]; then
    $BB mv "$DEST/payload.squashfs" "$DEST/payload.squashfs.previous"
fi
$BB mv "$DEST/staging/payload.squashfs.new" "$DEST/payload.squashfs"
$BB mv "$DEST/staging/manifest.json.new" "$DEST/manifest.json"
$BB sync || { echo FEATURE_STAGE_COMMIT_SYNC_FAILED; exit 1; }
$BB rmdir "$DEST/staging" || { echo FEATURE_STAGE_STAGING_CLEANUP_FAILED; exit 1; }
$BB sync || { echo FEATURE_STAGE_MARKER_SYNC_FAILED; exit 1; }
$BB rm -f "$CONFIG" "$PAYLOAD_FILE" "$MANIFEST_FILE"
echo "FEATURE_STAGE_OK:$FEATURE_ID"
"""


def resume(
    cache_root: Path | str = Path.home() / ".cache/libreecho-installer",
    state_root: Path | str = Path.home() / ".local/state/libreecho-installer",
    install_id: str = "default",
) -> dict[str, str]:
    state = _read_state(_state_path(Path(state_root), install_id))
    bundle = Path(cache_root) / state["release"] / "downloads" / (target_asset_prefix(state["release"], state.get("board", "radar_puffin")) + "-initial-install.tar")
    _safe_regular(bundle)
    if _sha256(bundle) != state["bundle_sha256"]:
        raise InstallerError("cached bundle hash changed")
    return state


def status(state_root: Path | str = Path.home() / ".local/state/libreecho-installer", install_id: str = "default") -> dict[str, str]:
    path = _state_path(Path(state_root), install_id)
    if not path.exists():
        return {"phase": "MISSING"}
    return _read_state(path)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "resume", "status", "one-shot", "continue-one-shot", "reconnect", "lidar-restore"))
    parser.add_argument("--release-dir", type=Path)
    parser.add_argument("--release-tag")
    parser.add_argument("--target", choices=tuple(TARGET_INDEX), help="explicit board identity for BROM or cross-flashed LK")
    parser.add_argument("--release-repository", default=RELEASE_REPOSITORY)
    parser.add_argument("--download-root", type=Path, default=Path.home() / ".cache/libreecho-installer/downloads")
    parser.add_argument("--amonet-zip", type=Path, help="pinned Amonet ZIP (required only for locked devices)")
    parser.add_argument(
        "--build-lidar-chain", action="store_true",
        help=("build the Lidar chain on this machine from the unit's own lk_a and "
              "tee1 after the backup"))
    parser.add_argument(
        "--accept-unaccepted-target", action="store_true",
        help=("install a target whose release/targets/<target>.json keeps "
              "hardware_accepted=false (experimental; for owner acceptance runs)"),
    )
    parser.add_argument(
        "--lidar-preloader", type=Path,
        help=("your own copy of the pinned 2019 MT8167 preloader, used only when this "
              "unit's BOOT0 is not that build; checked against its SHA-256 before anything else"))
    parser.add_argument(
        "--lidar-backup-dir", type=Path,
        help=("host directory for the Lidar boot-chain backup and drill reports "
              "(default: <state-root>/lidar-backup/<install-id>; must be outside the checkout)"))
    parser.add_argument("--fastboot-bin", default="fastboot")
    parser.add_argument("--adb-bin", default="adb")
    parser.add_argument("--fastboot-serial", default="auto")
    parser.add_argument("--slots", choices=("a", "b", "both"), default="both")
    parser.add_argument("--local-port", type=int, default=18080)
    parser.add_argument("--brick-timeout", type=float, default=120)
    parser.add_argument("--fastboot-timeout", type=float, default=120)
    parser.add_argument("--adb-timeout", type=float, default=180)
    parser.add_argument("--no-open-browser", action="store_true")
    parser.add_argument(
        "--no-wait-for-setup", action="store_true",
        help="exit after opening setup instead of reconnecting it when the device reboots",
    )
    setup_mode = parser.add_mutually_exclusive_group()
    setup_mode.add_argument("--cli-setup", action="store_true",
                            help="answer first-boot setup in this terminal instead of the web setup page")
    setup_mode.add_argument("--web-setup", action="store_true", help="always use the forwarded web setup page")
    parser.add_argument("--execute-hardware", action="store_true")
    parser.add_argument(
        "--install-host-deps", action="store_true",
        help=(
            "install missing e2fsprogs (mke2fs/dumpe2fs) before any "
            "device operation (uses apt-get/sudo)"
        ),
    )
    parser.add_argument(
        "--reinstall", action="store_true",
        help=("one-shot only: install again over a unit that already has a (failed or completed) "
              "installation. ERASES userdata and rewrites both boot slots; never re-sends the brick"),
    )
    parser.add_argument(
        "--yes", action="store_true", help="do not ask for confirmation before --reinstall erases userdata",
    )
    parser.add_argument(
        "--repair-userdata", action="store_true",
        help="explicitly rebuild and flash only userdata when resuming an old failed run",
    )
    parser.add_argument("--emulator-root", type=Path, help="explicit disk-backed BROM/QEMU emulator root")
    parser.add_argument("--emulator-kernel", type=Path)
    parser.add_argument("--emulator-initramfs", type=Path)
    parser.add_argument("--cache-root", type=Path, default=Path.home() / ".cache/libreecho-installer")
    parser.add_argument("--state-root", type=Path, default=Path.home() / ".local/state/libreecho-installer")
    parser.add_argument("--install-id", default="default")
    parser.add_argument(
        "--log-file", type=Path,
        help="persistent console/command log (default: ./libreecho-installer.log)",
    )
    args = parser.parse_args()
    global ACTIVE_LOG_PATH, _COLOUR_ENABLED
    _COLOUR_ENABLED = (
        sys.stdout.isatty()
        and not os.environ.get("NO_COLOR")
        and os.environ.get("TERM") != "dumb"
    )
    ACTIVE_LOG_PATH = args.log_file or Path.cwd() / "libreecho-installer.log"
    log_path = ACTIVE_LOG_PATH
    assert log_path is not None
    if log_path.is_symlink():
        raise SystemExit(f"ERROR: refusing symlink log path: {log_path}")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with log_path.open("a", encoding="utf-8") as logfile:
            os.chmod(log_path, 0o600)
            logfile.write("\n=== LibreEcho installer run ===\n")
            logfile.write(f"argv={sys.argv!r}\n")
            logfile.flush()
            with contextlib.redirect_stdout(_Tee(sys.stdout, logfile)), contextlib.redirect_stderr(_Tee(sys.stderr, logfile)):
                print_banner()
                print(f"Installer log: {ACTIVE_LOG_PATH}", flush=True)
                try:
                    if args.reinstall:
                        if args.action != "one-shot":
                            raise InstallerError("--reinstall is only valid with one-shot")
                        confirm_reinstall(args.yes)
                    setup = None
                    if args.action in ("one-shot", "continue-one-shot") and args.execute_hardware and not args.web_setup:
                        interactive = sys.stdin.isatty()
                        if args.cli_setup and not interactive:
                            raise InstallerError("--cli-setup needs an interactive terminal")
                        if args.cli_setup or (interactive and _ask_yes(
                                "Configure first-boot setup here in the terminal? (No = use the web setup page)", True)):
                            setup = collect_setup_answers()
                    if args.action == "install":
                        if args.release_dir is None or args.release_tag is None:
                            raise InstallerError("install requires --release-dir and --release-tag")
                        result = install(args.release_dir, args.cache_root, args.state_root, args.install_id, args.release_tag)
                    elif args.action == "one-shot":
                        if args.release_tag is None:
                            raise InstallerError("one-shot requires --release-tag")
                        result = one_shot(
                            args.release_dir, args.amonet_zip,
                            lidar_backup_dir=args.lidar_backup_dir,
                            build_lidar_chain=args.build_lidar_chain,
                            lidar_preloader=args.lidar_preloader,
                            allow_unaccepted_target=args.accept_unaccepted_target,
                            release_repository=args.release_repository, download_root=args.download_root,
                            cache_root=args.cache_root,
                            state_root=args.state_root, install_id=args.install_id,
                            release_tag=args.release_tag, fastboot_bin=args.fastboot_bin,
                            adb_bin=args.adb_bin, fastboot_serial=args.fastboot_serial,
                            slots=args.slots, local_port=args.local_port,
                            brick_timeout=args.brick_timeout, fastboot_timeout=args.fastboot_timeout,
                            adb_timeout=args.adb_timeout, open_browser=not args.no_open_browser,
                            wait_for_setup=not args.no_wait_for_setup,
                            execute_hardware=args.execute_hardware or args.emulator_root is not None,
                            target=args.target,
                            install_host_deps=args.install_host_deps,
                            emulator_root=args.emulator_root,
                            emulator_kernel=args.emulator_kernel,
                            emulator_initramfs=args.emulator_initramfs,
                            setup=setup,
                            reinstall=args.reinstall,
                        )
                    elif args.action == "continue-one-shot":
                        result = continue_one_shot(
                            cache_root=args.cache_root, state_root=args.state_root,
                            install_id=args.install_id, release_tag=args.release_tag,
                            fastboot_bin=args.fastboot_bin,
                            adb_bin=args.adb_bin, fastboot_serial=args.fastboot_serial,
                            slots=args.slots, fastboot_timeout=args.fastboot_timeout,
                            adb_timeout=args.adb_timeout, local_port=args.local_port,
                            open_browser=not args.no_open_browser,
                            wait_for_setup=not args.no_wait_for_setup,
                            execute_hardware=args.execute_hardware,
                            repair_userdata=args.repair_userdata,
                            target=args.target,
                            install_host_deps=args.install_host_deps,
                            setup=setup,
                        )
                    elif args.action == "reconnect":
                        result = reconnect_setup(
                            state_root=args.state_root, install_id=args.install_id,
                            adb_bin=args.adb_bin, fastboot_serial=args.fastboot_serial,
                            adb_timeout=args.adb_timeout, local_port=args.local_port,
                            open_browser=not args.no_open_browser,
                            wait_for_setup=not args.no_wait_for_setup,
                        )
                    elif args.action == "resume":
                        result = resume(args.cache_root, args.state_root, args.install_id)
                    elif args.action == "lidar-restore":
                        result = lidar_restore_action(args.state_root, args.install_id, args.lidar_backup_dir)
                    else:
                        result = status(args.state_root, args.install_id)
                except InstallerError as error:
                    archive = collect_failure_evidence(args, str(error))
                    if archive is not None:
                        print(f"Failure evidence archive: {archive}", file=sys.stderr, flush=True)
                    else:
                        print("Failure evidence archive could not be created; installer log may still be available.", file=sys.stderr, flush=True)
                    print(f"ERROR: {error}", file=sys.stderr, flush=True)
                    raise SystemExit(1) from error
                print(json.dumps(result, sort_keys=True))
    except OSError as error:
        raise SystemExit(f"ERROR: cannot open installer log {ACTIVE_LOG_PATH}: {error}") from error


if __name__ == "__main__":
    main()
