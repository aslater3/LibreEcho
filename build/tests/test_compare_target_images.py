import calendar
import gzip
import hashlib
import importlib.util
import io
import json
import lzma
import struct
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'build' / 'ci' / 'compare-target-images.py'
spec = importlib.util.spec_from_file_location('compare_target_images', SCRIPT)
cti = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cti)

PAGE = 2048
TS_A = 'Thu Nov 26 10:00:00 UTC 2026'
TS_B = 'Sat Nov 28 21:07:45 UTC 2026'
UI_A, UI_B = 'a' * 40, 'b' * 40
DIGEST_A, DIGEST_B = 'c' * 64, 'd' * 64
SLUGS = {'radar_puffin': 'radar-puffin', 'biscuit': 'biscuit', 'lidar': 'lidar'}


def newc(files, mtime=0):
    out = bytearray()
    entries = [('.', 0o40755, b'')] + [(n, 0o100755 if n.startswith('usr/local/sbin') else 0o100644, d)
                                        for n, d in sorted(files.items())]
    for ino, (name, mode, data) in enumerate(entries + [('TRAILER!!!', 0, b'')], 1):
        raw = name.encode() + b'\0'
        fields = [ino, mode, 0, 0, 1, mtime, len(data), 0, 0, 0, 0, len(raw), 0]
        out += b'070701' + b''.join(b'%08X' % f for f in fields) + raw
        out += bytes(-len(out) % 4)
        out += data
        out += bytes(-len(out) % 4)
    return bytes(out)


def vmlinux(timestamp=TS_A, code=b'kernel code'):
    epoch = calendar.timegm(time.strptime(timestamp.replace('  ', ' 0'), '%a %b %d %H:%M:%S UTC %Y'))
    banner = b'Linux version 6.18.65 (libreecho@libreecho) #1 SMP PREEMPT ' + timestamp.encode()
    note = (b'\x04\x00\x00\x00\x14\x00\x00\x00\x03\x00\x00\x00GNU\x00'
            + hashlib.sha1(code + banner).digest())
    builtin_initramfs = newc({'dev/console': b''}, mtime=epoch)
    return b'\0' * 64 + code + b'\0' + banner + b'\n\0' + note + builtin_initramfs + b'\0' * 32


def zimage(kernel=None, level=9, stray_address_at=None):
    """ARM zImage laid out like arch/arm/boot/compressed/vmlinux.lds:
    header, LC0/LC1, a -fpic GOT reference, .table, gzip piggy, GOT, _edata."""
    kernel = kernel if kernel is not None else vmlinux()
    piggy = gzip.compress(kernel, level, mtime=0)
    start = 0x400
    end = start + len(piggy)                      # input_data_end
    got = (end + 3) & ~3                          # _GLOBAL_OFFSET_TABLE_
    got_start = got + 12                          # after .got.plt
    edata = (got_start + 4 * 4 + 1 + 7) & ~7      # .got, BYTE(0), ALIGN(8)
    bss_end = edata + 0x18                        # _end
    stack_end = ((bss_end + 7) & ~7) + 0x1000
    image = bytearray(edata)
    struct.pack_into('<III', image, 0x24, cti.ZIMAGE_MAGIC, 0, edata)
    struct.pack_into('<II', image, 0x30, 0x04030201, 0x45454545)
    struct.pack_into('<I', image, 0x38, 0x300)    # _magic_table
    struct.pack_into('<I', image, 0x80, 0xE3A00000)  # stub code: mov r0, #0
    # ldr r4, [pc, #0x78] -> literal at 0x280; add r4, pc, r4 at 0x208.
    struct.pack_into('<II', image, 0x200, 0xE59F4078, 0xE1A00000)
    struct.pack_into('<I', image, 0x208, 0xE08F4004)
    struct.pack_into('<I', image, 0x280, got_start - (0x208 + 8))
    struct.pack_into('<5I', image, 0x29c, 0x29c, edata, bss_end, got_start, got_start + 16)
    struct.pack_into('<4I', image, 0x2b0, stack_end - 0x2b0, edata - 0x2b0,
                     bss_end - 0xdc + 16384 + 1024 * 1024, (end - 4) - 0x2bc)
    struct.pack_into('<7I', image, 0x300, 6, cti.ZIMAGE_TABLE_MAGIC, end - 4, 0x83200, 0x8000, 0x10000, 0)
    if stray_address_at is not None:  # an address-like word in code: not a slot
        struct.pack_into('<I', image, stray_address_at, end)
    image[start:end] = piggy
    struct.pack_into('<4I', image, got_start, end, start, edata + 4, bss_end - 4)
    return bytes(image)


