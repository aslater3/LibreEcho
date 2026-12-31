#!/usr/bin/env python3
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parents[2]
from importlib.util import module_from_spec, spec_from_file_location

def load(name, path):
    spec = spec_from_file_location(name, path)
    assert spec and spec.loader
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

module = load("fetch_public_deps", ROOT / "build/ci/fetch-public-deps.py")


class PublicInputTests(unittest.TestCase):
    def test_inventory_is_closed_and_contains_blockers(self):
        data = module.load(ROOT / "build/inputs/public-inputs.json")
        self.assertEqual(data["schema"], "libreecho-public-inputs-v1")
        self.assertTrue(any(x["redistribution"] != "cleared" for x in data["inputs"]))

    def test_core_runtime_notice_does_not_claim_a_cleared_blocker(self):
        notice = (ROOT / "release/THIRD_PARTY_NOTICES.md").read_text()
        self.assertNotIn("open aggregate release blocker", notice)
        self.assertIn("independently verified for each", notice)
        self.assertIn("candidate.", notice)

    def test_nl80211_dependency_is_pinned_and_wired_into_build(self):
        data = module.load(ROOT / "build/inputs/public-inputs.json")
        records = {item["name"]: item for item in data["inputs"]}
        libnl = records["libnl"]
        self.assertEqual(libnl["sha256"], "2a56e1edefa3e68a7c00879496736fdbf62fc94ed3232c0baba127ecfa76874d")
        self.assertEqual(libnl["license"], "LGPL-2.1-only")
        self.assertEqual(libnl["redistribution"], "cleared")
        pipeline = (ROOT / "build/build.sh").read_text()
        workflow = (ROOT / ".github/workflows/build-release.yml").read_text()
        self.assertIn("LIBREECHO_LIBNL_SOURCE_ARCHIVE", pipeline)
        self.assertIn('--libnl-archive "$LIBNL_SOURCE_ARCHIVE"', pipeline)
        self.assertIn("LIBREECHO_LIBNL_SOURCE_ARCHIVE:", workflow)
        components = json.loads((ROOT / "release/components.json").read_text())
        wpa = next(item for item in components["components"] if item["id"] == "wpa-supplicant")
        catalog_libnl = next(
            item for item in components["components"] if item["id"] == "libnl"
        )
        self.assertEqual(catalog_libnl["license"], libnl["license"])
        self.assertEqual(catalog_libnl["download_location"], libnl["url"])
        self.assertEqual(catalog_libnl["source_offer"], libnl["url"])
        self.assertEqual(catalog_libnl["source_archive_sha256"], libnl["sha256"])
        self.assertEqual(
            wpa["binary_sha256"],
            "43b2933a79dfdf0a000a21c4ccafc7333676e94b85e58033fdf33848146d8d30",
        )
        lidar_wpa = wpa["target_variants"]["lidar"]
        self.assertEqual(
            lidar_wpa["binary_sha256"],
            "5aab13db37827d0fc998f3193ec8e12badfbbaf864e90a69433882cbbcc84f0e",
        )
        self.assertIn("target_variants", pipeline)
        self.assertIn('item["target_variants"]["lidar"]["binary_sha256"]', pipeline)
        self.assertIn("wpa_supplicant catalog identity mismatch", pipeline)
        self.assertIn(
            '--expected-wpa-supplicant-sha256 "$wpa_supplicant_sha"', pipeline
        )
        self.assertIn(
            'if [[ "$PUBLIC_RELEASE_MODE" == 1 ]]; then\n  wpa_catalog_sha=',
            pipeline,
        )

    def test_lidar_image_packages_and_verifies_the_wifi_profile(self):
        # Without /etc/wifi/wpa_supplicant.conf libreecho-init never starts
        # the client supplicant, so Lidar first-boot setup cannot scan or
        # persist the joined network (SAVE_CONFIG needs update_config=1).
        pipeline = (ROOT / "build/build.sh").read_text()
        marker = "=== packaging canonical ARM64 Lidar recovery image ==="
        self.assertIn(marker, pipeline)
        lidar = pipeline.split(marker, 1)[1]
        build, verify = lidar.split("=== independent image verification ===", 1)
        self.assertIn(
            '--wpa-supplicant "$WPA_SUPPLICANT" \\\n'
            '    --wifi-config "$IMAGE_WIFI_CONFIG" \\',
            build,
        )
        lidar_verify = verify.split("\nelse\n", 1)[1]
        self.assertIn(
            '--expected-wpa-supplicant-sha256 "$wpa_supplicant_sha" \\\n'
            '    --require-wifi-profile \\',
            lidar_verify,
        )

    def test_cleared_records_require_digest_and_https(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "inputs.json"
            path.write_text(json.dumps({"schema": module.SCHEMA, "inputs": [{"name":"x","url":"http://bad","sha256":"","kind":"archive","license":"MIT","redistribution":"cleared"}]}))
            with self.assertRaises(ValueError): module.load(path)

    def test_blocked_input_cannot_be_fetched(self):
        with self.assertRaises(ValueError):
            module.fetch({"name":"private","url":"","sha256":"","redistribution":"blocked-private","kind":"model","license":""}, Path("/tmp/nope"))

    def test_offline_cache_miss_preserves_exception_without_network_or_mirrors(self):
        record = {
            "name": "sendspin-sdk", "redistribution": "cleared",
            "url": "https://example.invalid/source.tar.gz",
            "mirror_urls": ["https://mirror.invalid/source.tar.gz"],
            "sha256": "c" * 64,
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            destination = root / "source.tar.gz"
            with mock.patch.object(module, "download_to") as download:
                with self.assertRaisesRegex(
                    FileNotFoundError, "no cached archive embeds commit"
                ):
                    module.fetch(record, destination, archive_dir=root, commit="a" * 40)
            download.assert_not_called()
            self.assertFalse(destination.exists())
            self.assertFalse(destination.with_name(destination.name + ".part").exists())

    def test_online_fetch_still_retries_mirrors_after_missing_file(self):
        record = {
            "name": "source", "redistribution": "cleared",
            "url": "https://example.invalid/source.tar.gz",
            "mirror_urls": ["https://mirror.invalid/source.tar.gz"],
            "sha256": "c" * 64,
        }
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "source.tar.gz"
            with mock.patch.object(
                module, "download_verified", side_effect=[FileNotFoundError("transport"), None]
            ) as verify:
                self.assertEqual(module.fetch(record, destination), destination)
            self.assertEqual(
                [call.args[0] for call in verify.call_args_list],
                [record["url"], *record["mirror_urls"]],
            )

    def test_inventory_entrypoint_fails_closed_when_blocked(self):
        data = module.load(ROOT / "build/inputs/public-inputs.json")
        self.assertEqual(data["status"], "partially-cleared")
        self.assertTrue(any(item["redistribution"].startswith("blocked-") for item in data["inputs"]))
        firmware = next(item for item in data["inputs"] if item["name"] == "owner-local-connectivity-firmware")
        self.assertEqual(firmware["kind"], "runtime-import-contract")
        self.assertIn("bytes-never-uploaded", firmware["redistribution"])

    def test_ota_signing_wheel_closure_is_reviewed_and_pinned(self):
        data = module.load(ROOT / "build/inputs/public-inputs.json")
        records = {item["name"]: item for item in data["inputs"]}
        expected = {
            "ota-signing-pynacl-wheel": "06b8f6fa7f5de8d5d2f7573fe8c863c051225a27b61e6860fd047b1775807858",
            "ota-signing-cffi-wheel": "610faea79c43e44c71e1ec53a554553fa22321b65fae24889706c0a84d4ad86d",
            "ota-signing-pycparser-wheel": "c3702b6d3dd8c7abc1afa565d7e63d53a1d0bd86cdc24edd75470f4de499cfcc",
            "ota-signing-requirements": "1a3bef434d882d4c3aa45c75491452b02934a4f405119a41f43a2cbf0b866530",
        }
        for name, digest in expected.items():
            self.assertEqual(records[name]["kind"], "reviewed-vendored-input")
            self.assertEqual(records[name]["redistribution"], "reviewed-vendored")
            self.assertEqual(records[name]["sha256"], digest)
            self.assertTrue(records[name]["url"].startswith("vendored://reviewed/python-wheels/"))

    def test_neural_source_pins_are_explicit_and_validated(self):
        data = module.load(ROOT / "build/inputs/public-inputs.json")
        records = {item["name"]: item for item in data["inputs"]}
        self.assertEqual(
            records["onnxruntime-source"]["commit"],
            "8f0278c77bf44b0cc83c098c6c722b92a36ac4b5",
        )
        self.assertEqual(
            records["sherpa-onnx-source"]["commit"],
            "546df6f963ae719dddd8b8d10749e9d9086b0d86",
        )
        for name in ("onnxruntime-source", "sherpa-onnx-source"):
            self.assertTrue(records[name]["url"].startswith("https://"))
            self.assertRegex(records[name]["commit"], r"^[0-9a-f]{40}$")
            self.assertEqual(records[name]["kind"], "source-git")
            self.assertEqual(records[name]["redistribution"], "source-git-pinned")

    def test_target_filter_keeps_untagged_inputs_and_drops_other_targets(self):
        inventory = {
            "schema": "libreecho-public-inputs-v1",
            "inputs": [
                {"name": "shared", "redistribution": "cleared"},
                {"name": "mt8167-only", "redistribution": "cleared", "targets": ["mt8167"]},
                {"name": "radar-only", "redistribution": "cleared", "targets": ["radar_puffin", "biscuit"]},
            ],
        }
        self.assertEqual(
            [record["name"] for record in module.select_inputs(inventory, ["mt8167"])["inputs"]],
            ["shared", "mt8167-only"],
        )
        self.assertEqual(
            [record["name"] for record in module.select_inputs(inventory, ["biscuit"])["inputs"]],
            ["shared", "radar-only"],
        )
        self.assertEqual(module.select_inputs(inventory, None), inventory)
        # The filter never mutates the inventory it was given.
        self.assertEqual(len(inventory["inputs"]), 3)

    def test_source_git_records_require_a_pinned_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "inputs.json"
            path.write_text(json.dumps({"schema": module.SCHEMA, "inputs": [{
                "name": "x", "url": "https://example.invalid/x.git",
                "commit": "not-a-commit", "sha256": "", "kind": "source-git",
                "license": "MIT", "redistribution": "source-git-pinned",
            }]}))
            with self.assertRaises(ValueError):
                module.load(path)


    def test_onnxruntime_declares_a_mirror_with_the_same_pinned_commit(self):
        data = module.load(ROOT / "build/inputs/public-inputs.json")
        record = next(item for item in data["inputs"]
                      if item["name"] == "onnxruntime-source")
        self.assertEqual(record["mirror_urls"],
                         ["https://github.com/intel/onnxruntime.git"])
        self.assertRegex(record["commit"], r"^[0-9a-f]{40}$")

    def test_source_git_clone_falls_back_to_a_mirror(self):
        record = {
            "name": "x", "url": "https://primary.invalid/x.git",
            "mirror_urls": ["https://mirror.invalid/x.git"],
            "commit": "a" * 40,
        }
        clones = []

        def fake_run(command, check):
            if command[1] != "clone":
                return
            clones.append(command[4])
            if command[4] == record["url"]:
                raise subprocess.CalledProcessError(128, command)

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(module.subprocess, "run", side_effect=fake_run):
                module.clone_pinned_source(record, Path(tmp) / "x")
        self.assertEqual(clones, [record["url"], record["mirror_urls"][0]])

    def test_source_git_record_rejects_a_non_https_mirror(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "inputs.json"
            path.write_text(json.dumps({"schema": module.SCHEMA, "inputs": [{
                "name": "x", "url": "https://example.invalid/x.git",
                "mirror_urls": ["http://example.invalid/x.git"],
                "commit": "a" * 40, "sha256": "", "kind": "source-git",
                "license": "MIT", "redistribution": "source-git-pinned",
            }]}))
            with self.assertRaises(ValueError):
                module.load(path)

    def test_busybox_declares_a_byte_identical_mirror(self):
        data = module.load(ROOT / "build/inputs/public-inputs.json")
        record = next(item for item in data["inputs"] if item["name"] == "busybox")
        self.assertEqual(record["mirror_urls"],
                         ["https://sources.buildroot.net/busybox/busybox-1.37.0.tar.bz2"])

    def test_archive_fetch_falls_back_to_a_mirror_with_the_same_digest(self):
        payload = b"archive bytes"
        import hashlib
        record = {
            "name": "x", "url": "https://primary.invalid/x.tar.bz2",
            "mirror_urls": ["https://wrong.invalid/x.tar.bz2",
                            "https://mirror.invalid/x.tar.bz2"],
            "sha256": hashlib.sha256(payload).hexdigest(),
            "redistribution": "cleared",
        }
        tried = []

        def fake_download(url, destination, *, timeout=None):
            tried.append(url)
            if url == record["url"]:
                raise subprocess.CalledProcessError(28, ["curl", url])
            destination.write_bytes(b"other bytes" if "wrong" in url else payload)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "x.tar.bz2"
            with mock.patch.object(module, "download_to", side_effect=fake_download):
                module.fetch(record, out)
            self.assertEqual(out.read_bytes(), payload)
        self.assertEqual(tried, [record["url"], *record["mirror_urls"]])

    def test_archive_fetch_fails_when_no_url_serves_the_digest(self):
        record = {
            "name": "x", "url": "https://primary.invalid/x.tar.bz2",
            "mirror_urls": ["https://mirror.invalid/x.tar.bz2"],
            "sha256": "0" * 64, "redistribution": "cleared",
        }

        def fake_download(url, destination, *, timeout=None):
            destination.write_bytes(b"not the pinned archive")

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "x.tar.bz2"
            with mock.patch.object(module, "download_to", side_effect=fake_download):
                with self.assertRaises(ValueError):
                    module.fetch(record, out)
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
