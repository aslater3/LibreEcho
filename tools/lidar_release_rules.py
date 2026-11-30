#!/usr/bin/env python3
"""Donor-derived artifact rules for the Lidar (Echo Plus 2nd Gen) release.

Kaeru, Koboreru and the MTK boot chain are built from the owner's own donors
and never distributed.  Radar and Biscuit releases legitimately ship MTK-headed
boot images, so these signatures apply only when this module is named with
``--target-rules``.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

DONOR_MANIFEST_SCHEMA = "libreecho-lidar-donor-artifacts-v1"
BOOT_CHAIN_SIGNATURES = (
    ("MTK preloader/LK/TEE header", b"\x88\x16\x88\x58"),
    ("eMMC boot preloader", b"EMMC_BOOT"),
)


def _load_radio_firmware():
    path = Path(__file__).resolve().with_name("radio_firmware.py")
    spec = importlib.util.spec_from_file_location("radio_firmware", path)
    if spec is None or spec.loader is None:
        raise SystemExit("ERROR: radio firmware validator is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_artifacts(artifacts):
    """Return the EFR32 radio firmware findings for a release's artifacts."""
    return _load_radio_firmware().check(artifacts)
