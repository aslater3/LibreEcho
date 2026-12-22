"""Exercise the actual Product post-packaging check on real SquashFS files."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


@unittest.skipUnless(shutil.which("mksquashfs") and shutil.which("unsquashfs"),
                     "requires squashfs-tools")
class DecoderPayload(unittest.TestCase):
    def test_packaged_bytes_not_input_or_manifest(self):
        source = (Path(__file__).resolve().parents[1] / "build.sh").read_text()
        check = source[source.index("stt_decoder_expected="):source.index('stt_payload_sha="$(')]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            member = root / "tree/usr/local/share/libreecho/stt/decoder-epoch-99-avg-1.int8.onnx"
            member.parent.mkdir(parents=True)
            member.write_bytes(b"corrected fixture")
            subprocess.run(["mksquashfs", "tree", "test.sq", "-noappend", "-processors", "1"],
                           cwd=root, check=True, stdout=subprocess.DEVNULL)
            def run(script):
                return subprocess.run(["bash", "-euo", "pipefail", "-c", "STT_PAYLOAD=test.sq\n" + script],
                                      cwd=root, capture_output=True).returncode
            self.assertNotEqual(run(check), 0)
            fixture = hashlib.sha256(member.read_bytes()).hexdigest()
            matched = check.replace("c03d093958235e695c65ca330f45567cd927ba224df11857f93e996be9cea291", fixture)
            self.assertEqual(run(matched), 0)
            self.assertNotEqual(run(matched.replace("decoder-epoch", "missing-epoch")), 0)
