#!/usr/bin/env python3
import json
import hashlib
from unittest import mock
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[2]
CACHE = ROOT / "build/component-cache.py"
BUILD_SCRIPT = ROOT / "build/build.sh"
from importlib.util import module_from_spec, spec_from_file_location


def load_module():
    spec = spec_from_file_location(
        "fetch_public_deps", ROOT / "build/ci/fetch-public-deps.py")
    assert spec and spec.loader
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MODELS = {
    "alexa": "9011a8155b04de858c48038529235cbc0e42e9fca05a55bf588cb80a653a723b",
    "okay_nabu": "0689abe1912a95a3318a0d8cb2e67bad0cbcfe3e24dd6e050c75debddfb6f891",
    "hey_jarvis": "21a7976add39ee24ec96c63d96b7aaa18e24d1d9824b963e451da8feb4b78b77",
    "hey_mycroft": "c2a9b6ed51182db72e014781d5a4ece1929dc232a40b5b4be384f0295f0e1571",
    "vad": "7aa4db6d5fb7c5358609f6931e7847d303c16a43d178638bc14104f50d7eff5f",
}


class WakeWordInputTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = load_module()
        self.records = {
            record["name"]: record
            for record in json.loads(
                (ROOT / "build/inputs/public-inputs.json").read_text()
            )["inputs"]
        }

    def test_tflite_micro_is_pinned_by_commit(self) -> None:
        record = self.records["tflite-micro-source"]
        self.assertEqual(record["kind"], "source-git")
        self.assertEqual(record["redistribution"], "source-git-pinned")
        self.assertEqual(
            record["commit"], "5d5a2e9afce50bf2dc75f5e8b10776aef13157b6")
        self.assertEqual(record["license"], "Apache-2.0")

    def test_frontend_sources_pin_their_digests(self) -> None:
        expected = {
            "flatbuffers-source":
                "9102253214dea6ae10c2ac966ea1ed2155d22202390b532d1dea64935c518ada",
            "kissfft-source":
                "1782cd90f036765523c72b521ecb1df321883d3cfca65097ba139ff60e696051",
            "eyalroz-printf-source":
                "2886f161744f740d4d857962d18839fae65c53e8411abe41934def0f9bf4a670",
        }
        for name, digest in expected.items():
            record = self.records[name]
            self.assertEqual(record["kind"], "source-archive-tree")
            self.assertEqual(record["sha256"], digest)
            self.assertEqual(record["redistribution"], "cleared")

    def test_model_source_pins_five_v2_models(self) -> None:
        record = self.records["micro-wake-word-models-source"]
        self.assertEqual(record["kind"], "source-git")
        self.assertEqual(
            record["commit"], "40ff33f57f8fc6ad71a75ef085abbf742495b225")
        pins = {Path(pin["path"]).stem: pin["sha256"]
                for pin in record["models"] if pin["path"].endswith(".tflite")}
        self.assertEqual(pins, MODELS)
        metadata = {Path(pin["path"]).stem: pin["sha256"]
                    for pin in record["models"] if pin["path"].endswith(".json")}
        self.assertEqual(metadata, {
            "alexa": "1d999798b35b1fe2606465b75ab840be51c1811d2909d5e620cefb6e96f8abd0",
            "okay_nabu": "6dd65604f70fe5ea9d1af73a7bf239529d1fbabc363807f45d2b22ce464ddbed",
            "hey_jarvis": "b153867d818675d8abcc9dace474afe7f83551ae0d5a9b1d71a98681320185af",
            "hey_mycroft": "57b2b06fe5fdbbe834a242fabc7af31e4194a550fc382b2c88636a6d62d0d57e",
            "vad": "bd8c9cd4350814f761e651685ae5196e2a56521aaf5670071ba742927de58ed7",
        })
        self.assertTrue(all(
            pin["path"].startswith("models/v2/")
            for pin in record["models"]))

    def test_model_pin_without_digest_fails_load(self) -> None:
        record = dict(self.records["micro-wake-word-models-source"])
        record["name"] = "bad-models"
        record["models"] = [dict(record["models"][0], sha256="not-a-digest")]
        inventory = {
            "schema": "libreecho-public-inputs-v1",
            "inputs": [record],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "inputs.json"
            path.write_text(json.dumps(inventory))
            with self.assertRaises(ValueError):
                self.module.load(path)

    def test_wake_tflm_is_wired_into_the_build(self) -> None:
        build = (ROOT / "build/build.sh").read_text()
        for variable in (
            "WAKE_TFLM_SOURCE", "WAKE_TFLM_FLATBUFFERS_SOURCE",
            "WAKE_TFLM_KISSFFT_SOURCE", "WAKE_TFLM_PRINTF_SOURCE",
            "WAKE_TFLM_MODELS_ROOT", "WAKE_TFLM_PREFIX",
            "build_micro_wake_word.sh", "wake-tflm",
        ):
            self.assertIn(variable, build)

        # Without the Platform names a successful build silently selects ET only.
        self.assertEqual(build.count('LIBREECHO_WAKE_MWW_PREFIX="$WAKE_TFLM_PREFIX"'), 2)
        self.assertIn('LIBREECHO_MWW_MODELS="$WAKE_MWW_MODELS"', build)

    def test_stage_checks_model_bytes_and_refuses_missing_or_symlinked_inputs(self) -> None:
        for suffix in ("tflite", "json"):
            for mode in ("valid", "tampered", "missing", "symlink", "ancestor-symlink"):
                with self.subTest(mode=mode, suffix=suffix):
                    self.check_staged_model(suffix, mode)

    def check_staged_model(self, suffix, mode):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            record = dict(self.records["micro-wake-word-models-source"])
            relative = f"models/v2/alexa.{suffix}"
            record["models"] = [{"path": relative,
                "sha256": hashlib.sha256(b"reviewed").hexdigest()}]
            def checkout(_record, destination):
                path = destination / relative
                path.parent.mkdir(parents=True)
                if mode == "missing":
                    return
                if mode == "ancestor-symlink":
                    outside = base / "outside-dir"
                    outside.mkdir()
                    path.parent.rmdir()
                    path.parent.symlink_to(outside, target_is_directory=True)
                    path.write_bytes(b"reviewed")
                elif mode == "symlink":
                    outside = base / "outside"
                    outside.write_bytes(b"reviewed")
                    path.symlink_to(outside)
                else:
                    path.write_bytes(b"reviewed" if mode == "valid" else b"changed")
            with mock.patch.object(self.module, "clone_pinned_source", side_effect=checkout):
                inventory = {"inputs": [record]}
                if mode == "valid":
                    self.module.stage(inventory, base / "out", base)
                    self.assertEqual((base / "out" / record["name"] /
                                      relative).read_bytes(), b"reviewed")
                else:
                    with self.assertRaises(ValueError):
                        self.module.stage(inventory, base / "out", base)

    def test_archive_stage_also_authenticates_json_metadata(self):
        import io
        import tarfile
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            archive = base / "models.tar"
            with tarfile.open(archive, "w") as tar:
                entry = tarfile.TarInfo("source/models/v2/alexa.json")
                entry.size = len(b"reviewed")
                tar.addfile(entry, io.BytesIO(b"reviewed"))
            record = dict(self.records["micro-wake-word-models-source"],
                          archive_url="https://example.invalid/models.tar",
                          archive_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
                          models=[{"path": "models/v2/alexa.json",
                                   "sha256": hashlib.sha256(b"reviewed").hexdigest()}])
            def fetch(_record, _url, _digest, destination, **_kwargs):
                destination.write_bytes(archive.read_bytes())
            with mock.patch.object(self.module, "fetch_archive", side_effect=fetch):
                self.module.stage({"inputs": [record]}, base / "valid", base)
                record["models"][0]["sha256"] = "0" * 64
                with self.assertRaisesRegex(ValueError, "model digest mismatch"):
                    self.module.stage({"inputs": [record]}, base / "invalid", base)

    def test_flat_override_verification_checks_metadata_before_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            models = base / "models"
            models.mkdir()
            record = dict(self.records["micro-wake-word-models-source"])
            record["models"] = []
            for suffix in ("json", "tflite"):
                name = "alexa." + suffix
                (models / name).write_bytes(b"reviewed")
                record["models"].append({"path": "models/v2/" + name,
                    "sha256": hashlib.sha256(b"reviewed").hexdigest()})
            inventory = base / "inputs.json"
            inventory.write_text(json.dumps({"schema": "libreecho-public-inputs-v1",
                                             "inputs": [record]}))
            argv = [str(inventory), "--verify-wake-models", str(models)]
            self.assertEqual(self.module.main(argv), 0)
            (models / "alexa.json").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "model digest mismatch"):
                self.module.main(argv)
        build = BUILD_SCRIPT.read_text()
        self.assertLess(build.index('--verify-wake-models "$WAKE_TFLM_MODELS_ROOT"'),
                        build.index('component_cache_restore wake-tflm'))

    def test_model_pin_paths_fail_closed(self) -> None:
        record = dict(self.records["micro-wake-word-models-source"])
        for path in ("../alexa.tflite", "/alexa.tflite", "models/../alexa.tflite"):
            with self.subTest(path=path):
                record["models"] = [{"path": path, "sha256": "a" * 64}]
                with self.assertRaises(ValueError):
                    self.module._validate_model_pins(record)

    def test_both_engines_remain_pinned(self) -> None:
        for name in ("executorch-source", "wakeword-executorch-melspectrogram",
                     "wakeword-executorch-embedding", "wakeword-alexa",
                     "wakeword-embedding", "wakeword-melspectrogram"):
            self.assertIn(name, self.records)



