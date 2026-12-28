"""Exercise default-branch publisher fragments without GitHub mutations."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
PUBLISH = (ROOT / '.github/workflows/publish-release.yml').read_text()


def steps(job):
    section = PUBLISH.split('  ' + job + ':\n', 1)[1].split('\n  publish-', 1)[0]
    return section.split('\n      - ')[1:]


def script(step):
    return textwrap.dedent(step.split('        run: |\n', 1)[1])


class PublisherActivationTests(unittest.TestCase):
    def run_shell(self, source, root, **env):
        return subprocess.run(['bash', '-euo', 'pipefail', '-c', source], cwd=root,
                              env={**os.environ, **env}, text=True,
                              capture_output=True, timeout=30)

    def test_family_downloads_and_exact_producer_checkouts(self):
        for job, destination in [('route-publication', 'request-artifact'),
                                 ('publish-hosted-dev', 'verified-build'),
                                 ('publish-stable', 'verified-build')]:
            with self.subTest(job=job):
                lane = steps(job)
                checkout = next(s for s in lane if 'uses: actions/checkout@' in s)
                self.assertIn('ref: ${{ github.event.workflow_run.head_sha }}', checkout)
                download = next(s for s in lane if 'uses: actions/download-artifact@' in s)
                self.assertIn('pattern: ${{ steps.artifact.outputs.name }}*', download)
                self.assertIn('merge-multiple: false', download)
                self.assertIn('path: ' + destination, download)
                join = next(s for s in lane if s.startswith('name: Join isolated build families'))
                self.assertLess(lane.index(download), lane.index(join))
                self.assertIn('--root ' + destination, join)
                self.assertIn('--artifact-name "$ARTIFACT_NAME"', join)
                # Both old and new producer checkouts execute the actual shell.
                for helper in (False, True):
                    with self.subTest(helper=helper), tempfile.TemporaryDirectory() as tmp:
                        root = Path(tmp)
                        path = root / 'build/ci/collect_release_artifacts.py'
                        if helper:
                            path.parent.mkdir(parents=True)
                            path.write_text('import pathlib, sys\npathlib.Path("called").write_text(" ".join(sys.argv[1:]))\n')
                        result = self.run_shell(script(join), root, ARTIFACT_NAME='exact-artifact')
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual((root / 'called').exists(), helper)
                        if helper:
                            self.assertEqual((root / 'called').read_text(),
                                             '--root ' + destination + ' --artifact-name exact-artifact')
                            path.write_text('raise SystemExit(17)\n')
                            self.assertEqual(self.run_shell(script(join), root,
                                             ARTIFACT_NAME='exact-artifact').returncode, 17)

    def test_family_aware_artifact_lookup_executes_real_jq_filter(self):
        expected = 'libreecho-0.15.0-1234567'
        for job in ('publish-hosted-dev', 'publish-stable'):
            resolve = next(s for s in steps(job) if s.startswith('name: Resolve exact'))
            for names, success in [([expected], True),
                                   ([expected + '-mt8167-arm64'], True),
                                   ([expected, expected + '-mt8167-arm64'], True),
                                   ([expected + '-unexpected'], False), ([], False)]:
                with self.subTest(job=job, names=names), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    artifacts = [{'name': n, 'expired': False} for n in names]
                    artifacts += [{'name': expected, 'expired': True},
                                  {'name': expected + '-other', 'expired': False}]
                    (root / 'artifacts.json').write_text(json.dumps({'artifacts': artifacts}))
                    # No network: gh's transport is a fixture; the workflow's jq
                    # query and shell lookup are executed unchanged.
                    stub = 'gh() { test "$1" = api; while [[ "$1" != --jq ]]; do shift; done; shift; jq -r "$1" artifacts.json; }\n'
                    result = self.run_shell(stub + script(resolve), root,
                        HEAD_BRANCH='release/0.15.0', HEAD_SHA='1234567' + 'a' * 33,
                        RUN_ID='1', GITHUB_REPOSITORY='example/product',
                        GITHUB_OUTPUT=str(root / 'output'))
                    self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
                    if success:
                        self.assertEqual((root / 'output').read_text(), 'name=' + expected + '\n')

    def test_legacy_nested_request_routes_without_collector(self):
        # merge-multiple=false adds a directory even for an old ARM32 artifact.
        # Run the real old request consumer, not a mocked successful route.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = root / 'request-artifact/libreecho-0.14.0-1234567/run/release-request.json'
            request.parent.mkdir(parents=True)
            request.write_text(json.dumps(dict(schema='libreecho-release-request-v1',
                purpose='dev', channel='dev', targets=['radar_puffin', 'biscuit'])))
            result = subprocess.run([sys.executable, str(ROOT / 'build/ci/release_route.py'),
                '--artifact-root', str(root / 'request-artifact'), '--branch', 'release/0.14.0',
                '--event', 'workflow_dispatch'], text=True, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, 'channel=dev\n')

    def test_optional_mirror_handoff_and_manual_pointer_boundaries(self):
        pointer = PUBLISH.split('  advance-v3-pointer:', 1)[1].split('  route-publication:', 1)[0]
        self.assertIn('options: [radar_puffin, biscuit, lidar]', PUBLISH)
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.advance_pointer == true", pointer)
        self.assertIn('environment: ota-signing', pointer)
        self.assertNotIn('github.event.workflow_run.head_sha', pointer)
        self.assertIn('^radar-puffin-build-', pointer)
        for job in ('publish-hosted-dev', 'publish-stable'):
            lane = steps(job)
            mirror = next(s for s in lane if s.startswith('name: Prepare mirror handoff'))
            upload = next(s for s in lane if 'mirror-handoff.json' in s and 'uses: actions/upload-artifact@' in s)
            self.assertIn('if-no-files-found: ignore', upload)
            self.assertLess(lane.index(mirror), lane.index(upload))
            self.assertLess(next(i for i, s in enumerate(lane) if s.startswith('name: Publish ')), lane.index(mirror))
            self.assertNotIn('publish_dev_pointer.py', '\n'.join(lane))
            for helper in (False, True):
                with self.subTest(job=job, helper=helper), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    path = root / 'build/ci/mirror_handoff.py'
                    if helper:
                        path.parent.mkdir(parents=True)
                        path.write_text('import pathlib, sys\npathlib.Path("called").write_text(" ".join(sys.argv[1:]))\n')
                    result = self.run_shell(script(mirror), root, RELEASE_TAG='immutable-tag')
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual((root / 'called').exists(), helper)
                    if helper:
                        self.assertEqual((root / 'called').read_text(),
                            '--assets release-assets --tag immutable-tag --output mirror-handoff.json')
                        path.write_text('raise SystemExit(19)\n')
                        self.assertEqual(self.run_shell(script(mirror), root,
                                         RELEASE_TAG='immutable-tag').returncode, 19)


if __name__ == '__main__':
    unittest.main()
