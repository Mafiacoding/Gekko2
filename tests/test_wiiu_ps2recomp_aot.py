#!/usr/bin/env python3
"""Regression gates for the private PS2Recomp -> Wii U AOT build path.

The build test uses a minimal scratch checkout and a fake make/wut installation. It verifies
argument passing, private-include overlay and artifact handling without claiming a devkitPPC
build, Cemu execution or physical Wii U result.
"""
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/build_wiiu_private_aot.sh"


class WiiUPrivateAOTBuildTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.repo = self.base / "checkout"
        self.tools = self.repo / "tools"
        for directory in (
            self.tools,
            self.repo / "include",
            self.repo / "source/core/recompiler",
            self.repo / "source/core/ee",
            self.repo / "third_party",
            self.repo / "arm",
            self.repo / "wiiu",
        ):
            directory.mkdir(parents=True, exist_ok=True)
        (self.repo / "Makefile").write_text("# fake test checkout\n")
        (self.repo / "source/core/recompiler/ee_aot_generated.inc").write_text("TRACKED_EMPTY\n")
        (self.repo / "source/core/ee/ee_aot_complex_generated.inc").write_text("TRACKED_COMPLEX_EMPTY\n")
        shutil.copy2(SCRIPT, self.tools / SCRIPT.name)
        self.devkit = self.base / "devkitpro"
        (self.devkit / "wut/share").mkdir(parents=True)
        (self.devkit / "wut/share/wut_rules").write_text("# fake wut\n")
        (self.devkit / "devkitPPC/bin").mkdir(parents=True)
        bindir = self.devkit / "tools/bin"
        bindir.mkdir(parents=True)
        make = bindir / "make"
        make.write_text(r'''#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >> "$DEVKITPRO/make-calls.log"
grep -q PRIVATE_EE_AOT source/core/recompiler/ee_aot_generated.inc
grep -q PRIVATE_COMPLEX_AOT source/core/ee/ee_aot_complex_generated.inc
target=
for arg in "$@"; do
  case "$arg" in TARGET=*) target=${arg#TARGET=} ;; esac
done
[[ -n $target ]]
cd wiiu
printf 'fake elf\n' > "$target.elf"
printf 'fake rpx\n' > "$target.rpx"
printf 'fake wuhb\n' > "$target.wuhb"
''')
        make.chmod(make.stat().st_mode | stat.S_IXUSR)
        self.private = self.base / "private-aot"
        (self.private / "core/ee").mkdir(parents=True)
        (self.private / "ee_aot_generated.inc").write_text("PRIVATE_EE_AOT\n")
        (self.private / "core/ee/ee_aot_complex_generated.inc").write_text("PRIVATE_COMPLEX_AOT\n")

    def tearDown(self):
        self.temp.cleanup()

    def run_build(self, private=None, devkit=None):
        env = os.environ.copy()
        devkit = self.devkit if devkit is None else devkit
        env.update(DEVKITPRO=str(devkit), DEVKITPPC=str(devkit / "devkitPPC"), JOBS="2")
        return subprocess.run(
            ["bash", str(self.tools / SCRIPT.name), str(self.private if private is None else private)],
            cwd=self.repo, env=env, text=True, capture_output=True,
        )

    def test_private_overlay_and_wiiu_artifacts(self):
        result = self.run_build()
        self.assertEqual(result.returncode, 0, result.stderr)
        target = "gekko2-wiiu-private-aot"
        for ext, marker in (("elf", "elf"), ("rpx", "rpx"), ("wuhb", "wuhb")):
            artifact = self.private / f"{target}.{ext}"
            self.assertEqual(artifact.read_text(), f"fake {marker}\n")
            self.assertEqual(stat.S_IMODE(artifact.stat().st_mode), 0o600)
        calls = (self.devkit / "make-calls.log").read_text().splitlines()
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertIn("-C wiiu", call)
            self.assertIn("JIT=0", call)
            self.assertIn("BUILD=build-private-aot", call)
            self.assertIn(f"TARGET={target}", call)
            self.assertIn("EXTRA_CFLAGS=-DGEKKO2_EE_AOT", call)
        self.assertIn("wuhb", calls[1].split())
        self.assertTrue((self.private / "wiiu-aot-build.log").exists())
        self.assertEqual((self.repo / "source/core/recompiler/ee_aot_generated.inc").read_text(), "TRACKED_EMPTY\n")
        self.assertEqual((self.repo / "source/core/ee/ee_aot_complex_generated.inc").read_text(), "TRACKED_COMPLEX_EMPTY\n")

    def test_rejects_private_directory_inside_checkout(self):
        inside = self.repo / "private-aot"
        shutil.copytree(self.private, inside)
        result = self.run_build(inside)
        self.assertEqual(result.returncode, 1)
        self.assertIn("outside the checkout", result.stderr)
        self.assertFalse((self.devkit / "make-calls.log").exists())

    def test_missing_wut_fails_before_make(self):
        (self.devkit / "wut/share/wut_rules").unlink()
        result = self.run_build()
        self.assertEqual(result.returncode, 1)
        self.assertIn("wiiu-dev", result.stderr)
        self.assertFalse((self.devkit / "make-calls.log").exists())


class WiiUAOTAdmissionSourceTest(unittest.TestCase):
    def test_non_jit_app_preserves_aot_admission_and_disables_fast_run(self):
        source = (ROOT / "wiiu/app/g2_app.c").read_text()
        self.assertIn('#include "core/recompiler/ee_aot.h"', source)
        self.assertIn(
            "gekko2_optimization_mask |= GEKKO2_OPT_BIT(GEKKO2_OPT_EE_JIT) | "
            "GEKKO2_OPT_BIT(GEKKO2_OPT_EE_BLOCKS);",
            source,
        )
        self.assertIn('"EE AOT on: %u ELF-bound blocks; interpreter fallback active"', source)
        self.assertIn(
            "gekko2_wiiu_iw = config->fast_run && !gekko2_opt_enabled(GEKKO2_OPT_EE_JIT);",
            source,
        )
        self.assertIn('"ps2recomp-aot"', source)
        self.assertIn('"# aot t=%llus blocks=%u retired=%llu ee_instr=%llu\\n"', source)


if __name__ == "__main__":
    unittest.main()
