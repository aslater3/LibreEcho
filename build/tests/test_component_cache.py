#!/usr/bin/env python3
"""Behavioral checks for the GitHub-backed component-cache boundary."""
from __future__ import annotations
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[2]
CACHE = ROOT / "build/component-cache.py"


def tool(*cmd: str) -> None:
    """Run a host toolchain step for a fixture.

    GitHub runners now and then stall `ar` past any sane limit on a file of a
    few bytes (0.2 s normally).  Give it no stdin, a generous limit and one
    more try, so a runner stall is not reported as a cache-staging fault.
    """
    for attempt in (1, 2):
        try:
            subprocess.run(cmd, check=True, timeout=60, stdin=subprocess.DEVNULL)
            return
        except subprocess.TimeoutExpired:
            if attempt == 2:
                raise

class ComponentCacheTests(unittest.TestCase):
    def key(self, tree: Path) -> str:
        return subprocess.check_output(
            ["python3", str(CACHE), "key", "--component", "smoke", "--tree", f"root={tree}"],
            text=True,
        ).strip()

    def test_external_symlink_is_hashed_logically_without_following_private_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "tree"
            root.mkdir()
            (root / "payload").write_bytes(b"same")
            (root / "private-pointer").symlink_to("/external/private-state/CURRENT")
            first = self.key(root)
            (root / "private-pointer").unlink()
            (root / "private-pointer").symlink_to("/elsewhere/out/CURRENT")
            second = self.key(root)
            self.assertEqual(first, second)

    def test_same_content_in_different_directories_has_same_key(self):
        with tempfile.TemporaryDirectory() as left, tempfile.TemporaryDirectory() as right:
            a, b = Path(left) / "tree", Path(right) / "tree"
            for root in (a, b):
                (root / "nested").mkdir(parents=True)
                (root / "nested/item").write_bytes(b"stable")
            self.assertEqual(self.key(a), self.key(b))


class WakeDependencyClosureTests(unittest.TestCase):
    """Run the shipped staging loop: a cached ExecuTorch install must stay linkable."""

    ARCHIVES = (
        "libxnnpack_backend.a", "libextension_module_static.a",
        "libextension_data_loader.a", "libextension_flat_tensor.a",
        "libextension_named_data_map.a", "libextension_tensor.a", "libexecutorch.a",
        "libexecutorch_core.a", "libextension_threadpool.a", "libXNNPACK.a",
        "libxnnpack-microkernels-prod.a", "libpthreadpool.a", "libcpuinfo.a",
        "libflatccrt.a",
    )

    def stage(self, build: Path, destination: Path):
        builder = (ROOT / "build/build.sh").read_text()
        start = builder.index("      for archive in \\\n          libxnnpack_backend.a")
        end = builder.index("      component_cache_store wake-et", start)
        return subprocess.run(
            ["bash", "-euc", builder[start:end]],
            env={**os.environ, "WAKE_ET_BUILD": str(build),
                 "WAKE_ET_WORK": str(destination)},
            capture_output=True, text=True, timeout=10,
        )

    def fixture(self, build: Path):
        lib = build / "install/lib"
        header = build / "install/include/executorch/extension/module/module.h"
        lib.mkdir(parents=True)
        header.parent.mkdir(parents=True)
        header.write_text("// module\n")
        for name in self.ARCHIVES:
            tool("ar", "rcs", str(lib / name))

    def test_cached_install_keeps_every_linked_archive_and_the_headers(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            build, cached = root / "executorch-wake", root / "cached"
            self.fixture(build)
            (root / "dependency.c").write_text("int dependency_probe(void) { return 42; }\n")
            tool("cc", "-c", str(root / "dependency.c"), "-o", str(root / "dependency.o"))
            tool("ar", "rcs", str(build / "install/lib/libexecutorch_core.a"),
                 str(root / "dependency.o"))
            result = self.stage(build, cached)
            self.assertEqual(result.returncode, 0, result.stderr)
            for name in self.ARCHIVES:
                restored = cached / "lib" / name
                self.assertTrue(restored.is_file(), f"archive lost from wake-et cache: {name}")
                self.assertEqual(restored.read_bytes(),
                                 (build / "install/lib" / name).read_bytes())
            self.assertTrue(
                (cached / "include/executorch/extension/module/module.h").is_file())
            (root / "main.c").write_text(
                "int dependency_probe(void); int main(void) { return dependency_probe() != 42; }\n")
            tool("cc", str(root / "main.c"), str(cached / "lib/libexecutorch_core.a"),
                 "-o", str(root / "probe"))
            self.assertEqual(subprocess.run([str(root / "probe")]).returncode, 0)

    def test_missing_archive_fails_instead_of_caching_an_incomplete_install(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            build, cached = root / "executorch-wake", root / "cached"
            self.fixture(build)
            (build / "install/lib/libxnnpack_backend.a").unlink()
            result = self.stage(build, cached)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("ExecuTorch archive is missing: libxnnpack_backend.a", result.stderr)
            self.assertFalse(cached.exists())


if __name__ == "__main__":
    unittest.main()
