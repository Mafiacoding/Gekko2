#!/usr/bin/env python3
"""Synthetic tests for the Windows converter engine.

No commercial disc/BIOS data is used. The end-to-end test uses real ISO/ELF
handling and real strict AOT lowering, but fake analyzer/recompiler/build
executables to test orchestration. It is not a real generator, wut, Cemu or
physical Wii U result.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "converter"))

from gekko2_converter import UPSTREAM_PS2RECOMP_COMMIT
from gekko2_converter.coverage import CoverageError, lower_generated_source
from gekko2_converter.disc import DiscError, inspect_and_extract, parse_system_cnf
from gekko2_converter.elf import inspect_elf
from gekko2_converter.pipeline import ConversionOptions, ConverterPipeline
from gekko2_converter.tools import Toolchain, ToolError

spec = importlib.util.spec_from_file_location("converter_fixture_elf", ROOT / "tools/ps2recomp_fixture_elf.py")
fixture_elf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture_elf)


def directory_record(name: bytes, extent: int, size: int, directory: bool = False) -> bytes:
    length = 33 + len(name)
    record = bytearray(length + (length & 1))
    record[0] = len(record)
    struct.pack_into("<I", record, 2, extent)
    struct.pack_into(">I", record, 6, extent)
    struct.pack_into("<I", record, 10, size)
    struct.pack_into(">I", record, 14, size)
    record[25] = 2 if directory else 0
    record[28] = 1
    record[32] = len(name)
    record[33 : 33 + len(name)] = name
    return bytes(record)


def make_iso(path: Path, elf: bytes, sector_size: int = 2048, data_offset: int = 0, cnf: bytes | None = None):
    sectors = 32
    image = bytearray(sectors * sector_size)

    def put(logical: int, data: bytes):
        start = logical * sector_size + data_offset
        image[start : start + len(data)] = data

    cnf = cnf or b"BOOT2 = cdrom0:\\BOOT.ELF;1\r\n"
    pvd = bytearray(2048)
    pvd[0] = 1
    pvd[1:6] = b"CD001"
    pvd[6] = pvd[7] = 1
    struct.pack_into("<I", pvd, 80, sectors)
    struct.pack_into(">I", pvd, 84, sectors)
    pvd[40:72] = b"GEKKO2 SYNTHETIC".ljust(32)
    root_record = directory_record(b"\x00", 20, 2048, True)
    pvd[156 : 156 + len(root_record)] = root_record
    struct.pack_into("<H", pvd, 128, 2048)
    struct.pack_into(">H", pvd, 130, 2048)
    put(16, pvd)
    terminator = b"\xffCD001\x01"
    put(17, terminator)
    root = directory_record(b"\x00", 20, 2048, True)
    root += directory_record(b"\x01", 20, 2048, True)
    root += directory_record(b"SYSTEM.CNF;1", 21, len(cnf))
    root += directory_record(b"BOOT.ELF;1", 22, len(elf))
    put(20, root)
    put(21, cnf)
    put(22, elf)
    path.write_bytes(image)


def executable(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def fake_rpx() -> bytes:
    data = bytearray(52)
    data[:7] = b"\x7fELF\x01\x02\x01"
    struct.pack_into(">H", data, 16, 3)
    struct.pack_into(">H", data, 18, 20)
    return bytes(data)


class DiscTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.elf = fixture_elf.build()

    def tearDown(self):
        self.temp.cleanup()

    def test_iso_and_raw_mode2_extract_same_boot_elf(self):
        for name, sector_size, offset in (("game.iso", 2048, 0), ("game.raw", 2352, 24)):
            with self.subTest(name=name):
                image = self.base / name
                make_iso(image, self.elf, sector_size, offset)
                output = self.base / f"{name}.elf"
                result = inspect_and_extract(image, output)
                self.assertEqual(output.read_bytes(), self.elf)
                self.assertEqual(result.boot_record, "BOOT2=BOOT.ELF;1")
                self.assertEqual((result.sector_size, result.data_offset), (sector_size, offset))
                info = inspect_elf(output)
                self.assertEqual(info.function_symbols, 2)
                self.assertFalse(info.stripped)

    def test_system_cnf_rejects_host_traversal(self):
        with self.assertRaises(DiscError):
            parse_system_cnf(b"BOOT2 = cdrom0:\\..\\..\\WINDOWS\\SYSTEM.CNF;1")
        with self.assertRaises(DiscError):
            parse_system_cnf(b"BOOT2 = C:\\GAME.ELF;1")

    def test_missing_system_cnf_fails_closed(self):
        image = self.base / "bad.iso"
        make_iso(image, self.elf)
        data = bytearray(image.read_bytes())
        data[21 * 2048 : 22 * 2048] = bytes(2048)
        image.write_bytes(data)
        with self.assertRaises(DiscError):
            inspect_and_extract(image, self.base / "bad.elf")

    def test_pipeline_inspect_only_needs_no_external_recompilers(self):
        image = self.base / "inspect.iso"
        make_iso(image, self.elf)
        pipeline = ConverterPipeline(
            ConversionOptions(
                input_image=image,
                output_root=self.base / "out",
                toolchain=Toolchain(gekko2_root=ROOT),
                inspect_only=True,
            )
        )
        report = pipeline.run()
        self.assertEqual(report["status"], "inspected")
        self.assertEqual(report["elf"]["function_symbols"], 2)
        self.assertFalse((pipeline.job_dir / "export").exists())
        self.assertTrue((pipeline.job_dir / "work/game.elf").is_file())

    def test_chd_input_invokes_chdman_extractraw(self):
        image = self.base / "synthetic.chd"  # ISO bytes stand in for fake extractor output.
        make_iso(image, self.elf)
        chdman = self.base / "chdman"
        executable(chdman, """#!/usr/bin/env python3
