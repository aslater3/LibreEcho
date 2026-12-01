#!/usr/bin/env python3
"""Check product isolation: other targets' images must not change.

A change for one product (target) leaves every other product's image
byte-identical apart from build metadata (versions, source IDs, provenance);
see docs/porting/product-isolation-check.md. This compares two build outputs
(the base and the head of a change) target by target.

For every target the head may not change, it unpacks the boot image
(Android header, MTK kernel wrapper, zImage, appended DTB, initramfs cpio)
and the feature payload manifests, masks only the declared metadata, and
reports each member that still differs. Targets the change declares are
compared too, but their differences are informational.

Usage:
  compare-target-images.py BASE_DIR HEAD_DIR [--allow T[,T]] [--pr-body FILE]
      [--base-meta LABEL=VALUE ...] [--head-meta LABEL=VALUE ...] [--json OUT]

BASE_DIR and HEAD_DIR are build outputs: build.sh run directories (boot.img,
features/, provenance.txt, release-source-commits.txt) or a flat release asset
set (libreecho-<slug>-...-boot.img, -build.json, -<feature>.manifest.json).

Exit status: 0 isolation holds, 1 a target outside the declared scope changed,
2 the inputs could not be compared.
"""
import argparse
import calendar
import hashlib
import importlib.util
import json
import lzma
import re
import struct
import sys
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location('promotion_parity', HERE / 'promotion_parity.py')
pp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pp)

TARGETS_DIR = HERE.parent.parent / 'release' / 'targets'
MKIMG_MAGIC = bytes.fromhex('88168858')
MKIMG_SIZE = 0x200
ZIMAGE_MAGIC = 0x016F2818
ZIMAGE_TABLE_MAGIC = 0x5A534C4B  # 'KLSZ', second word of the decompressor's .table
STUB_BSS_MAX = 0x10000  # decompressor .bss between _edata and _end
GZIP_MAGIC = b'\x1f\x8b\x08'
XZ_MAGIC = b'\xfd7zXZ\x00'
UI_MANIFEST = 'usr/local/share/libreecho/ui-manifest.txt'
TARGET_FILE = 'etc/libreecho/target'
RUN_MARKERS = ('manifest.json', 'provenance.txt', 'release-source-commits.txt')
# ui-manifest.txt keys that name the UI source, not its content.
UI_MANIFEST_SOURCE_KEYS = ('source_commit', 'source_diff_sha256', 'source_digest')
# KBUILD_BUILD_TIMESTAMP as build.sh formats it ('%a %b %e %H:%M:%S UTC %Y').
KBUILD_TIMESTAMP = re.compile(
    rb'(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) '
    rb'[ 0-3]\d \d\d:\d\d:\d\d UTC \d{4}')
# NT_GNU_BUILD_ID note with a 20-byte SHA-1 descriptor: a digest of the linked
# kernel, so it changes whenever the banner timestamp does.
GNU_BUILD_ID = re.compile(rb'\x04\x00\x00\x00\x14\x00\x00\x00\x03\x00\x00\x00GNU\x00(.{20})', re.S)
NEWC_HEADER = re.compile(rb'070701[0-9A-Fa-f]{104}')
VERSION = re.compile(r'\d+\.\d+\.\d+')
HEX40 = re.compile(r'[0-9a-f]{40}')
HEX_ID = re.compile(r'[0-9a-f]{12,64}')
# The only labels --base-meta/--head-meta may declare, and the value each takes.
CLI_META_LABELS = {
    'product': HEX40, 'platform': HEX40, 'linux': HEX40, 'ui': HEX40,
    'ui-source-digest': re.compile(r'[0-9a-f]{64}'), 'version': VERSION,
}


class InputError(Exception):
    """The builds cannot be compared (exit 2)."""


# --------------------------------------------------------------------------
# Build metadata: the only values that may differ in an untouched target.
# --------------------------------------------------------------------------

