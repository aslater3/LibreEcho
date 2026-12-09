#!/usr/bin/env python3
"""Donor-derived artifact rules for the Lidar (Echo Plus 2nd Gen) release.

Kaeru, Koboreru and the MTK boot chain are built from the owner's own donors
and never distributed.  Radar and Biscuit releases legitimately ship MTK-headed
boot images, so these signatures apply only when this module is named with
``--target-rules``.
"""
from __future__ import annotations

DONOR_MANIFEST_SCHEMA = "libreecho-lidar-donor-artifacts-v1"
BOOT_CHAIN_SIGNATURES = (
    ("MTK preloader/LK/TEE header", b"\x88\x16\x88\x58"),
    ("eMMC boot preloader", b"EMMC_BOOT"),
)