def dtb(model=b'radar'):
    raw = b'\xd0\x0d\xfe\xed' + struct.pack('>I', 64) + model.ljust(56, b'\0')
    padded = bytearray(0x10000)
    padded[:len(raw)] = raw
    struct.pack_into('>I', padded, 4, 0x10000)
    return bytes(padded)


def web_binary(ui=UI_A, digest=DIGEST_A, version='0.15.0', code=b'web code'):
    note = (b'\x04\x00\x00\x00\x14\x00\x00\x00\x03\x00\x00\x00GNU\x00'
            + hashlib.sha1(ui.encode() + digest.encode() + code).digest())
    return (b'\x7fELF' + b'\0' * 60 + note + code + b'\0LibreEcho OS ' + version.encode()
            + b'\0' + version.encode() + b'\0' + digest.encode() + b'\0' + ui.encode() + b'\0')


def ui_manifest(ui=UI_A, diff='e' * 64, web=None):
    web = web if web is not None else web_binary(ui)
    return (f'schema=1\nsource_commit={ui}\nui_ota_adapter_sha256={"f" * 64}\n'
            f'source_diff_sha256={diff}\n'
            f'file=sbin/libreecho-web sha256={hashlib.sha256(web).hexdigest()}\n'
            f'file=share/libreecho/not-shipped sha256={"1" * 64}\n').encode()


def rootfs(target, ui=UI_A, digest=DIGEST_A, version='0.15.0', extra=None):
    web = web_binary(ui, digest, version)
    files = {
        'init': b'#!/bin/sh\n',
        'etc/libreecho/target': f'target_id={target}\nrelease_slug={SLUGS[target]}\n'.encode(),
        'etc/libreecho/update-channel': b'dev\n',
        'usr/local/sbin/libreecho-web': web,
        'usr/local/share/libreecho/ui-manifest.txt': ui_manifest(ui, web=web),
    }
    files.update(extra or {})
    return files


def boot(files, kernel_image=None, dtb_blob=None):
    payload = (kernel_image if kernel_image is not None else zimage()) + (dtb_blob or dtb())
    mkimg = bytearray(cti.MKIMG_SIZE)
    mkimg[:4] = cti.MKIMG_MAGIC
    mkimg[8:14] = b'KERNEL'
    struct.pack_into('<I', mkimg, 4, len(payload))
    kernel = bytes(mkimg) + payload
    ramdisk = lzma.compress(newc(files), format=lzma.FORMAT_XZ, check=lzma.CHECK_CRC32)
    header = bytearray(PAGE)
    header[:8] = b'ANDROID!'
    header[8:40] = struct.pack('<8I', len(kernel), 0x40008000, len(ramdisk), 0x43478000,
                               0, 0, 0x44000100, PAGE)
    header[64:86] = b'bootopt=64S3,32N2,32N2'
    header[576:596] = hashlib.sha1(kernel + ramdisk).digest()

    def pad(b):
        return b + bytes(-len(b) % PAGE)

    image = bytes(header) + pad(kernel) + pad(ramdisk)
    return image + bytes(4 * PAGE)


def feature_manifest(fid, files):
    return {'feature_id': fid, 'format': 'squashfs-lz4', 'schema_version': 1,
            'payload': {'filename': f'{fid}.squashfs',
                        'sha256': hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
                        'size': 4096},
            'files': files}


FEATURE_FILES = {'usr/local/sbin/libreecho-ttsd': {'mode': '0755', 'sha256': '2' * 64, 'size': 10}}


REPOSITORIES = {'product': 'LibreEcho', 'platform': 'LibreEcho-Platform',
                'linux': 'LibreEcho-Linux', 'ui': 'LibreEcho-UI'}


def dev_release_sources(sources):
    """build.json 'sources' as prepare-dev-release.py writes it for unsigned dev builds."""
    return {name: {'repository': f'https://github.com/aslater3/{REPOSITORIES[name]}', 'commit': commit}
            for name, commit in sources.items()}


