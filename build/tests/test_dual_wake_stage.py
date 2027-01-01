"""Run Product's actual TFLM staging block; stub only compilation."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).parents[2]
CACHE = ROOT / "build/component-cache.py"
MODELS = ("alexa", "okay_nabu", "hey_jarvis", "hey_mycroft", "vad")


class DualWakeStageTests(unittest.TestCase):
    def test_cold_build_cache_hit_and_model_change(self):
        text = (ROOT / "build/build.sh").read_text()
        start = text.index('  echo "=== restoring or building microWakeWord')
        end = text.index('  echo "=== restoring or building ARM32 dual-engine', start)
        block = text[start:end]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            tools = base / "tools/wakeword"
            tools.mkdir(parents=True)
            builder = tools / "build_micro_wake_word.sh"
            builder.write_text('''#!/bin/bash
set -eu
while (($#)); do
  if [[ "$1" == --output ]]; then output=$2; fi
  shift
done
printf 'build\\n' >> "$CALLS"
mkdir -p "$output/lib" "$output/include"
printf tflm > "$output/lib/libtflm-micro.a"
printf frontend > "$output/lib/libmicrowakeword-frontend.a"
printf header > "$output/include/test.h"
''')
            builder.chmod(0o755)
            source = base / "tflm"
            source.mkdir()
            subprocess.run(["git", "init", "-q", str(source)], check=True, timeout=10)
            (source / "source.cc").write_text("source")
            subprocess.run(["git", "-C", str(source), "add", "."], check=True, timeout=10)
            subprocess.run(["git", "-C", str(source), "-c", "user.name=Test",
                            "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture"],
                           check=True, timeout=10)
            models = base / "models"
            models.mkdir()
            for name in MODELS:
                (models / f"{name}.tflite").write_bytes(b"v1")
                (models / f"{name}.json").write_text("{}")
            env = dict(os.environ, RUN=str(base / "run"), TOOLS_DIR=str(base / "tools"),
                       WAKE_TFLM_SOURCE=str(source), WAKE_TFLM_MODELS_ROOT=str(models),
                       WAKE_TFLM_FLATBUFFERS_SOURCE=str(source),
                       WAKE_TFLM_KISSFFT_SOURCE=str(source), WAKE_TFLM_PRINTF_SOURCE=str(source),
                       UI_CROSS="arm-linux-gnueabihf-", UI_TOOLCHAIN_KEY="fixture", JOBS="1",
                       CACHE_TOOL=str(CACHE), CACHE_ROOT=str(base / "cache"), CALLS=str(base / "calls"))
            helpers = '''
set -euo pipefail
mkdir -p "$RUN"
source_state_sha256() { git -C "$1" diff HEAD | sha256sum | cut -d' ' -f1; }
component_cache_key() { local component=$1; shift; python3 "$CACHE_TOOL" key --component "$component" "$@"; }
component_cache_restore() { python3 "$CACHE_TOOL" restore --cache-root "$CACHE_ROOT" --component "$1" --key "$2" --destination "$3"; }
component_cache_store() { python3 "$CACHE_TOOL" store --cache-root "$CACHE_ROOT" --component "$1" --key "$2" --source "$3"; }
component_materialize() { mkdir -p "$5"; cp -a "$4/." "$5/"; }
'''
            for iteration, expected_builds in enumerate((1, 1, 2, 3, 4)):
                if iteration == 2:
                    (models / "alexa.tflite").write_bytes(b"v2")
                elif iteration == 3:
                    (models / "alexa.json").write_text('{"version":2}')
                elif iteration == 4:
                    (source / "source.cc").write_text("local override")
                result = subprocess.run(["bash", "-c", helpers + block], env=env,
                                        capture_output=True, text=True, timeout=45)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(len((base / "calls").read_text().splitlines()), expected_builds)
                staged = base / "run/components/wake-tflm"
                self.assertEqual((staged / "models/alexa/alexa.tflite").read_bytes(),
                                 b"v2" if iteration >= 2 else b"v1")
                self.assertEqual((staged / "models/alexa/alexa.json").read_text(),
                                 '{"version":2}' if iteration >= 3 else "{}")
                self.assertTrue((staged / "prefix/include/test.h").is_file())


if __name__ == "__main__":
    unittest.main()
