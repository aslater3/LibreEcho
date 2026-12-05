#!/usr/bin/env python3
"""Refuse to publish an image, bundle or OTA carrying EFR32 radio firmware.

The Thread RCP and the stock Zigbee NCP both link Silicon Labs code under the
MSLA.  They are owner-local payloads uploaded through the EFR32 bootloader, so
no published artifact may contain them.

A Gecko GBL/EBL container is refused by suffix or tag magic whatever it is
called.  A textual firmware format (.hex, .s37, .srec) is refused only when the
file name matches the radio firmware name, because releases also publish a
`<prefix>-ota-public-key.hex`, which is a public key, not firmware.

Published artifacts are not plain files: an initial-install tar or recovery ZIP
wraps the feature squashfs payloads.  Each supported container is therefore
opened in place and every regular member is inspected, recursively, without
following links or extracting paths to the working tree.  A container that
claims a supported suffix but cannot be parsed is refused rather than treated
as clean.  Squashfs payloads are listed with ``unsquashfs -pf`` so no payload
file is materialised and no artifact is executed.
"""
from __future__ import annotations

import argparse
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

GBL_MAGIC = b"\xeb\x17\xa6\x03"
# Gecko bootloader containers: binary by definition, so the suffix alone is proof.
GBL_SUFFIXES = {".gbl", ".ebl"}
RADIO_NAME = re.compile(
    r"(?:^|[-_.])(?:efr32|xncp-fw|zb_mux_rcp|lidar-ot-rcp|ot-rcp)(?:$|[-_.])",
    re.IGNORECASE,
)
# Name-gated extensions.  Textual formats carry other payloads too (the OTA
# public key ships as .hex), and a shell script or C file named after the radio
# is source, not a GBL, so only the name decides here.
NAME_GATED_SUFFIXES = {".s37", ".srec", ".hex", ".bin", ".img", ".fw"}

# Published container formats.  The OTA and initial-install bundles are
# uncompressed POSIX tar archives; the recovery bundle is a ZIP; feature
# payloads are squashfs-lz4.
TAR_SUFFIXES = {".tar"}
ZIP_SUFFIXES = {".zip"}
SQUASHFS_SUFFIXES = {".squashfs"}
TAR_MAGIC_OFFSET = 257
TAR_MAGIC = b"ustar"
ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
SQUASHFS_MAGICS = (b"hsqs", b"sqsh")

# A legitimate artifact nests at most tar/zip -> squashfs (and possibly a tar
# inside a squashfs payload).  Deeper nesting is refused rather than ignored.
MAX_CONTAINER_DEPTH = 4
CHUNK = 1 << 20
SQUASHFS_TIMEOUT = 600
PSEUDO_MARKER = b"# START OF DATA - DO NOT MODIFY\n"
PSEUDO_TRAILER = b"#\n"


class _Malformed(ValueError):
    """A supported container could not be read as its declared format."""


def iter_files(paths):
    """Yield the regular files among ``paths``, walking any directories."""
    for path in paths:
        path = Path(path)
        if path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_file() and not child.is_symlink():
                    yield child
        elif path.is_file() and not path.is_symlink():
            yield path


def _suffix(name: str) -> str:
    base = name.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return Path(base).suffix.lower()


def name_violation(name: str, label: str) -> str | None:
    """Return a finding when a file or member *name* alone is forbidden."""
    suffix = _suffix(name)
    if suffix in GBL_SUFFIXES:
        return f"{label}: Gecko GBL/EBL firmware suffix {suffix}"
    if RADIO_NAME.search(name.replace("\\", "/").rsplit("/", 1)[-1]) and suffix in NAME_GATED_SUFFIXES:
        return f"{label}: EFR32/OpenThread firmware name"
    return None


def _tar_magic(head: bytes) -> bool:
    return len(head) >= TAR_MAGIC_OFFSET + len(TAR_MAGIC) and head[TAR_MAGIC_OFFSET:TAR_MAGIC_OFFSET + len(TAR_MAGIC)] == TAR_MAGIC


def _zip_magic(head: bytes) -> bool:
    return head[:4] in ZIP_MAGICS


def _squashfs_magic(head: bytes) -> bool:
    return head[:4] in SQUASHFS_MAGICS


def _container_kinds(name: str, head: bytes) -> list[str]:
    """Return every supported container kind the name or bytes claim."""
    suffix = _suffix(name)
    kinds = []
    if suffix in TAR_SUFFIXES or _tar_magic(head):
        kinds.append("tar")
    if suffix in ZIP_SUFFIXES or _zip_magic(head):
        kinds.append("zip")
    if suffix in SQUASHFS_SUFFIXES or _squashfs_magic(head):
        kinds.append("squashfs")
    return kinds


def _read_head(stream, size: int = 512) -> bytes:
    chunks = []
    remaining = size
    while remaining:
        block = stream.read(remaining)
        if not block:
            break
        chunks.append(block)
        remaining -= len(block)
    return b"".join(chunks)


