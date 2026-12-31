"""Check the Product switch using the actual packaging shell fragment."""
import json
from pathlib import Path
import tempfile
import subprocess
import unittest


class FrontEndProfile(unittest.TestCase):
    def test_sandbox_scope(self):
        source = (Path(__file__).resolve().parents[1] / "build.sh").read_text()
        start = source.index("export LIBREECHO_VOICE_FRONT_END=off")
        script = source[start:source.index("target_values=", start)]
        profile = dict(TARGET="radar_puffin", UPDATE_CHANNEL="dev",
                       GITHUB_EVENT_NAME="pull_request",
                       GITHUB_HEAD_REF="feature/voice456-all-product",
                       LIBREECHO_VOICE_FRONT_END="radar-v1")
        with tempfile.TemporaryDirectory() as temp:
            event = Path(temp) / "event.json"
            dispatch = dict(profile, GITHUB_EVENT_NAME="workflow_dispatch",
                            GITHUB_HEAD_REF="", GITHUB_REF="refs/heads/release/0.15.0",
                            GITHUB_EVENT_PATH=str(event), OTA_SIGNING_MODE="local")
            inputs = dict(build_purpose="sandbox", sandbox_signing="signed",
                          targets="radar_puffin", ssh_enabled="disabled")
            for delta, overrides, expected in [
                ({}, {}, "radar-v1"),
                ({"build_purpose": "dev"}, {}, "off"),
                ({"build_purpose": "prd"}, {}, "off"),
                ({"sandbox_signing": "unsigned"}, {}, "off"),
                ({"targets": "radar_puffin,biscuit"}, {}, "off"),
                ({"ssh_enabled": "enabled"}, {}, "off"),
                ({}, {"GITHUB_REF": "refs/heads/main"}, "off"),
                ({}, {"GITHUB_REF": "refs/heads/release/0.14.8"}, "off"),
                ({}, {"OTA_SIGNING_MODE": "github"}, "off"),
                ({}, {"UPDATE_CHANNEL": "stable"}, "off"),
                ({}, {"TARGET": "biscuit"}, "off"),
                ({}, {"TARGET": "lidar"}, "off"),
                ({}, {"TARGET": "octave"}, "off"),
            ]:
                with self.subTest(inputs=delta, env=overrides):
                    event.write_text(json.dumps({"inputs": {**inputs, **delta}}))
                    result = subprocess.check_output(["bash", "-eu", "-c", script],
                                                     env={**dispatch, **overrides}, text=True)
                    self.assertEqual(result.strip(), "voice_front_end=" + expected)
        for changes in ({}, {"TARGET": "biscuit"}, {"TARGET": "lidar"},
                        {"TARGET": "octave"}, {"UPDATE_CHANNEL": "stable"},
                        {"GITHUB_EVENT_NAME": "push"}, {"GITHUB_HEAD_REF": "another"},
                        {"GITHUB_EVENT_NAME": "workflow_dispatch"}):
            env = {**profile, **changes}
            result = subprocess.check_output(["bash", "-eu", "-c", script], env=env, text=True)
            self.assertEqual(result.strip(), "voice_front_end=" + ("off" if changes else "radar-v1"))