@dataclass
class Metadata:
    values: dict = field(default_factory=dict)  # label -> set[str]

    def add(self, label, value):
        if value is not None and not isinstance(value, str):
            raise InputError(f'metadata {label} is not a string: {value!r}')
        value = (value or '').strip()
        if value and value not in ('unknown', 'nogit'):
            self.values.setdefault(label, set()).add(value)

    def merge(self, other):
        for label, values in other.values.items():
            for value in values:
                self.add(label, value)

    def patterns(self):
        """(compiled regex, token) pairs, longest values first."""
        result = []
        for label in sorted(self.values):
            token = b'<meta:' + label.encode() + b'>'
            for value in self.values[label]:
                forms = []
                if label == 'version':
                    if not VERSION.fullmatch(value):
                        raise InputError(f'version metadata is not X.Y.Z: {value!r}')
                    # Only whole version strings, never a prefix of 0.15.10.
                    forms.append(rb'(?<![0-9A-Za-z.+-])' + re.escape(value.encode())
                                 + rb'(?![0-9A-Za-z+-]|\.[0-9])')
                elif HEX40.fullmatch(value):
                    forms.append(re.escape(value.encode()))
                    forms.append(rb'(?<![0-9a-f])' + re.escape(value[:12].encode()) + rb'(?![0-9a-f])')
                elif HEX_ID.fullmatch(value):
                    forms.append(re.escape(value.encode()))
                else:
                    raise InputError(f'metadata {label}={value!r} is not a version or hex id')
                result.extend((len(value), re.compile(form), token) for form in forms)
        return [(rx, token) for _, rx, token in sorted(result, key=lambda r: -r[0])]


def mask(data, metadata):
    """Mask declared metadata values; return (data, labels that matched)."""
    used = set()
    for rx, token in metadata.patterns():
        data, count = rx.subn(token, data)
        if count:
            used.add(token[6:-1].decode())
    return data, used


def read_key_values(path):
    result = {}
    if path.is_file():
        for line in path.read_text(errors='replace').splitlines():
            key, sep, value = line.partition('=')
            if sep:
                result[key.strip()] = value.strip()
    return result


# --------------------------------------------------------------------------
# Boot image parsing (Android v0 header via promotion_parity.boot_parts).
# --------------------------------------------------------------------------

def boot_sections(data):
    try:
        parts = pp.boot_parts(data)
    except pp.ParityError as exc:
        raise InputError(str(exc)) from exc
    kernel_size, _, ramdisk_size, _, second_size, _, _, page = struct.unpack('<8I', data[8:40])

    def pad(n):
        return (n + page - 1) // page * page

    end = page + pad(kernel_size) + pad(ramdisk_size) + pad(second_size)
    parts['tail_nonzero'] = data[end:].strip(b'\0') != b''
    parts['tail'] = data[end:]
    return parts


def split_kernel(kernel):
    """MTK 'KERNEL' wrapper -> header (size masked), zImage, appended DTB."""
    if kernel[:4] != MKIMG_MAGIC or len(kernel) < MKIMG_SIZE:
        return {'kernel': kernel}
    header = bytearray(kernel[:MKIMG_SIZE])
    header[4:8] = bytes(4)  # payload size: follows from the compared payload
    payload = kernel[MKIMG_SIZE:]
    parts = {'mtk-header': bytes(header)}
    if len(payload) >= 0x30 and struct.unpack_from('<I', payload, 0x24)[0] == ZIMAGE_MAGIC:
        end = struct.unpack_from('<I', payload, 0x2c)[0]
        if not 0x30 <= end <= len(payload):
            raise InputError('zImage end field is outside the kernel payload')
        parts['zImage'] = payload[:end]
        parts['dtb'] = payload[end:]
    else:
        parts['kernel-payload'] = payload
    return parts


def gzip_stream(blob, start=0):
    """First complete gzip member at or after start: (offset, end, data)."""
    offset = blob.find(GZIP_MAGIC, start)
    while offset >= 0:
        stream = zlib.decompressobj(31)
        try:
            data = stream.decompress(blob[offset:])
            if stream.eof:
                return offset, len(blob) - len(stream.unused_data), data
        except zlib.error:
            pass
        offset = blob.find(GZIP_MAGIC, offset + 1)
    return None


def kbuild_epochs(vmlinux):
    epochs = set()
    for match in KBUILD_TIMESTAMP.finditer(vmlinux):
        stamp = time.strptime(match.group().decode().replace('  ', ' 0'), '%a %b %d %H:%M:%S UTC %Y')
        epochs.add(calendar.timegm(stamp))
    return epochs