class _ExactReader:
    """Read exactly ``size`` bytes from a stream, then report EOF."""

    def __init__(self, stream, size: int):
        self._stream = stream
        self.remaining = size

    def read(self, size: int = -1) -> bytes:
        if self.remaining <= 0:
            return b""
        if size < 0 or size > self.remaining:
            size = self.remaining
        block = self._stream.read(size)
        self.remaining -= len(block)
        return block


def _discard(stream, size: int) -> None:
    remaining = size
    while remaining > 0:
        block = stream.read(min(CHUNK, remaining))
        if not block:
            raise _Malformed("container member ended before its declared size")
        remaining -= len(block)


def _spool(head: bytes, stream, suffix: str) -> Path:
    with tempfile.NamedTemporaryFile(prefix="radio-firmware-", suffix=suffix, delete=False) as handle:
        handle.write(head)
        shutil.copyfileobj(stream, handle, CHUNK)
        return Path(handle.name)


def _inspect_file(path: Path, label: str, depth: int, *, check_name: bool = True) -> list[str]:
    """Inspect one regular file, refusing malformed supported containers."""
    findings: list[str] = []
    if check_name:
        finding = name_violation(label, label)
        if finding is not None:
            return [finding]
    try:
        with path.open("rb") as stream:
            head = _read_head(stream)
    except OSError as error:
        return [f"{label}: cannot inspect: {error}"]

    if head[:4] == GBL_MAGIC:
        return [f"{label}: Gecko GBL magic {GBL_MAGIC.hex()}"]

    kinds = _container_kinds(label, head)
    if not kinds:
        return []
    if depth >= MAX_CONTAINER_DEPTH:
        return [f"{label}: nested container depth exceeds {MAX_CONTAINER_DEPTH}"]

    for kind in kinds:
        if kind == "tar":
            findings.extend(_scan_tar_path(path, label, depth))
        elif kind == "zip":
            findings.extend(_scan_zip_path(path, label, depth))
        else:
            findings.extend(_scan_squashfs_path(path, label, depth))
    return findings


def _inspect_stream(stream, label: str, depth: int) -> list[str]:
    """Inspect a regular archive member without materialising non-containers."""
    head = _read_head(stream)
    if head[:4] == GBL_MAGIC:
        return [f"{label}: Gecko GBL magic {GBL_MAGIC.hex()}"]

    kinds = _container_kinds(label, head)
    if not kinds:
        return []
    if depth >= MAX_CONTAINER_DEPTH:
        return [f"{label}: nested container depth exceeds {MAX_CONTAINER_DEPTH}"]

    suffix = _suffix(label)
    spooled = _spool(head, stream, suffix if suffix in TAR_SUFFIXES | ZIP_SUFFIXES | SQUASHFS_SUFFIXES else "")
    try:
        return _inspect_file(spooled, label, depth + 1, check_name=False)
    finally:
        spooled.unlink(missing_ok=True)


def _scan_tar_path(path: Path, label: str, depth: int) -> list[str]:
    findings: list[str] = []
    try:
        with tarfile.open(path, "r:") as archive:
            for member in archive:
                member_label = f"{label}!{member.name}"
                finding = name_violation(member.name, member_label)
                if finding is not None:
                    findings.append(finding)
                    continue
                # Links are never followed and carry no bytes of their own.
                if not member.isfile():
                    continue
                source = archive.extractfile(member)
                if source is None:
                    findings.append(f"{member_label}: malformed tar member")
                    continue
                with source:
                    findings.extend(_inspect_stream(source, member_label, depth + 1))
    except (OSError, tarfile.TarError, EOFError, ValueError) as error:
        findings.append(f"{label}: malformed tar container: {error}")
    return findings


