"""Host-only build-family registry tests; no devices, network, or release state."""
from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / 'build/ci'
sys.path.insert(0, str(CI))
import target_registry as fam  # noqa: E402
reg = fam

EXPECTED = {
    'mt8163-arm32': {'soc': 'mt8163', 'kernel_arch': 'arm', 'userspace_arch': 'arm32',
                     'targets': ['radar_puffin', 'biscuit'], 'enabled': True},
    'mt8167-arm64': {'soc': 'mt8167', 'kernel_arch': 'arm64', 'userspace_arch': 'arm32',
                     'targets': ['lidar'], 'enabled': True},
}


def raw_descriptors():
    return {t: json.loads((ROOT / 'release/targets' / (t + '.json')).read_text()) for t in reg.KNOWN_TARGETS}


class BuildFamilyRegistryTests(unittest.TestCase):
    def test_registry_lists_expected_families(self):
        self.assertEqual(fam.load_families(), EXPECTED)

    def test_descriptors_carry_no_family_field(self):
        # Membership lives only in the registry: descriptor digests, which the
        # image records, stay unchanged when families change.
        schema = json.loads((ROOT / 'release/target.schema.json').read_text())
        self.assertNotIn('build_family', schema['properties'])
        for target, descriptor in raw_descriptors().items():
            self.assertNotIn('build_family', descriptor, target)

    def test_every_target_resolves_to_one_family(self):
        for target, family in (('radar_puffin', 'mt8163-arm32'), ('biscuit', 'mt8163-arm32'),
                               ('lidar', 'mt8167-arm64')):
            self.assertEqual(fam.family_of(target), family)
        self.assertEqual(fam.targets_of('mt8163-arm32'), ['radar_puffin', 'biscuit'])
        self.assertEqual(fam.targets_of('mt8167-arm64'), ['lidar'])
        self.assertEqual(fam.families_for('biscuit,radar_puffin'), {'mt8163-arm32': ['biscuit', 'radar_puffin']})
        with self.assertRaises(ValueError): fam.targets_of('mt9999-arm64')

    def test_target_moved_to_wrong_family_refused(self):
        families = copy.deepcopy(EXPECTED)
        families['mt8163-arm32']['targets'] = ['biscuit']
        families['mt8167-arm64']['targets'] = ['radar_puffin']
        with self.assertRaises(ValueError):
            fam.check_families(families, raw_descriptors())

    def test_family_soc_or_arch_must_match_descriptor(self):
        families = copy.deepcopy(EXPECTED)
        families['mt8163-arm32']['soc'] = 'mt8167'
        with self.assertRaises(ValueError):
            fam.check_families(families, raw_descriptors())
        families = copy.deepcopy(EXPECTED)
        families['mt8163-arm32']['kernel_arch'] = 'arm64'
        with self.assertRaises(ValueError):
            fam.check_families(families, raw_descriptors())

    def test_family_not_listing_target_refused(self):
        families = copy.deepcopy(EXPECTED)
        families['mt8163-arm32']['targets'] = ['radar_puffin']
        with self.assertRaises(ValueError):
            fam.check_families(families, raw_descriptors())

    def test_target_in_two_families_refused(self):
        families = copy.deepcopy(EXPECTED)
        families['mt8167-arm64']['targets'] = ['biscuit']
        with self.assertRaisesRegex(ValueError, 'two build families'):
            fam.check_families(families, raw_descriptors())

    def test_target_in_no_family_refused(self):
        families = copy.deepcopy(EXPECTED)
        families['mt8163-arm32']['targets'] = ['radar_puffin']
        with self.assertRaisesRegex(ValueError, 'no build family'):
            fam.check_families(families, raw_descriptors())

    def test_unknown_target_in_family_refused(self):
        families = copy.deepcopy(EXPECTED)
        families['mt8167-arm64']['targets'] = ['sonar']
        with self.assertRaisesRegex(ValueError, 'unknown target'):
            fam.check_families(families, raw_descriptors())

    def test_malformed_registry_file_refused(self):
        good = json.loads((ROOT / 'release/build-families.json').read_text())
        mutations = [
            lambda d: d.update(extra=1),
            lambda d: d['families']['mt8163-arm32'].update(extra=1),
            lambda d: d['families']['mt8163-arm32'].update(enabled='yes'),
            lambda d: d['families']['mt8163-arm32'].update(targets=['radar_puffin', 'radar_puffin']),
            lambda d: d['families'].update({'Bad_ID': d['families']['mt8163-arm32']}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'build-families.json'
            for mutate in mutations:
                changed = copy.deepcopy(good)
                mutate(changed)
                path.write_text(json.dumps(changed))
                with self.subTest(mutation=mutate), mock.patch.object(fam, 'FAMILIES_PATH', path):
                    with self.assertRaises(ValueError):
                        fam.load_families()

    def test_families_cli_output(self):
        script = CI / 'validate-targets.py'
        result = subprocess.run([sys.executable, str(script), '--families', '--targets', 'radar_puffin,biscuit'],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'families': {'mt8163-arm32': ['radar_puffin', 'biscuit']}})
        result = subprocess.run([sys.executable, str(script), '--families', '--targets', 'lidar'],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'families': {'mt8167-arm64': ['lidar']}})


if __name__ == '__main__':
    unittest.main()