def normalise_vmlinux(vmlinux):
    """Mask the kernel build timestamp, the values derived from it, and the build id."""
    epochs = kbuild_epochs(vmlinux)
    data = KBUILD_TIMESTAMP.sub(b'<kbuild-timestamp>', vmlinux)
    data = GNU_BUILD_ID.sub(lambda m: m.group()[:16] + b'<build-id>' + b'\0' * 10, data)
    stamps = {b'%08X' % e for e in epochs} | {b'%08x' % e for e in epochs}

    def mtime(match):
        header = match.group()
        if header[46:54] in stamps:  # c_mtime of the built-in initramfs
            return header[:46] + b'<kbts...' + header[54:]
        return header
    return NEWC_HEADER.sub(mtime, data), bool(epochs)


def word(blob, offset):
    return struct.unpack_from('<I', blob, offset)[0]


def stub_words(blob, start, end):
    return [word(blob, o) for o in range(start, end - 3, 4)]


@dataclass
class ZImageLayout:
    """Where the ARM decompressor's link-time addresses point (offset = address).

    arch/arm/boot/compressed/vmlinux.lds: .text, .table, .rodata, then
    .piggydata (the compressed kernel, input_data .. input_data_end), then
    ALIGN(4): .got.plt and .got, a pad to ALIGN(8) = _edata = the file end,
    then __bss_start (= _edata), .bss, _end, the stack.
    """
    piggy_start: int
    piggy_end: int       # input_data_end; __piggy_size_addr = piggy_end - 4
    got: int             # _etext = _GLOBAL_OFFSET_TABLE_ = ALIGN(4) after the piggy
    edata: int           # header word 0x2c (_magic_end) = __bss_start
    end: int             # _end, from LC0
    table: int           # header word 0x38 (_magic_table)
    lc0: int             # LC0: .word LC0, __bss_start, _end, _got_start, _got_end

    def shift_to(self, other, address):
        """Address in this image -> the same symbol's address in other, or None."""
        if self.piggy_end - 4 <= address <= self.piggy_end:
            return address + other.piggy_end - self.piggy_end
        if max(self.got, self.piggy_end + 1) <= address < self.edata:
            return address + other.got - self.got
        if self.edata <= address <= self.end:
            return address + other.edata - self.edata
        return None


def zimage_layout(blob, piggy):
    """Find the decompressor's address slots, or None when the layout is not the known one."""
    start, end = piggy[0], piggy[1]
    if len(blob) < 0x40 or word(blob, 0x2c) != len(blob) or len(blob) % 8:
        return None
    table = word(blob, 0x38)
    if not 0x40 <= table <= start - 12 or table % 4 or word(blob, table + 4) != ZIMAGE_TABLE_MAGIC:
        return None
    edata = len(blob)
    # LC0 is the only word in the stub that holds its own address, followed
    # by __bss_start (= _edata, already 8-aligned).
    for lc0 in range(0x40, start - 36, 4):
        if word(blob, lc0) == lc0 and word(blob, lc0 + 4) == edata:
            break
    else:
        return None
    _end = word(blob, lc0 + 8)
    if not edata <= _end <= edata + STUB_BSS_MAX:
        return None
    return ZImageLayout(start, end, (end + 3) & ~3, edata, _end, table, lc0)