import pathlib, shutil, sys
source = pathlib.Path(sys.argv[sys.argv.index('-i') + 1])
output = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])
shutil.copyfile(source, output)
(pathlib.Path(__file__).parent / 'chdman-args.txt').write_text(' '.join(sys.argv[1:]))
""")
        pipeline = ConverterPipeline(
            ConversionOptions(
                image,
                self.base / "out-chd",
                Toolchain(gekko2_root=ROOT, chdman=chdman),
                inspect_only=True,
            )
        )
        report = pipeline.run()
        self.assertEqual(report["status"], "inspected", report.get("error"))
        arguments = (self.base / "chdman-args.txt").read_text()
        self.assertIn("extractraw", arguments)
        self.assertIn("-i", arguments)
        self.assertIn("-o", arguments)

    def test_stripped_elf_requires_ghidra_before_tool_discovery(self):
        stripped = bytearray(self.elf)
        struct.pack_into("<I", stripped, 32, 0)
        struct.pack_into("<H", stripped, 48, 0)
        image = self.base / "stripped.iso"
        make_iso(image, stripped)
        pipeline = ConverterPipeline(
            ConversionOptions(image, self.base / "out-stripped", Toolchain(gekko2_root=ROOT))
        )
        report = pipeline.run()
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["error"]["code"], "GHIDRA_REQUIRED")
        self.assertTrue(report["elf"]["stripped"])
        self.assertFalse((pipeline.job_dir / "export").exists())


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.elf = self.base / "game.elf"
        self.elf.write_bytes(fixture_elf.build())
        self.output = self.base / "generated"
        self.output.mkdir()
        shutil.copy2(
            ROOT / "tests/fixtures/ps2recomp_a11/ps2_recompiled_functions.cpp",
            self.output / "ps2_recompiled_functions.cpp",
        )
        (self.output / "ps2_recompiled_functions.h").write_text(
            "#pragma once\n#include <cstdint>\nstruct R5900Context;\nclass PS2Runtime;\n"
            "void a11_int_leaf_0x100000(uint8_t* rdram, R5900Context* ctx, PS2Runtime *runtime);\n"
            "void a11_zero_dest_0x100018(uint8_t* rdram, R5900Context* ctx, PS2Runtime *runtime);\n"
        )
        (self.output / "ps2_recompiled_stubs.h").write_text("#pragma once\n")

    def tearDown(self):
        self.temp.cleanup()

    def test_real_fixture_lowers_all_generated_functions(self):
        report = lower_generated_source(ROOT, self.output, self.elf, self.base / "private")
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["functions_lowered"], 2)
        self.assertEqual(report["instructions_lowered"], 13)
        self.assertTrue((self.base / "private/ee_aot_generated.inc").is_file())
        self.assertTrue((self.base / "private/core/ee/ee_aot_complex_generated.inc").is_file())

    def test_elf_word_mismatch_blocks_without_private_aot(self):
        data = bytearray(self.elf.read_bytes())
        data[84] ^= 1  # first instruction word after ELF + program headers
        self.elf.write_bytes(data)
        with self.assertRaises(CoverageError):
            lower_generated_source(ROOT, self.output, self.elf, self.base / "private")
        self.assertFalse((self.base / "private").exists())
        report = json.loads((self.base / "coverage-report.json").read_text())
        self.assertEqual(report["failures"][0]["stage"], "elf_binding")

    def test_unbridged_runtime_stub_blocks(self):
        (self.output / "ps2_recompiled_stubs.h").write_text(
            "#pragma once\n#include <cstdint>\nstruct R5900Context;\nclass PS2Runtime;\n"
            "void sdk_stub_0x200000(uint8_t* rdram, R5900Context* ctx, PS2Runtime *runtime);\n"
        )
        with self.assertRaises(CoverageError):
            lower_generated_source(ROOT, self.output, self.elf, self.base / "private")
        self.assertFalse((self.base / "private").exists())

    def test_missing_definition_blocks(self):
        (self.output / "ps2_recompiled_functions.h").write_text(
            "#pragma once\n#include <cstdint>\nstruct R5900Context;\nclass PS2Runtime;\n"
            "void a11_int_leaf_0x100000(uint8_t* rdram, R5900Context* ctx, PS2Runtime *runtime);\n"
            "void missing_0x300000(uint8_t* rdram, R5900Context* ctx, PS2Runtime *runtime);\n"
            "void a11_zero_dest_0x100018(uint8_t* rdram, R5900Context* ctx, PS2Runtime *runtime);\n"
        )
        with self.assertRaises(CoverageError):
            lower_generated_source(ROOT, self.output, self.elf, self.base / "private")
        self.assertFalse((self.base / "private").exists())


class ToolchainAndPackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _tools(self, analyzer_body: str, recompiler_body: str, bash_body: str) -> Toolchain:
        install = self.base / "install"
        analyzer = install / "bin/ps2_analyzer"
        recompiler = install / "bin/ps2_recomp"
        executable(analyzer, analyzer_body)
        executable(recompiler, recompiler_body)
        manifest = install / "ps2recomp-toolchain.json"
        manifest.write_text(json.dumps({
            "schema": 1,
            "upstream_commit": UPSTREAM_PS2RECOMP_COMMIT,
            "analyzer": "bin/ps2_analyzer",
            "recompiler": "bin/ps2_recomp",
            "sha256": {
                "analyzer": hashlib.sha256(analyzer.read_bytes()).hexdigest(),
                "recompiler": hashlib.sha256(recompiler.read_bytes()).hexdigest(),
            },
        }))
        devkit = self.base / "devkitpro"
        (devkit / "wut/share").mkdir(parents=True)
        (devkit / "wut/share/wut_rules").write_text("# synthetic test only\n")
        bash = self.base / "bash"
        executable(bash, bash_body)
        return Toolchain(
            gekko2_root=ROOT,
            analyzer=analyzer,
            recompiler=recompiler,
            devkitpro=devkit,
            bash=bash,
            manifest=manifest,
        )

    def test_manifest_rejects_changed_executable(self):
        tools = self._tools("#!/bin/sh\nexit 0\n", "#!/bin/sh\nexit 0\n", "#!/bin/sh\nexit 0\n")
        tools.analyzer.write_text("#!/bin/sh\nexit 1\n")
        with self.assertRaises(ToolError):
            tools.require_recompilers()

    def test_full_orchestration_with_fake_tool_boundaries(self):
        analyzer_body = """#!/usr/bin/env python3
