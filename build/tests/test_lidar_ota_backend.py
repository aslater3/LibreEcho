"""Product OTA surfaces with synthetic signed bytes, never a published build."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

CI = Path(__file__).resolve().parents[1] / 'ci'
sys.path.insert(0, str(CI))
from collect_release_artifacts import collect
from combined_publisher import checksum_members, validate_combined_publisher
from target_registry import KNOWN_TARGETS, asset_prefix, descriptor_sha256, load_target
from release_completeness import check_assets
from mirror_handoff import handoff
from ota_v2_product import ContractError, digest, validate_control_tar
from build.ci.publish_dev_pointer import pointer_bytes
from build.tests.target_release_fixture import add_target_contract
from build.tests.test_prepare_dev_release import fixture


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, CI / filename)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


class LidarBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def prepared(self, target='lidar'):
        run, _ = fixture(self.root / target, real_squashfs=True)
        artifact = run.parent
        plan = add_target_contract(run, target=target)
        anchor_env = patch.dict(os.environ, {'LIBREECHO_OTA_EXPECTED_PUBLIC_KEY_SHA256': digest(run / 'ota-public-key.hex')[0]})
        anchor_env.start()
        self.addCleanup(anchor_env.stop)
        (run / 'verify.log').write_text(load_target(target)['platform'].get(
            'verification_contract', 'arm32_recovery_image_contract=PASS') + ' status=PREPARED_NOT_FLASHED\n')
        out = self.root / (target + '-release')
        result = subprocess.run([sys.executable, str(CI / 'prepare-dev-release.py'),
            '--artifact-root', str(artifact), '--product-commit', '1'*40,
            '--output-dir', str(out)], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return out, plan, run

    def test_real_dev_packaging_signature_checksums_and_discovery_all_boards(self):
        for target in KNOWN_TARGETS:
            with self.subTest(target=target):
                out, plan, run = self.prepared(target)
                tag = plan['release']
                self.assertTrue(tag.startswith('radar-puffin-build-'))
                prefix = asset_prefix(tag, target)
                members = checksum_members(out, out / (prefix + '-SHA256SUMS'))
                self.assertEqual(members, {p.name for p in out.iterdir()} - {prefix + '-SHA256SUMS'})
                check_assets(out, target=target)
                metadata = json.loads((out / (prefix + '-build.json')).read_text())
                self.assertEqual(metadata['board'], target)
                self.assertEqual(metadata['target_descriptor_sha256'], descriptor_sha256(target))
                self.assertEqual(metadata['hardware_accepted'], target != 'lidar')
                with tarfile.open(out / (prefix + '-initial-install.tar')) as tar:
                    install = json.load(tar.extractfile('manifest.json'))
                    self.assertEqual(install['board'], target)
                    self.assertEqual(install['soc'], load_target(target)['soc'])
                release = dict(tag_name=tag, draft=False, prerelease=True, assets=[
                    dict(name=p.name, size=p.stat().st_size, digest='sha256:' + digest(p)[0]) for p in out.iterdir()])
                self.assertEqual(pointer_bytes(out, tag, release, target),
                                 (tag + '\n' + digest(out / (prefix + '.ota.tar'))[0] + '\n').encode())
                mirror = handoff(out, tag)
                self.assertEqual(mirror['targets'][0]['board'], target)
                self.assertEqual(mirror['targets'][0]['discovery']['tag'], load_target(target)['release_slug'] + '-dev-channel')
                self.assertEqual({a['name'] for a in mirror['assets']}, {p.name for p in out.iterdir()})
                # A valid release for one board is not authority for another.
                with self.assertRaises((ValueError, FileNotFoundError)):
                    pointer_bytes(out, tag, release, next(t for t in KNOWN_TARGETS if t != target))
                with self.assertRaises(ContractError):
                    validate_control_tar(out / (prefix + '.ota.tar'), run / 'ota-public-key.hex', 'v3', '0.14.0', expected_target=next(t for t in KNOWN_TARGETS if t != target))
                payload = next(out.glob('*.payload.squashfs'))
                payload.write_bytes(b'corrupted fixture payload')
                with self.assertRaises((ContractError, ValueError)):
                    handoff(out, tag)

    def family(self, name, targets, requested):
        directory = self.root / name
        directory.mkdir()
        for target in targets:
            run = directory / target
            run.mkdir()
            (run / 'CURRENT.candidate').write_text('board=' + target + '\n')
        request = dict(schema='libreecho-release-request-v1', purpose='dev', publish=True,
                       channel='dev', targets=targets, requested_targets=requested)
        (directory / 'release-request.json').write_text(json.dumps(request))
        return directory

    def test_family_collection_lidar_only_and_combined_preserves_candidate_paths(self):
        name = 'libreecho-0.15.0-1234567'
        requested = list(KNOWN_TARGETS)
        self.family(name, requested[:2], requested)
        self.family(name + '-mt8167-arm64', ['lidar'], requested)
        result = collect(self.root, name)
        self.assertEqual(result['targets'], requested)
        self.assertEqual(len(list(self.root.rglob('release-request.json'))), 1)
        self.assertEqual(len(list(self.root.rglob('CURRENT.candidate'))), 3)

    def test_real_cross_family_dev_preparation_uses_one_shared_tag(self):
        name = 'libreecho-0.15.0-1111111'
        downloads = self.root / 'downloads'
        for family_targets, suffix in [(list(KNOWN_TARGETS[:2]), ''), (['lidar'], '-mt8167-arm64')]:
            directory = downloads / (name + suffix)
            for target in family_targets:
                run, _ = fixture(directory / target, real_squashfs=True)
                plan = add_target_contract(run, target=target)
                for filename in ['zImage', 'System.map', 'kernel.config', 'libreecho-radar-puffin.dtb']:
                    (run / filename).write_bytes(('synthetic kernel input: ' + filename).encode())
                (run / 'verify.log').write_text(load_target(target)['platform'].get(
                    'verification_contract', 'arm32_recovery_image_contract=PASS') + ' status=PREPARED_NOT_FLASHED\n')
                anchor = digest(run / 'ota-public-key.hex')[0]
            (directory / 'release-request.json').write_text(json.dumps(dict(
                schema='libreecho-release-request-v1', purpose='dev', publish=True,
                channel='dev', targets=family_targets, requested_targets=list(KNOWN_TARGETS))))
        collect(downloads, name)
        out = self.root / 'combined'
        result = subprocess.run([sys.executable, str(CI / 'prepare-dev-release.py'),
            '--artifact-root', str(downloads), '--product-commit', '1'*40,
            '--output-dir', str(out)], env={**os.environ, 'LIBREECHO_OTA_EXPECTED_PUBLIC_KEY_SHA256': anchor},
            capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        tag = plan['release']
        index = json.loads((out / ('libreecho-' + tag + '-targets.json')).read_text())
        self.assertEqual({r['board'] for r in index['targets']}, set(KNOWN_TARGETS))
        with patch.dict(os.environ, {'LIBREECHO_OTA_EXPECTED_PUBLIC_KEY_SHA256': anchor}):
            for target in KNOWN_TARGETS:
                check_assets(out, target=target)

    def test_identical_family_builders_deduplicated_but_conflicts_refused(self):
        name = 'libreecho-0.15.0-1234567'
        targets = ['biscuit', 'lidar']
        directories = [self.family(name, ['biscuit'], targets),
                       self.family(name + '-mt8167-arm64', ['lidar'], targets)]
        for directory in directories:
            builder = directory / 'twrp-builder/build_install_bundle.py'
            builder.parent.mkdir()
            builder.write_text('same pinned builder\n')
        other = directories[1] / 'twrp-builder/build_install_bundle.py'
        other.write_text('different builder\n')
        with self.assertRaisesRegex(ValueError, 'builders disagree'):
            collect(self.root, name)
        self.assertEqual(len(list(self.root.rglob('release-request.json'))), 2)
        other.write_text('same pinned builder\n')
        collect(self.root, name)
        self.assertEqual(len(list(self.root.rglob('twrp-builder/build_install_bundle.py'))), 1)

    def test_stable_lidar_preparation_after_acceptance_and_alias_discovery(self):
        artifact_name = 'libreecho-0.14.0-1111111'
        downloads = self.root / 'downloads'
        run, _ = fixture(downloads / (artifact_name + '-mt8167-arm64'), real_squashfs=True)
        tag = 'radar-puffin-v0.14.0'
        add_target_contract(run, channel='stable', tag=tag, target='lidar')
        (run / 'verify.log').write_text(load_target('lidar')['platform']['verification_contract'] + '\n')
        product = self.root / 'product'
        (product / 'tools').mkdir(parents=True)
        (product / 'release').mkdir()
        for name in ['libreecho-install.py', 'run-one-shot.sh']:
            shutil.copyfile(CI.parents[1] / 'tools' / name, product / 'tools' / name)
        notes = 'release/notes.md'
        (product / notes).write_text('# Synthetic release fixture\n')
        (run / 'release-request.json').write_text(json.dumps(dict(
            schema='libreecho-release-request-v1', channel='stable', version='0.14.0',
            release_tag=tag, release_notes=notes, ssh_enabled='0', targets=['lidar'], requested_targets=['lidar'])))
        collect(downloads, artifact_name)
        out = self.root / 'stable-assets'
        argv = ['prepare', '--artifact-root', str(downloads), '--product-root', str(product),
            '--product-commit', '1'*40, '--release-version', '0.14.0',
            '--release-notes', notes, '--output-dir', str(out)]
        prepare = module('lidar_stable_prepare', 'prepare-stable-release.py')
        with patch('sys.argv', argv):
            with self.assertRaisesRegex(SystemExit, 'hardware-accepted'):
                prepare.main()
        # Simulate the future reviewed descriptor decision in-memory only;
        # the real repository remains unaccepted and publication stays blocked.
        anchor = digest(run / 'ota-public-key.hex')[0]
        with patch.dict(os.environ, {'LIBREECHO_OTA_EXPECTED_PUBLIC_KEY_SHA256': anchor}), \
             patch('sys.argv', argv), patch.object(prepare, 'hardware_accepted', return_value=True):
            self.assertEqual(prepare.main(), 0)
            from ota_v2_product import validate_stable_publisher
            validate_stable_publisher(out, tag, anchor, target='lidar')
            mirror = handoff(out, tag)
        prefix = asset_prefix(tag, 'lidar')
        self.assertEqual((out / 'libreecho-lidar-stable.ota.tar').read_bytes(), (out / (prefix + '.ota.tar')).read_bytes())
        self.assertEqual(mirror['targets'][0]['discovery'],
                         dict(path='latest/download', asset='libreecho-lidar-stable.ota.tar'))
        self.assertFalse(load_target('lidar')['hardware_accepted'])

    def test_lidar_only_family_collection(self):
        name = 'libreecho-0.15.0-1234567'
        self.family(name + '-mt8167-arm64', ['lidar'], ['lidar'])
        self.assertEqual(collect(self.root, name)['targets'], ['lidar'])
        self.assertTrue((self.root / (name + '-mt8167-arm64') / 'lidar/release-request.json').is_file())

    def test_collection_rejects_missing_family_and_request_disagreement_before_mutation(self):
        name = 'libreecho-0.15.0-1234567'
        first = self.family(name, ['radar_puffin'], ['radar_puffin', 'lidar'])
        with self.assertRaisesRegex(ValueError, 'missing requested'):
            collect(self.root, name)
        second = self.family(name + '-mt8167-arm64', ['lidar'], ['radar_puffin', 'lidar'])
        path = second / 'release-request.json'
        request = json.loads(path.read_text())
        request['purpose'] = 'sandbox'
        path.write_text(json.dumps(request))
        with self.assertRaisesRegex(ValueError, 'disagree'):
            collect(self.root, name)
        self.assertTrue((first / 'release-request.json').is_file())
        self.assertTrue(path.is_file())

    def test_combined_publisher_never_requires_or_accepts_lidar_twrp_assets(self):
        # Isolate the combined inventory adapter: the real target validator is
        # covered by signed packaging tests, not replaced with fabricated OTA.
        tag = 'radar-puffin-v0.15.0'
        out = self.root
        targets = ['biscuit', 'lidar']
        index = dict(schema='libreecho-combined-release-v1', release=tag, targets=[
            dict(board=t, prefix=asset_prefix(tag, t), target_descriptor_sha256=descriptor_sha256(t)) for t in targets])
        (out / ('libreecho-' + tag + '-targets.json')).write_text(json.dumps(index))
        for target in targets:
            prefix = asset_prefix(tag, target)
            build = out / (prefix + '-build.json')
            build.write_text(json.dumps(dict(board=target)))
            (out / (prefix + '-SHA256SUMS')).write_text(digest(build)[0] + '  ' + build.name + '\n')
        names = ['libreecho-biscuit-install.zip', 'libreecho-biscuit-bundle.manifest']
        for name in names:
            (out / name).write_text('device=biscuit\ntarget=biscuit\n')
        sums = out / ('libreecho-' + tag + '-biscuit-TWRPINSTALL-SHA256SUMS')
        sums.write_text(''.join(digest(out / n)[0] + '  ' + n + '\n' for n in names))
        calls = []
        validate_combined_publisher(out, tag, lambda *a, **k: calls.append(k['target']), None)
        # Build manifests come from Path.glob; require each target exactly once.
        self.assertCountEqual(calls, targets)
        (out / 'libreecho-lidar-install.zip').write_bytes(b'unexpected recovery')
        with self.assertRaisesRegex(ValueError, 'extra or missing'):
            validate_combined_publisher(out, tag, lambda *a, **k: None, None)

    def test_unaccepted_lidar_cannot_enter_publication_routes(self):
        from release_route import route
        request = dict(schema='libreecho-release-request-v1', purpose='dev', publish=True,
                       channel='dev', targets=['lidar'])
        with self.assertRaisesRegex(ValueError, 'hardware-accepted'):
            route(request, 'release/0.15.0', 'workflow_dispatch')
        request.update(purpose='prd', channel='stable', version='0.15.0',
            release_tag='radar-puffin-v0.15.0', release_notes='notes', ssh_enabled='1')
        with self.assertRaisesRegex(ValueError, 'hardware-accepted'):
            route(request, 'release/0.15.0', 'workflow_dispatch')

    def test_workflow_collects_families_and_exposes_lidar_pointer(self):
        source = (CI.parents[1] / '.github/workflows/publish-release.yml').read_text()
        self.assertIn('options: [radar_puffin, biscuit, lidar]', source)
        self.assertEqual(source.count('merge-multiple: false'), 3)
        self.assertEqual(source.count('python3 build/ci/collect_release_artifacts.py'), 3)
        self.assertIn('ref: ${{ github.event.workflow_run.head_sha }}', source)


if __name__ == '__main__':
    unittest.main()