def stub_slot(o, a, b, la, lb):
    """Name of the known address slot at prefix offset o whose a->b change is
    exactly the layout shift, or None. Every other stub word must be equal."""
    wa, wb = word(a, o), word(b, o)
    if o == 0x2c:
        return '_magic_end' if (wa, wb) == (la.edata, lb.edata) else None
    if o == la.table + 8:  # .table: __piggy_size_addr - _start
        return 'table piggy size' if (wa, wb) == (la.piggy_end - 4, lb.piggy_end - 4) else None
    if la.lc0 + 4 <= o <= la.lc0 + 16:  # LC0: __bss_start, _end, _got_start, _got_end
        return 'LC0' if la.shift_to(lb, wa) == wb else None
    lc1 = la.lc0 + 20
    if o == lc1:  # .L_user_stack_end - LC1 (the stack follows _end)
        return 'LC1 stack' if wa + lc1 - la.end == wb + lc1 - lb.end > 0 else None
    if o == lc1 + 4:  # _edata - LC1
        return 'LC1 edata' if (wa + lc1, wb + lc1) == (la.edata, lb.edata) else None
    if o == lc1 + 8:  # .Lheadroom: _end - restart + constant
        return 'headroom' if wb - wa == lb.end - la.end else None
    if o == lc1 + 12:  # .Linflated_image_size_offset: (input_data_end - 4) - .
        return 'inflated size' if (wa + o, wb + o) == (la.piggy_end - 4, lb.piggy_end - 4) else None
    # A -fpic GOT reference in the C decompressor: ldr rX, [pc, #imm] loads
    # this literal and add rX, pc, rX turns it into a GOT entry's address.
    for load in range(max(0, o - 8 - 4095) & ~3, o - 7, 4):
        insn = word(a, load)
        if insn & 0x0F7F0000 != 0x051F0000 or insn >> 28 == 0xF:
            continue
        offset = insn & 0xFFF
        if load + 8 + (offset if insn & 0x00800000 else -offset) != o:
            continue
        rt = (insn >> 12) & 0xF
        for site in range(load + 4, min(load + 20, la.piggy_start - 3), 4):
            add = word(a, site)
            if add & 0x0FFFFFFF == 0x008F0000 | rt << 12 | rt and add >> 28 != 0xF:
                ta, tb = wa + site + 8, wb + site + 8
                if max(la.got, la.piggy_end + 1) <= ta < la.edata and la.shift_to(lb, ta) == tb:
                    return 'GOT reference'
                return None
    return None


def compare_zimage(a, b):
    """(equal_after_masking, labels, detail) for two ARM zImages."""
    if a == b:
        return True, set(), ''
    pa, pb = gzip_stream(a), gzip_stream(b)
    if not pa or not pb:
        return False, set(), 'zImage payload is not gzip; cannot normalise, raw bytes differ'
    va, ka = normalise_vmlinux(pa[2])
    vb, kb = normalise_vmlinux(pb[2])
    if va != vb:
        return False, set(), f'decompressed kernel differs at offset 0x{first_difference(va, vb):x}'
    # The decompressor around the compressed kernel is the same code. Only its
    # known address slots may change, each by exactly the shift of the symbol
    # it names when the compressed kernel's size changes.
    if pa[0] != pb[0] or a[pa[0] & ~3:pa[0]] != b[pb[0] & ~3:pb[0]]:
        return False, set(), 'zImage decompressor differs'
    la, lb = zimage_layout(a, pa), zimage_layout(b, pb)
    if not la or not lb or (la.table, la.lc0) != (lb.table, lb.lc0):
        return False, set(), 'zImage decompressor layout not recognised; raw bytes differ'
    for o in range(0, pa[0] - 3, 4):
        if word(a, o) != word(b, o) and not stub_slot(o, a, b, la, lb):
            return False, set(), f'zImage decompressor differs at 0x{o:x} (not a relocated address slot)'
    # After the piggy: zero padding to ALIGN(4), the GOT (absolute addresses),
    # then zero padding to _edata.
    if a[la.piggy_end:la.got].strip(b'\0') or b[lb.piggy_end:lb.got].strip(b'\0'):
        return False, set(), 'zImage data after the compressed kernel differs'
    got_a, got_b = stub_words(a, la.got, la.edata), stub_words(b, lb.got, lb.edata)
    while got_a and not got_a[-1]:
        got_a.pop()
    while got_b and not got_b[-1]:
        got_b.pop()
    if len(got_a) != len(got_b) or any(
            wa != wb and la.shift_to(lb, wa) != wb for wa, wb in zip(got_a, got_b)):
        return False, set(), 'zImage GOT differs beyond relocated addresses'
    labels = {'kbuild-timestamp'} if (ka or kb) else set()
    return True, labels, 'equal after masking the kernel build timestamp and build id'


def compare_blob(name, a, b):
    """Compare an opaque kernel blob; gunzip it when it is a gzip stream."""
    if a == b:
        return True, set(), ''
    ga, gb = gzip_stream(a), gzip_stream(b)
    if ga and gb and ga[0] == gb[0] == 0 and a[ga[1]:] == b[gb[1]:]:
        va, ka = normalise_vmlinux(ga[2])
        vb, kb = normalise_vmlinux(gb[2])
        if va == vb:
            return True, {'kbuild-timestamp'} if (ka or kb) else set(), 'equal after masking'
        return False, set(), f'decompressed {name} differs at offset 0x{first_difference(va, vb):x}'
    return False, set(), f'{name} differs at offset 0x{first_difference(a, b):x}'