import pathlib, sys
pathlib.Path(sys.argv[2]).write_text('[general]\\ninput = "placeholder"\\noutput = "out"\\nsingle_file_output = true\\npatch_syscalls = false\\npatch_cop0 = false\\npatch_cache = false\\n')
"""
        fixture = str(ROOT / "tests/fixtures/ps2recomp_a11/ps2_recompiled_functions.cpp")
        recompiler_body = f"""#!/usr/bin/env python3
import pathlib, shutil, sys, tomllib
with open(sys.argv[1], 'rb') as f: config = tomllib.load(f)
out = pathlib.Path(config['general']['output'])
out.mkdir(parents=True, exist_ok=True)
shutil.copy2({fixture!r}, out / 'ps2_recompiled_functions.cpp')
header = '#pragma once\\n#include <cstdint>\\nstruct R5900Context;\\nclass PS2Runtime;\\n'
header += 'void a11_int_leaf_0x100000(uint8_t* rdram, R5900Context* ctx, PS2Runtime *runtime);\\n'
header += 'void a11_zero_dest_0x100018(uint8_t* rdram, R5900Context* ctx, PS2Runtime *runtime);\\n'
(out / 'ps2_recompiled_functions.h').write_text(header)
(out / 'ps2_recompiled_stubs.h').write_text('#pragma once\\n')
"""
        rpx = repr(fake_rpx())
        bash_body = f"""#!/usr/bin/env python3
