"""Check the Product switch using the actual packaging shell fragment."""
from pathlib import Path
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
        for changes in ({}, {"TARGET": "biscuit"}, {"UPDATE_CHANNEL": "stable"},
                        {"GITHUB_EVENT_NAME": "push"}, {"GITHUB_HEAD_REF": "another"},
                        {"GITHUB_EVENT_NAME": "workflow_dispatch"}):
            env = {**profile, **changes}
            result = subprocess.check_output(["bash", "-eu", "-c", script], env=env, text=True)
            self.assertEqual(result.strip(), "voice_front_end=" + ("off" if changes else "radar-v1"))