def first_difference(a, b):
    for index, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return index
    return min(len(a), len(b))


# --------------------------------------------------------------------------
# Initramfs (newc cpio).
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Member:
    mode: int
    uid: int
    gid: int
    nlink: int
    mtime: int
    rdev: tuple
    data: bytes

    def attributes(self):
        return (oct(self.mode), self.uid, self.gid, self.nlink, self.mtime, self.rdev)


def cpio_members(ramdisk):
    if ramdisk[:6] == XZ_MAGIC:
        raw = lzma.decompress(ramdisk, format=lzma.FORMAT_XZ)
    elif ramdisk[:3] == GZIP_MAGIC:
        raw = zlib.decompress(ramdisk, 31)
    else:
        raise InputError('ramdisk is neither xz nor gzip')
    members, off = {}, 0
    while True:
        if raw[off:off + 6] != b'070701':
            raise InputError(f'bad newc header at offset {off}')
        f = [int(raw[off + 6 + i * 8:off + 14 + i * 8], 16) for i in range(13)]
        name_start = off + 110
        name = raw[name_start:name_start + f[11] - 1].decode('utf-8', 'surrogateescape')
        data_start = (name_start + f[11] + 3) & ~3
        data = raw[data_start:data_start + f[6]]
        off = (data_start + f[6] + 3) & ~3
        if name == 'TRAILER!!!':
            return members
        name = re.sub(r'^\./', '', name) or '.'
        if name in members:
            raise InputError(f'duplicate initramfs member {name}')
        # f[0] is the inode number: an archive artefact, not content.
        members[name] = Member(f[1], f[2], f[3], f[4], f[5], (f[9], f[10]), data)


def normalise_ui_manifest(data, members_a, members_b):
    """Mask UI source IDs; a file= record whose file ships in both images is
    compared as that member instead of by its recorded digest."""
    lines = []
    for line in data.decode('utf-8', 'surrogateescape').splitlines():
        key, _, value = line.partition('=')
        if key in UI_MANIFEST_SOURCE_KEYS:
            line = f'{key}=<meta:ui-{key}>'
        elif key == 'file':
            path = value.split(' sha256=')[0]
            for candidate in ('usr/local/' + path, path):
                if candidate in members_a and candidate in members_b:
                    line = f'file={path} sha256=<member:{candidate}>'
                    break
        lines.append(line)
    return '\n'.join(lines).encode('utf-8', 'surrogateescape')


# --------------------------------------------------------------------------
# Build discovery.
# --------------------------------------------------------------------------

@dataclass
class Unit:
    target: str
    boot: Path
    features: dict  # feature id -> (manifest path, payload path or None)
    meta: Metadata
    image: bytes = b''


def image_target(data):
    members = cpio_members(boot_sections(data)['ramdisk'])
    identity = members.get(TARGET_FILE)
    if identity is None:
        raise InputError(f'boot image has no {TARGET_FILE}')
    values = read_identity(identity.data)
    if 'target_id' not in values:
        raise InputError(f'{TARGET_FILE} has no target_id')
    return values['target_id']


def read_identity(data):
    result = {}
    for line in data.decode('utf-8', 'replace').splitlines():
        key, sep, value = line.partition('=')
        if sep:
            result[key] = value
    return result


def run_metadata(run):
    meta = Metadata()
    commits = read_key_values(run / 'release-source-commits.txt')
    for key in ('product', 'platform', 'linux', 'ui'):
        meta.add(key, commits.get(key))
    meta.add('ui-source-digest', commits.get('ui_source_digest'))
    meta.add('version', commits.get('version'))
    provenance = read_key_values(run / 'provenance.txt')
    for key in ('build_git_head', 'product_git_head', 'tooling_git_head', 'kernel_git_head'):
        meta.add(key.replace('_git_head', '') + '-head', provenance.get(key))
    return meta


def build_json_metadata(path):
    meta = Metadata()
    if path.is_file():
        build = json.loads(path.read_text())
        sources = build.get('sources') or {}
        if not isinstance(sources, dict):
            raise InputError(f'{path}: sources is not an object')
        for key, value in sources.items():
            # Stable and signed dev builds record {name: commit}; unsigned dev
            # builds (prepare-dev-release.py) {name: {repository, commit}}.
            if isinstance(value, dict):
                value = value.get('commit')
            meta.add(key, value)
        meta.add('version', build.get('ota_release'))
    return meta