import pathlib, sys
private = pathlib.Path(sys.argv[-1])
target = private / 'gekko2-wiiu-private-aot'
target.with_suffix('.rpx').write_bytes({rpx})
target.with_suffix('.elf').write_bytes({rpx})
target.with_suffix('.wuhb').write_bytes(b'WUHB' + bytes(60))
"""
        tools = self._tools(analyzer_body, recompiler_body, bash_body)
        image = self.base / "synthetic.iso"
        make_iso(image, fixture_elf.build())
        pipeline = ConverterPipeline(
            ConversionOptions(image, self.base / "out", tools, keep_intermediates=False)
        )
        report = pipeline.run()
        self.assertEqual(report["status"], "built_unverified", report.get("error"))
        self.assertFalse(report["cemu_execution_verified"])
        self.assertFalse(report["wiiu_execution_verified"])
        self.assertEqual(report["coverage"]["functions_lowered"], 2)
        export = pipeline.job_dir / "export"
        self.assertTrue((export / "cemu/Gekko2-Converted.rpx").is_file())
        self.assertTrue((export / "wiiu/apps/Gekko2-Converted/Gekko2-Converted.wuhb").is_file())
        self.assertFalse((pipeline.job_dir / "work").exists())
        self.assertEqual((export / "sdcard/wiiu/gekko2/autostart_disc.txt").read_text(), "game.iso\n")
        self.assertEqual(
            hashlib.sha256((export / "sdcard/wiiu/gekko2/games/game.iso").read_bytes()).hexdigest(),
            report["input"]["sha256"],
        )

    def test_invalid_optional_bios_blocks_before_job_creation(self):
        image = self.base / "synthetic.iso"
        make_iso(image, fixture_elf.build())
        bios = self.base / "bios.bin"
        bios.write_bytes(b"not a BIOS")
        pipeline = ConverterPipeline(
            ConversionOptions(image, self.base / "out", Toolchain(gekko2_root=ROOT), bios=bios)
        )
        report = pipeline.run()
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["error"]["code"], "BIOS_INVALID")
        self.assertIsNone(pipeline.job_dir)


if __name__ == "__main__":
    unittest.main()