def write_flat(root, targets, sources=None, version='0.15.0', features=None, dev_release=False):
    """Flat release asset set; targets: {target: boot image bytes}."""
    root.mkdir(parents=True, exist_ok=True)
    sources = sources or {'product': '1' * 40, 'platform': '2' * 40, 'linux': '3' * 40, 'ui': UI_A}
    for target, image in targets.items():
        prefix = f'libreecho-{SLUGS[target]}-build-1234567-{"0" * 16}-{"1" * 16}'
        (root / f'{prefix}-boot.img').write_bytes(image)
        (root / f'{prefix}-build.json').write_text(json.dumps(
            {'board': target, 'ota_release': version,
             'sources': dev_release_sources(sources) if dev_release else sources}))
        for fid, manifest in (features or {'tts': feature_manifest('tts', FEATURE_FILES)}).items():
            (root / f'{prefix}-{fid}.manifest.json').write_text(json.dumps(manifest))
    return root


def run(base, head, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cti.main([str(base), str(head), *args])
    return code, out.getvalue(), err.getvalue()


class ScopeTests(unittest.TestCase):
    KNOWN = {'radar_puffin', 'biscuit', 'lidar'}

    def test_targets_line(self):
        self.assertEqual(cti.parse_scope('Summary\n\nTargets: lidar\n', self.KNOWN), {'lidar'})
        self.assertEqual(cti.parse_scope('targets: `lidar, biscuit`', self.KNOWN), {'lidar', 'biscuit'})
        self.assertEqual(cti.parse_scope('Targets: all', self.KNOWN), self.KNOWN)
        self.assertEqual(cti.parse_scope('Targets: none', self.KNOWN), set())
        self.assertIsNone(cti.parse_scope('Release impact: none', self.KNOWN))

    def test_unknown_and_repeated_targets_are_errors(self):
        with self.assertRaisesRegex(cti.InputError, 'unknown targets'):
            cti.parse_scope('Targets: radar', self.KNOWN)
        with self.assertRaisesRegex(cti.InputError, 'more than one'):
            cti.parse_scope('Targets: lidar\nTargets: biscuit', self.KNOWN)

    def test_repository_registry_names_the_known_targets(self):
        self.assertLessEqual({'radar_puffin', 'biscuit'}, cti.known_targets())


class KernelNormalisationTests(unittest.TestCase):
    def test_build_timestamp_build_id_and_builtin_initramfs_mtime_are_metadata(self):
        a, b = zimage(vmlinux(TS_A)), zimage(vmlinux(TS_B))
        self.assertNotEqual(a, b)
        equal, labels, _ = cti.compare_zimage(a, b)
        self.assertTrue(equal)
        self.assertEqual(labels, {'kbuild-timestamp'})

    def test_kernel_code_change_is_reported(self):
        equal, _, detail = cti.compare_zimage(zimage(vmlinux(TS_A)), zimage(vmlinux(TS_B, b'kernel cod3')))
        self.assertFalse(equal)
        self.assertIn('decompressed kernel differs at offset 0x', detail)

    def test_decompressor_change_beyond_relocation_is_reported(self):
        a = zimage(vmlinux(TS_A))
        b = bytearray(zimage(vmlinux(TS_B)))
        struct.pack_into('<I', b, 0x50, 0xE3A00001)  # a changed instruction in the stub
        equal, _, detail = cti.compare_zimage(a, bytes(b))
        self.assertFalse(equal)
        self.assertIn('decompressor', detail)

    def test_known_slots_are_the_only_moved_words(self):
        """The slots a 6.18 arm32 rebuild moved (LC0, LC1, .table, GOT refs, header)."""
        a, b = zimage(vmlinux(TS_A), level=9), zimage(vmlinux(TS_A), level=1)
        self.assertNotEqual(len(a), len(b))
        pa, pb = cti.gzip_stream(a), cti.gzip_stream(b)
        la, lb = cti.zimage_layout(a, pa), cti.zimage_layout(b, pb)
        moved = {o: cti.stub_slot(o, a, b, la, lb) for o in range(0, pa[0] - 3, 4)
                 if cti.word(a, o) != cti.word(b, o)}
        self.assertEqual(moved, {0x2c: '_magic_end', 0x280: 'GOT reference',
                                 0x2a0: 'LC0', 0x2a4: 'LC0', 0x2a8: 'LC0', 0x2ac: 'LC0',
                                 0x2b0: 'LC1 stack', 0x2b4: 'LC1 edata', 0x2b8: 'headroom',
                                 0x2bc: 'inflated size', 0x308: 'table piggy size'})
        self.assertTrue(cti.compare_zimage(a, b)[0])

    def test_compressed_size_change_moves_only_the_address_slots(self):
        a, b = zimage(vmlinux(TS_A), level=9), zimage(vmlinux(TS_B), level=1)
        equal, labels, detail = cti.compare_zimage(a, b)
        self.assertTrue(equal, detail)
        self.assertEqual(labels, {'kbuild-timestamp'})

    def test_address_word_outside_the_known_slots_is_reported(self):
        # Moves by exactly the size change, but sits in stub code, not a slot.
        a = zimage(vmlinux(TS_A), level=9, stray_address_at=0x84)
        b = zimage(vmlinux(TS_A), level=1, stray_address_at=0x84)
        equal, _, detail = cti.compare_zimage(a, b)
        self.assertFalse(equal)
        self.assertIn('decompressor differs at 0x84', detail)

    def test_slot_moved_by_the_wrong_amount_is_reported(self):
        a = zimage(vmlinux(TS_A), level=9)
        b = zimage(vmlinux(TS_A), level=1)
        for offset in (0x280, 0x2a8, 0x2bc, 0x308):
            tampered = bytearray(b)
            struct.pack_into('<I', tampered, offset, cti.word(b, offset) + 8)
            equal, _, detail = cti.compare_zimage(a, bytes(tampered))
            self.assertFalse(equal, hex(offset))
            self.assertIn(f'0x{offset:x}', detail)
        # A literal no add rX, pc, rX uses is not a GOT reference.
        a_bare, b_bare = bytearray(a), bytearray(b)
        struct.pack_into('<I', a_bare, 0x208, 0xE1A00000)
        struct.pack_into('<I', b_bare, 0x208, 0xE1A00000)
        self.assertFalse(cti.compare_zimage(bytes(a_bare), bytes(b_bare))[0])

    def test_got_entry_moved_by_the_wrong_amount_is_reported(self):
        a = zimage(vmlinux(TS_A), level=9)
        b = bytearray(zimage(vmlinux(TS_A), level=1))
        got_start = cti.word(b, 0x2a8)
        struct.pack_into('<I', b, got_start + 8, cti.word(b, got_start + 8) + 4)
        equal, _, detail = cti.compare_zimage(a, bytes(b))
        self.assertFalse(equal)
        self.assertIn('GOT', detail)

    def test_version_mask_matches_whole_versions_only(self):
        meta = cti.Metadata()
        meta.add('version', '0.15.1')
        masked, used = cti.mask(b'LibreEcho OS 0.15.1\x000.15.10\x00v0.15.1-rc', meta)
        self.assertEqual(masked, b'LibreEcho OS <meta:version>\x000.15.10\x00v0.15.1-rc')
        self.assertEqual(used, {'version'})


class CompareBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def pair(self, base, head, **head_kwargs):
        return (write_flat(self.root / 'base', base),
                write_flat(self.root / 'head', head, **head_kwargs))

    def test_identical_builds_pass(self):
        images = {t: boot(rootfs(t)) for t in ('radar_puffin', 'biscuit')}
        code, out, _ = run(*self.pair(images, images))
        self.assertEqual(code, 0, out)
        self.assertIn('radar_puffin (must be identical): identical -> ok', out)
        self.assertIn('RESULT: PASS', out)

    def test_other_target_change_fails_and_names_the_member(self):
        base = {t: boot(rootfs(t)) for t in ('radar_puffin', 'biscuit')}
        head = {'radar_puffin': boot(rootfs('radar_puffin', extra={'usr/local/sbin/lidar-hook': b'x'})),
                'biscuit': boot(rootfs('biscuit', extra={'init': b'#!/bin/sh\nexit 0\n'}))}
        code, out, _ = run(*self.pair(base, head), '--allow', 'biscuit')
        self.assertEqual(code, 1, out)
        self.assertIn('DIFFERS  initramfs:usr/local/sbin/lidar-hook: added', out)
        self.assertIn('biscuit (may change): differs -> allowed', out)
        self.assertIn('RESULT: FAIL: product isolation broken for radar_puffin', out)

    def test_metadata_only_change_passes_when_every_value_is_declared(self):
        base = {'radar_puffin': boot(rootfs('radar_puffin'), zimage(vmlinux(TS_A)))}
        head = {'radar_puffin': boot(rootfs('radar_puffin', ui=UI_B, digest=DIGEST_B),
                                     zimage(vmlinux(TS_B)))}
        sources = {'product': '9' * 40, 'platform': '2' * 40, 'linux': '8' * 40, 'ui': UI_B}
        dirs = self.pair(base, head, sources=sources)
        code, out, _ = run(*dirs, '--base-meta', f'ui-source-digest={DIGEST_A}',
                           '--head-meta', f'ui-source-digest={DIGEST_B}')
        self.assertEqual(code, 0, out)
        self.assertIn('radar_puffin (must be identical): metadata -> ok', out)
        self.assertIn('kernel:zImage: equal after masking the kernel build timestamp', out)
        self.assertIn('libreecho-web: equal after masking metadata '
                      '[elf-build-id, ui, ui-source-digest]', out)
        self.assertIn('ui-manifest.txt: equal after masking UI source ids', out)
        # The UI source digest is not recorded in the build: undeclared, it is a difference.
        code, out, _ = run(*dirs)
        self.assertEqual(code, 1, out)
        self.assertIn('DIFFERS  initramfs:usr/local/sbin/libreecho-web: content differs', out)

    def test_dev_release_nested_sources(self):
        """prepare-dev-release.py records {name: {repository, commit}}."""
        base = {'radar_puffin': boot(rootfs('radar_puffin'))}
        head = {'radar_puffin': boot(rootfs('radar_puffin', ui=UI_B, digest=DIGEST_B))}
        sources = {'product': '9' * 40, 'platform': '2' * 40, 'linux': '3' * 40, 'ui': UI_B}
        base_dir = write_flat(self.root / 'base', base, dev_release=True)
        head_dir = write_flat(self.root / 'head', head, sources=sources, dev_release=True)
        meta = cti.build_json_metadata(next(head_dir.glob('*-build.json')))
        self.assertEqual(meta.values['ui'], {UI_B})
        self.assertEqual(meta.values['product'], {'9' * 40})
        code, out, err = run(base_dir, head_dir, '--base-meta', f'ui-source-digest={DIGEST_A}',
                             '--head-meta', f'ui-source-digest={DIGEST_B}')
        self.assertEqual(code, 0, out + err)
        self.assertIn('libreecho-web: equal after masking metadata '
                      '[elf-build-id, ui, ui-source-digest]', out)

    def test_cli_metadata_labels_are_an_allowlist(self):
        images = {'biscuit': boot(rootfs('biscuit'))}
        dirs = self.pair(images, images)
        for pair in ('anything=' + 'a' * 40, 'build-head=' + 'a' * 40, 'ui=' + 'a' * 12,
                     'ui-source-digest=' + 'a' * 40, 'version=0.15', 'ui'):
            code, _, err = run(*dirs, '--head-meta', pair)
            self.assertEqual(code, 2, pair)
            self.assertIn('ERROR: metadata', err)
        code, out, _ = run(*dirs, '--head-meta', 'ui=' + 'a' * 40, '--base-meta', 'version=0.15.0')
        self.assertEqual(code, 0, out)

    def test_version_bump_is_metadata(self):
        base = {'biscuit': boot(rootfs('biscuit', version='0.15.0'))}
        head = {'biscuit': boot(rootfs('biscuit', version='0.15.1'))}
        code, out, _ = run(*self.pair(base, head, version='0.15.1'))
        self.assertEqual(code, 0, out)
        self.assertIn('[version]', out)

    def test_dtb_change_is_reported(self):
        base = {'radar_puffin': boot(rootfs('radar_puffin'))}
        head = {'radar_puffin': boot(rootfs('radar_puffin'), dtb_blob=dtb(b'radar-lidar-node'))}
        code, out, _ = run(*self.pair(base, head), '--allow', 'biscuit')
        self.assertEqual(code, 1, out)
        self.assertIn('DIFFERS  kernel:dtb: differs at offset 0x', out)

    def test_feature_file_and_container_changes_are_reported(self):
        base = {'radar_puffin': boot(rootfs('radar_puffin'))}
        changed = dict(FEATURE_FILES, **{'usr/local/share/libreecho/model.onnx':
                                         {'mode': '0644', 'sha256': '3' * 64, 'size': 5}})
        repacked = feature_manifest('tts', FEATURE_FILES)
        repacked['payload']['sha256'] = '4' * 64
        write_flat(self.root / 'base', base)
        write_flat(self.root / 'head', base, features={
            'tts': feature_manifest('tts', changed), 'stt': repacked})
        code, out, _ = run(self.root / 'base', self.root / 'head')
        self.assertEqual(code, 1, out)
        self.assertIn('feature:tts/usr/local/share/libreecho/model.onnx: added', out)
        self.assertIn('feature:stt: added', out)
        write_flat(self.root / 'head2', base, features={'tts': repacked})
        code, out, _ = run(self.root / 'base', self.root / 'head2')
        self.assertEqual(code, 1, out)
        self.assertIn('squashfs container differs although every file is identical', out)

    def test_payload_must_match_its_manifest(self):
        base = write_flat(self.root / 'base', {'biscuit': boot(rootfs('biscuit'))})
        prefix = next(base.glob('*-boot.img')).name[:-len('-boot.img')]
        (base / f'{prefix}-tts.squashfs').write_bytes(b'not the payload')
        code, _, err = run(base, base)
        self.assertEqual(code, 2)
        self.assertIn('does not match its manifest digest', err)

    def test_new_target_must_be_declared(self):
        base = {'radar_puffin': boot(rootfs('radar_puffin'))}
        head = dict(base, lidar=boot(rootfs('lidar')))
        dirs = self.pair(base, head)
        body = self.root / 'body.md'
        body.write_text('Adds the lidar target.\n\nTargets: lidar\nRelease impact: minor\n')
        code, out, _ = run(*dirs, '--pr-body', str(body))
        self.assertEqual(code, 0, out)
        self.assertIn('lidar (may change): added -> allowed', out)
        body.write_text('No scope line.\n')
        code, out, _ = run(*dirs, '--pr-body', str(body))
        self.assertEqual(code, 1, out)
        self.assertIn('no Targets: line in the PR body', out)

    def test_run_directory_layout_and_json_report(self):
        for side, ui, ts in (('base', UI_A, TS_A), ('head', UI_B, TS_B)):
            for target in ('radar_puffin', 'biscuit'):
                run_dir = self.root / side / 'runs' / f'20261130T000000Z-{target}'
                (run_dir / 'features').mkdir(parents=True)
                digest = DIGEST_A if side == 'base' else DIGEST_B
                (run_dir / 'boot.img').write_bytes(
                    boot(rootfs(target, ui=ui, digest=digest), zimage(vmlinux(ts))))
                (run_dir / 'features' / 'tts.manifest.json').write_text(
                    json.dumps(feature_manifest('tts', FEATURE_FILES)))
                (run_dir / 'release-source-commits.txt').write_text(
                    f'product={"1" * 40}\nplatform={"2" * 40}\nlinux={"3" * 40}\nui={ui}\n'
                    f'ui_source_digest={digest}\n')
        report = self.root / 'result.json'
        code, out, _ = run(self.root / 'base', self.root / 'head', '--json', str(report))
        self.assertEqual(code, 0, out)
        data = json.loads(report.read_text())
        self.assertEqual(data['violations'], [])
        self.assertEqual(data['targets']['biscuit']['status'], 'metadata')

    def test_two_images_for_one_target_are_rejected(self):
        image = boot(rootfs('biscuit'))
        base = write_flat(self.root / 'base', {'biscuit': image})
        (base / 'libreecho-biscuit-v0.15.0-boot.img').write_bytes(image)
        code, _, err = run(base, base)
        self.assertEqual(code, 2)
        self.assertIn('two boot images for target biscuit', err)


if __name__ == '__main__':
    unittest.main()