def discover(root):
    root = Path(root)
    if not root.is_dir():
        raise InputError(f'not a directory: {root}')
    units = {}

    def register(unit):
        if unit.target in units:
            raise InputError(f'{root}: two boot images for target {unit.target}: '
                             f'{units[unit.target].boot} and {unit.boot}')
        units[unit.target] = unit

    for boot in sorted(root.rglob('boot.img')):  # build.sh run directories
        run = boot.parent
        if not any((run / name).is_file() for name in RUN_MARKERS):
            continue  # a loose copy, not a build.sh run
        data = boot.read_bytes()
        features = {}
        for manifest in sorted((run / 'features').glob('*.manifest.json')):
            fid = manifest.name[:-len('.manifest.json')]
            payload = run / 'features' / f'{fid}.squashfs'
            features[fid] = (manifest, payload if payload.is_file() else None)
        register(Unit(image_target(data), boot, features, run_metadata(run), data))
    for boot in sorted(root.rglob('libreecho-*-boot.img')):  # flat release assets
        prefix = boot.name[:-len('-boot.img')]
        data = boot.read_bytes()
        features = {}
        for manifest in sorted(boot.parent.glob(f'{prefix}-*.manifest.json')):
            fid = manifest.name[len(prefix) + 1:-len('.manifest.json')]
            payload = boot.parent / f'{prefix}-{fid}.squashfs'
            features[fid] = (manifest, payload if payload.is_file() else None)
        register(Unit(image_target(data), boot, features,
                      build_json_metadata(boot.parent / f'{prefix}-build.json'), data))
    if not units:
        raise InputError(f'{root}: no boot images found')
    return units


# --------------------------------------------------------------------------
# Comparison.
# --------------------------------------------------------------------------

@dataclass
class Finding:
    component: str
    member: str
    detail: str
    metadata_only: bool = False
    labels: tuple = ()

    def line(self):
        where = f'{self.component}:{self.member}' if self.member else self.component
        kind = 'metadata' if self.metadata_only else 'DIFFERS'
        label = f' [{", ".join(self.labels)}]' if self.labels else ''
        return f'{kind:8} {where}: {self.detail}{label}'


def mask_build_id(data):
    """An ELF GNU build id is a digest of the linked file, so it follows any
    masked string; the bytes it digests are compared themselves."""
    if data[:4] != b'\x7fELF':
        return data
    return GNU_BUILD_ID.sub(lambda m: m.group()[:16] + b'<build-id>' + b'\0' * 10, data)


def compare_bytes(component, member, a, b, meta_a, meta_b, findings):
    if a == b:
        return
    ma, used_a = mask(a, meta_a)
    mb, used_b = mask(b, meta_b)
    # Name only the metadata whose value actually differs between the builds.
    labels = {label for label in used_a | used_b
              if meta_a.values.get(label) != meta_b.values.get(label)}
    if ma != mb and mask_build_id(ma) == mask_build_id(mb):
        labels.add('elf-build-id')
    ma, mb = mask_build_id(ma), mask_build_id(mb)
    labels = tuple(sorted(labels))
    if ma == mb:
        findings.append(Finding(component, member, 'equal after masking metadata', True, labels))
    else:
        findings.append(Finding(component, member,
                                f'content differs ({len(a)} -> {len(b)} bytes, '
                                f'first difference at 0x{first_difference(ma, mb):x})'))


