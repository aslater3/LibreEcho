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


def zimage(kernel=None):
    """ARM zImage shape: decompressor, gzip piggy, address table after it."""
    kernel = kernel if kernel is not None else vmlinux()
    prefix = bytearray(0x80)
    struct.pack_into('<I', prefix, 0x24, cti.ZIMAGE_MAGIC)
    piggy = gzip.compress(kernel, 9, mtime=0)
    piggy_end = len(prefix) + len(piggy)
    struct.pack_into('<I', prefix, 0x40, 0x4e0000 + piggy_end)  # e.g. input_data_end
    body = bytes(prefix) + piggy
    body += bytes(-len(body) % 4)
    table = struct.pack('<4I', 0x4e0000 + piggy_end + 0x10, 0x65d9, 0x4e0000 + piggy_end + 0x20, 0)
    image = bytearray(body + table)
    struct.pack_into('<II', image, 0x28, 0, len(image))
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


def write_flat(root, targets, sources=None, version='0.15.0', features=None):
    """Flat release asset set; targets: {target: boot image bytes}."""
    root.mkdir(parents=True, exist_ok=True)
    for target, image in targets.items():
        prefix = f'libreecho-{SLUGS[target]}-build-1234567-{"0" * 16}-{"1" * 16}'
        (root / f'{prefix}-boot.img').write_bytes(image)
        (root / f'{prefix}-build.json').write_text(json.dumps(
            {'board': target, 'ota_release': version,
             'sources': sources or {'product': '1' * 40, 'platform': '2' * 40,
                                    'linux': '3' * 40, 'ui': UI_A}}))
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
