"""Phase 1 of the product-neutral release tag rename (PR #424 section 9).

Every consumer accepts both the legacy radar-puffin-* tags and the new
libreecho-* tags. Old tags keep their results, garbage is rejected, and an old
tag and its neutral equivalent name the same assets. Publishing is unchanged.
"""
import importlib.util
import re
import subprocess
import unittest
from pathlib import Path

from build.ci import target_registry as registry
from build.ci.publish_dev_pointer import TAG as POINTER_TAG
from build.ci.release_route import route

ROOT = Path(__file__).resolve().parents[2]
INSTALLER = ROOT / 'tools' / 'libreecho-install.py'
RUN_ONE_SHOT = ROOT / 'tools' / 'run-one-shot.sh'
FETCH = ROOT / 'build' / 'ci' / 'fetch-ota-base.py'

HEX = 'a' * 7
BUILD_ID = 'build-' + HEX + '-' + 'b' * 16 + '-' + 'c' * 16
NIGHTLY_ID = 'nightly-' + HEX + '-' + 'b' * 16 + '-' + 'c' * 16
PAIRS = [
    ('radar-puffin-v0.15.0', 'libreecho-v0.15.0'),
    ('radar-puffin-' + BUILD_ID, 'libreecho-' + BUILD_ID),
    ('radar-puffin-' + NIGHTLY_ID, 'libreecho-' + NIGHTLY_ID),
]
GARBAGE = [
    '', 'libreecho-', 'libreecho-v0.15', 'libreecho-v0.15.0-rc1', 'libreecho-v0.15.0/../x',
    'LibreEcho-v0.15.0', 'libreecho-libreecho-v0.15.0', 'libreecho-build-', 'libreecho-build-zz',
    'radar-puffin-',
    'biscuit-v0.15.0', 'biscuit-build-' + HEX + '-' + 'b' * 16 + '-' + 'c' * 16, 'latest',
    'news-feed', 'libreecho-v0.15.0\n', ' libreecho-v0.15.0',
]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TargetRegistryTests(unittest.TestCase):
    def test_old_tags_keep_the_historical_asset_prefix(self):
        for old, _ in PAIRS:
            self.assertEqual(registry.asset_prefix(old), 'libreecho-' + old)
            self.assertEqual(registry.asset_prefix(old, 'biscuit'),
                             'libreecho-biscuit-' + old.removeprefix('radar-puffin-'))

    def test_old_and_neutral_tags_name_the_same_assets(self):
        for old, neutral in PAIRS:
            for target in ('radar_puffin', 'biscuit'):
                with self.subTest(tag=neutral, target=target):
                    self.assertEqual(registry.asset_prefix(neutral, target),
                                     registry.asset_prefix(old, target))
        self.assertEqual(registry.asset_prefix('libreecho-v0.15.0'), 'libreecho-radar-puffin-v0.15.0')
        self.assertNotIn('libreecho-libreecho', registry.asset_prefix('libreecho-v0.15.0'))

    def test_garbage_is_rejected(self):
        for tag in GARBAGE:
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                registry.asset_prefix(tag)


class InstallerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.installer = _load('installer_under_test', INSTALLER)

    def test_both_schemes_match_the_release_pattern(self):
        for old, neutral in PAIRS:
            self.assertIsNotNone(self.installer.RELEASE.fullmatch(old), old)
            self.assertIsNotNone(self.installer.RELEASE.fullmatch(neutral), neutral)

    def test_old_tags_keep_the_historical_asset_prefix(self):
        for old, _ in PAIRS:
            self.assertEqual(self.installer.target_asset_prefix(old), 'libreecho-' + old)

    def test_old_and_neutral_tags_name_the_same_assets(self):
        for old, neutral in PAIRS:
            with self.subTest(tag=neutral):
                self.assertEqual(self.installer.target_asset_prefix(neutral),
                                 self.installer.target_asset_prefix(old))

    def test_garbage_is_rejected(self):
        for tag in GARBAGE:
            with self.subTest(tag=tag):
                self.assertIsNone(self.installer.RELEASE.fullmatch(tag))
                with self.assertRaises(self.installer.InstallerError):
                    self.installer.target_asset_prefix(tag)


class FetchBaselineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fetch = _load('fetch_base_under_test', FETCH)

    def test_stable_and_dev_tags_accept_both_schemes(self):
        for old, neutral in PAIRS:
            for tag in (old, neutral):
                with self.subTest(tag=tag):
                    if 'v0' in tag:
                        self.assertTrue(self.fetch.STABLE_TAG.fullmatch(tag))
                    else:
                        self.assertTrue(self.fetch.DEV_TAG.fullmatch(tag))
        self.assertEqual(self.fetch.version('libreecho-v0.15.0'), (0, 15, 0))
        self.assertEqual(self.fetch.version('radar-puffin-v0.15.0'), (0, 15, 0))

    def test_garbage_is_rejected(self):
        for tag in GARBAGE:
            with self.subTest(tag=tag):
                self.assertIsNone(self.fetch.STABLE_TAG.fullmatch(tag))
                self.assertIsNone(self.fetch.DEV_TAG.fullmatch(tag))


class ReleaseTagParsersTests(unittest.TestCase):
    def test_dev_pointer_accepts_both_schemes(self):
        for _, neutral in PAIRS[1:]:
            self.assertTrue(POINTER_TAG.fullmatch(neutral))
        self.assertIsNone(POINTER_TAG.fullmatch('libreecho-v0.15.0'))

    def test_release_route_accepts_both_stable_tags_for_the_same_version(self):
        request = dict(schema='libreecho-release-request-v1', channel='stable', purpose='prd',
                       publish=True, version='0.15.0', release_tag='', release_notes='notes', ssh_enabled=True)
        for tag in ('radar-puffin-v0.15.0', 'libreecho-v0.15.0'):
            with self.subTest(tag=tag):
                request['release_tag'] = tag
                self.assertEqual(route(request, 'release/0.15.0', 'workflow_dispatch'), 'stable')
        for tag in ('libreecho-v0.16.0', 'libreecho-build-' + HEX + '-' + 'b' * 16 + '-' + 'c' * 16):
            with self.subTest(tag=tag):
                request['release_tag'] = tag
                with self.assertRaises(ValueError):
                    route(request, 'release/0.15.0', 'workflow_dispatch')


class RunOneShotTests(unittest.TestCase):
    """Exercise the release_suffix() helper extracted from run-one-shot.sh."""

    @classmethod
    def setUpClass(cls):
        text = RUN_ONE_SHOT.read_text(encoding='utf-8')
        match = re.search(r'^release_suffix\(\) \{\n.*?^\}\n', text, re.M | re.S)
        assert match, 'release_suffix helper missing'
        cls.helper = match.group(0)

    def run_suffix(self, tag):
        script = self.helper + 'release_suffix "$1"\n'
        return subprocess.run(['bash', '-c', script, 'bash', tag], capture_output=True, text=True, timeout=30)

    def test_old_and_neutral_tags_give_the_same_suffix(self):
        for old, neutral in PAIRS:
            with self.subTest(tag=neutral):
                old_result = self.run_suffix(old)
                new_result = self.run_suffix(neutral)
                self.assertEqual(old_result.returncode, 0)
                self.assertEqual(new_result.stdout, old_result.stdout)
                self.assertEqual(new_result.stdout.strip(), old.removeprefix('radar-puffin-'))

    def test_garbage_is_rejected(self):
        for tag in GARBAGE:
            with self.subTest(tag=tag):
                self.assertNotEqual(self.run_suffix(tag).returncode, 0)


if __name__ == '__main__':
    unittest.main()