def compare_boot(base, head):
    findings = []
    if base.image == head.image:
        return findings
    a, b = boot_sections(base.image), boot_sections(head.image)
    if a['header'] != b['header']:
        findings.append(Finding('boot', 'android-header', 'header differs beyond sizes and id'))
    if a['second'] != b['second']:
        findings.append(Finding('boot', 'second', 'second-stage section differs'))
    if (a['tail_nonzero'] or b['tail_nonzero']) and a['tail'] != b['tail']:
        findings.append(Finding('boot', 'padding', 'data after the last section differs'))
    ka, kb = split_kernel(a['kernel']), split_kernel(b['kernel'])
    if set(ka) != set(kb):
        findings.append(Finding('kernel', '', f'kernel layout differs: {sorted(ka)} vs {sorted(kb)}'))
    else:
        for part in ka:
            if ka[part] == kb[part]:
                continue
            if part == 'zImage':
                equal, labels, detail = compare_zimage(ka[part], kb[part])
            elif part in ('kernel', 'kernel-payload'):
                equal, labels, detail = compare_blob(part, ka[part], kb[part])
            else:
                equal, labels, detail = False, set(), (
                    f'differs at offset 0x{first_difference(ka[part], kb[part]):x}')
            findings.append(Finding('kernel', part, detail, equal, tuple(sorted(labels))))
    ma, mb = cpio_members(a['ramdisk']), cpio_members(b['ramdisk'])
    for name in sorted(set(ma) | set(mb)):
        if name not in ma:
            findings.append(Finding('initramfs', name, 'added'))
        elif name not in mb:
            findings.append(Finding('initramfs', name, 'removed'))
        elif ma[name] != mb[name]:
            x, y = ma[name], mb[name]
            if x.attributes() != y.attributes():
                findings.append(Finding('initramfs', name,
                                        f'attributes differ {x.attributes()} -> {y.attributes()}'))
            da, db = x.data, y.data
            if name == UI_MANIFEST:
                da = normalise_ui_manifest(da, ma, mb)
                db = normalise_ui_manifest(db, ma, mb)
                if da == db:
                    findings.append(Finding('initramfs', name, 'equal after masking UI source ids',
                                            True, ('ui-source-ids',)))
                    continue
            compare_bytes('initramfs', name, da, db, base.meta, head.meta, findings)
    return findings