def _zip_is_link(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


def _scan_zip_path(path: Path, label: str, depth: int) -> list[str]:
    findings: list[str] = []
    try:
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                member_label = f"{label}!{info.filename}"
                finding = name_violation(info.filename, member_label)
                if finding is not None:
                    findings.append(finding)
                    continue
                if info.is_dir() or _zip_is_link(info):
                    continue
                try:
                    with archive.open(info) as source:
                        findings.extend(_inspect_stream(source, member_label, depth + 1))
                except (OSError, RuntimeError, NotImplementedError, zipfile.BadZipFile) as error:
                    findings.append(f"{member_label}: malformed zip member: {error}")
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        findings.append(f"{label}: malformed zip container: {error}")
    return findings


def _read_pseudo_line(stream) -> bytes | None:
    """Read one pseudo-file header line, joining escaped line continuations."""
    parts: list[bytes] = []
    while True:
        line = stream.readline()
        if not line:
            return None
        if line.endswith(b"\\\n"):
            parts.append(line[:-2])
            parts.append(b"\n")
            continue
        parts.append(line)
        return b"".join(parts)


def _split_pseudo(line: bytes) -> list[bytes]:
    """Split a pseudo-file header on unescaped whitespace."""
    fields: list[bytes] = []
    current = bytearray()
    escaped = False
    for byte in line:
        if escaped:
            current.append(byte)
            escaped = False
        elif byte == 0x5C:
            escaped = True
        elif byte in (0x20, 0x09):
            if current:
                fields.append(bytes(current))
                current.clear()
        else:
            current.append(byte)
    if escaped:
        current.append(0x5C)
    if current:
        fields.append(bytes(current))
    return fields


def _pseudo_entries(stream) -> list[tuple[str, bytes, int]]:
    entries: list[tuple[str, bytes, int]] = []
    while True:
        line = _read_pseudo_line(stream)
        if line is None:
            raise _Malformed("squashfs pseudo listing ended before its data marker")
        if line.rstrip(b"\n") == PSEUDO_MARKER.rstrip(b"\n"):
            trailer = _read_pseudo_line(stream)
            if trailer != PSEUDO_TRAILER:
                raise _Malformed("squashfs pseudo listing has no data trailer")
            return entries
        if line == PSEUDO_TRAILER:
            continue
        fields = _split_pseudo(line.rstrip(b"\n"))
        if len(fields) < 2:
            raise _Malformed("squashfs pseudo listing has a malformed header line")
        name = fields[0].decode("utf-8", "surrogateescape")
        kind = fields[1]
        if kind == b"R":
            # name type mode uid gid size ... (the trailing field is the device
            # number, which regular files carry as zero).
            if len(fields) < 7:
                raise _Malformed(f"squashfs pseudo listing lacks a size for {name!r}")
            try:
                size = int(fields[6])
            except ValueError as error:
                raise _Malformed(f"squashfs pseudo listing has a bad size for {name!r}") from error
            if size < 0:
                raise _Malformed(f"squashfs pseudo listing has a negative size for {name!r}")
        elif kind in (b"D", b"S", b"L", b"B", b"C", b"F"):
            # Links and special files carry no payload data in the pseudo file.
            size = 0
        else:
            raise _Malformed(f"squashfs pseudo listing has an unknown member type {kind!r}")
        entries.append((name, kind, size))


def _scan_squashfs_path(path: Path, label: str, depth: int) -> list[str]:
    """List a squashfs payload and inspect each regular file's bytes."""
    tool = shutil.which("unsquashfs")
    if tool is None:
        return [f"{label}: cannot inspect squashfs: unsquashfs is unavailable"]
    command = [tool, "-no-progress", "-pf", "-", str(path)]
    findings: list[str] = []
    with tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors)
        except OSError as error:
            return [f"{label}: cannot inspect squashfs: {error}"]
        with process:
            assert process.stdout is not None
            try:
                entries = _pseudo_entries(process.stdout)
            except (_Malformed, OSError) as error:
                process.kill()
                errors.seek(0)
                detail = errors.read(4096).decode("utf-8", "replace").strip()
                return [f"{label}: malformed squashfs container: {error}{': ' + detail if detail else ''}"]

            try:
                for name, kind, size in entries:
                    member_label = f"{label}!{name}"
                    finding = name_violation(name, member_label)
                    if finding is not None:
                        findings.append(finding)
                        if kind == b"R":
                            _discard(process.stdout, size)
                        continue
                    if kind != b"R":
                        continue
                    reader = _ExactReader(process.stdout, size)
                    findings.extend(_inspect_stream(reader, member_label, depth + 1))
                    _discard(reader, reader.remaining)
                trailing = process.stdout.read(1)
            except (_Malformed, OSError) as error:
                process.kill()
                return findings + [f"{label}: cannot inspect squashfs: {error}"]

            try:
                status = process.wait(timeout=SQUASHFS_TIMEOUT)
            except subprocess.TimeoutExpired:
                process.kill()
                return findings + [f"{label}: squashfs listing timed out"]
            if status != 0 or trailing:
                errors.seek(0)
                detail = errors.read(4096).decode("utf-8", "replace").strip()
                findings.append(
                    f"{label}: malformed squashfs container: unsquashfs exit {status}"
                    + (f": {detail}" if detail else ""))
    return findings


def violation(path: Path) -> str | None:
    findings = _inspect_file(Path(path), str(path), 0)
    return findings[0] if findings else None


def check(paths) -> list[str]:
    findings = []
    for path in iter_files(paths):
        findings.extend(_inspect_file(path, str(path), 0))
    return findings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", nargs="*", default=["."])
    args = parser.parse_args()
    findings = check(args.paths)
    for finding in findings:
        print(f"ERROR: {finding}", file=sys.stderr)
    if findings:
        print(f"radio_firmware_gate=failed findings={len(findings)}", file=sys.stderr)
        return 1
    print("radio_firmware_gate=passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