class WakeTflmCacheKeyTests(unittest.TestCase):
    """The wake-tflm cache key must follow model bytes and local TFLM state."""

    def key(self, models: Path, tflm_state: str) -> str:
        return subprocess.check_output(
            ["python3", str(CACHE), "key", "--component", "wake-tflm",
             "--value", "contract=micro-wake-word-tflm-v2",
             "--value", f"tflm_state={tflm_state}",
             "--tree", f"micro-wake-word-models={models}"],
            text=True,
        ).strip()

    def seed_models(self, models: Path) -> None:
        for name in ("alexa", "okay_nabu", "hey_jarvis", "hey_mycroft", "vad"):
            (models / f"{name}.tflite").write_bytes(b"model-v1")
            (models / f"{name}.json").write_text("{}")

    def test_changed_model_bytes_cannot_reuse_prior_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            models = Path(temp) / "models"
            models.mkdir()
            self.seed_models(models)
            stale_key = self.key(models, "clean")
            cache_root = Path(temp) / "cache"
            stage = Path(temp) / "stage"
            stage.mkdir()
            (stage / "prefix").mkdir()
            (stage / "models").mkdir()
            subprocess.check_call(
                ["python3", str(CACHE), "store", "--cache-root",
                 str(cache_root), "--component", "wake-tflm", "--key",
                 stale_key, "--source", str(stage)],
                stdout=subprocess.DEVNULL,
            )
            (models / "alexa.tflite").write_bytes(b"model-v2")
            fresh_key = self.key(models, "clean")
            self.assertNotEqual(stale_key, fresh_key)
            restored = subprocess.run(
                ["python3", str(CACHE), "restore", "--cache-root",
                 str(cache_root), "--component", "wake-tflm", "--key",
                 fresh_key, "--destination", str(Path(temp) / "out")],
                capture_output=True, text=True,
            )
            self.assertEqual(restored.returncode, 3)
            self.assertFalse((Path(temp) / "out").exists())

    def test_unchanged_model_tree_retains_reuse(self) -> None:
        with tempfile.TemporaryDirectory() as left, \
                tempfile.TemporaryDirectory() as right:
            first, second = Path(left) / "models", Path(right) / "models"
            first.mkdir()
            second.mkdir()
            self.seed_models(first)
            self.seed_models(second)
            self.assertEqual(self.key(first, "clean"),
                             self.key(second, "clean"))

    def test_local_tflm_override_state_moves_the_key(self) -> None:
        build = BUILD_SCRIPT.read_text()
        self.assertIn(
            'wake_tflm_state="$(source_state_sha256 "$WAKE_TFLM_SOURCE")"',
            build)
        self.assertIn('--value "tflm_state=$wake_tflm_state"', build)
        self.assertIn(
            '--tree "micro-wake-word-models=$WAKE_TFLM_MODELS_ROOT"', build)
        with tempfile.TemporaryDirectory() as temp:
            models = Path(temp) / "models"
            models.mkdir()
            self.seed_models(models)
            self.assertNotEqual(self.key(models, "clean"),
                                self.key(models, "dirty"))


if __name__ == "__main__":
    unittest.main()