def load_manifest(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise InputError(f'unreadable feature manifest {path}: {exc}') from exc


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def compare_features(base, head):
    findings = []
    for fid in sorted(set(base.features) | set(head.features)):
        if fid not in base.features or fid not in head.features:
            findings.append(Finding('feature', fid, 'added' if fid in head.features else 'removed'))
            continue
        records = []
        for manifest_path, payload in (base.features[fid], head.features[fid]):
            manifest = load_manifest(manifest_path)
            recorded = (manifest.get('payload') or {}).get('sha256')
            if payload is not None and recorded and file_sha256(payload) != recorded:
                raise InputError(f'{payload} does not match its manifest digest')
            records.append(manifest)
        ma, mb = records
        if ma == mb:
            continue
        fa, fb = ma.get('files') or {}, mb.get('files') or {}
        for path in sorted(set(fa) | set(fb)):
            if path not in fa:
                findings.append(Finding('feature', f'{fid}/{path}', 'added'))
            elif path not in fb:
                findings.append(Finding('feature', f'{fid}/{path}', 'removed'))
            elif fa[path] != fb[path]:
                findings.append(Finding('feature', f'{fid}/{path}',
                                        f'{fa[path].get("sha256", "?")[:12]} -> '
                                        f'{fb[path].get("sha256", "?")[:12]}'))
        rest_a = {k: v for k, v in ma.items() if k not in ('files', 'payload')}
        rest_b = {k: v for k, v in mb.items() if k not in ('files', 'payload')}
        if rest_a != rest_b:
            findings.append(Finding('feature', fid, 'manifest fields differ'))
        if fa == fb and (ma.get('payload') or {}).get('sha256') != (mb.get('payload') or {}).get('sha256'):
            findings.append(Finding('feature', fid,
                                    'squashfs container differs although every file is identical'))
    return findings


def compare_builds(base_units, head_units):
    """Per target: (status, findings). status: identical, metadata, differs,
    added or removed."""
    result = {}
    for target in sorted(set(base_units) | set(head_units)):
        if target not in head_units:
            result[target] = ('removed', [])
            continue
        if target not in base_units:
            result[target] = ('added', [])
            continue
        base, head = base_units[target], head_units[target]
        findings = compare_boot(base, head) + compare_features(base, head)
        if any(not f.metadata_only for f in findings):
            status = 'differs'
        elif findings:
            status = 'metadata'
        else:
            status = 'identical'
        result[target] = (status, findings)
    return result


def violations(result, allowed):
    return sorted(t for t, (status, _) in result.items()
                  if status in ('differs', 'added', 'removed') and t not in allowed)


# --------------------------------------------------------------------------
# Scope declaration.
# --------------------------------------------------------------------------

def known_targets(directory=TARGETS_DIR):
    ids = set()
    for path in sorted(Path(directory).glob('*.json')):
        target = json.loads(path.read_text()).get('target_id')
        if target:
            ids.add(target)
    return ids


def parse_scope(text, known):
    """'Targets:' line of a PR body -> allowed targets (or None if absent)."""
    lines = [m.group(1) for m in re.finditer(r'(?im)^[ \t]*Targets:[ \t]*(.*?)[ \t]*$', text)]
    if not lines:
        return None
    if len(lines) > 1:
        raise InputError('the pull request body has more than one Targets: line')
    names = [n for n in re.split(r'[\s,]+', lines[0].strip('`')) if n]
    if names == ['all']:
        return set(known)
    if names == ['none'] or not names:
        return set()
    unknown = sorted(set(names) - set(known))
    if unknown:
        raise InputError(f'Targets: names unknown targets {unknown}; known: {sorted(known)}')
    return set(names)


def parse_meta(pairs):
    meta = Metadata()
    for pair in pairs or ():
        label, sep, value = pair.partition('=')
        if not sep:
            raise InputError(f'metadata must be LABEL=VALUE: {pair!r}')
        if label not in CLI_META_LABELS:
            raise InputError(f'metadata label {label!r} is not one of {sorted(CLI_META_LABELS)}')
        if not CLI_META_LABELS[label].fullmatch(value):
            raise InputError(f'metadata {label}={value!r} is not a valid {label} value')
        meta.add(label, value)
    return meta


def report(result, allowed, scope_source):
    lines = [f'Scope ({scope_source}): '
             + (', '.join(sorted(allowed)) if allowed else 'no target may change')]
    for target, (status, findings) in result.items():
        role = 'may change' if target in allowed else 'must be identical'
        verdict = 'ok'
        if status in ('differs', 'added', 'removed'):
            verdict = 'allowed' if target in allowed else 'FAIL'
        lines.append(f'{target} ({role}): {status} -> {verdict}')
        lines.extend('  ' + f.line() for f in findings)
    bad = violations(result, allowed)
    lines.append('RESULT: ' + ('FAIL: product isolation broken for ' + ', '.join(bad) if bad
                               else 'PASS'))
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('base', type=Path)
    parser.add_argument('head', type=Path)
    parser.add_argument('--allow', default=None,
                        help='comma-separated targets the change may alter (overrides --pr-body)')
    parser.add_argument('--pr-body', type=Path, help='file with the pull request body (Targets: line)')
    parser.add_argument('--targets-dir', type=Path, default=TARGETS_DIR)
    labels = ', '.join(sorted(CLI_META_LABELS))
    parser.add_argument('--base-meta', action='append', metavar='LABEL=VALUE',
                        help=f'extra base build metadata; LABEL is one of {labels}')
    parser.add_argument('--head-meta', action='append', metavar='LABEL=VALUE',
                        help=f'extra head build metadata; LABEL is one of {labels}')
    parser.add_argument('--json', type=Path, help='write the full result as JSON')
    args = parser.parse_args(argv)
    try:
        base_units, head_units = discover(args.base), discover(args.head)
        known = known_targets(args.targets_dir) | set(base_units) | set(head_units)
        if args.allow is not None:
            allowed = parse_scope('Targets: ' + args.allow.replace(',', ' '), known)
            scope_source = '--allow'
        elif args.pr_body is not None:
            allowed = parse_scope(args.pr_body.read_text(), known)
            scope_source = 'PR body Targets: line'
            if allowed is None:
                allowed, scope_source = set(), 'no Targets: line in the PR body'
        else:
            allowed, scope_source = set(), 'none declared'
        base_meta, head_meta = parse_meta(args.base_meta), parse_meta(args.head_meta)
        for unit in base_units.values():
            unit.meta.merge(base_meta)
        for unit in head_units.values():
            unit.meta.merge(head_meta)
        result = compare_builds(base_units, head_units)
    except InputError as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2
    print(report(result, allowed, scope_source))
    if args.json:
        args.json.write_text(json.dumps({
            'schema': 'libreecho-target-isolation-v1',
            'allowed': sorted(allowed),
            'violations': violations(result, allowed),
            'targets': {t: {'status': s, 'findings': [f.__dict__ for f in fs]}
                        for t, (s, fs) in result.items()},
        }, indent=1, sort_keys=True, default=list) + '\n')
    return 1 if violations(result, allowed) else 0


if __name__ == '__main__':
    sys.exit(main())
