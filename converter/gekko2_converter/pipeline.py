"""End-to-end private ISO/CHD -> PS2Recomp -> Wii U package pipeline."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import threading
import tomllib
from typing import Callable

from .coverage import CoverageError, lower_generated_source
from .disc import DiscError, file_sha256, inspect_and_extract
from .elf import ElfError, inspect_elf
from .tools import Toolchain, ToolError


class ConversionError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class ConversionCancelled(ConversionError):
    def __init__(self):
        super().__init__("CANCELLED", "conversion cancelled by the user")


@dataclass(frozen=True)
class PipelineEvent:
    stage: str
    message: str
    percent: int
    log: bool = False


@dataclass
class ConversionOptions:
    input_image: Path
    output_root: Path
    toolchain: Toolchain
    bios: Path | None = None
    recomp_config: Path | None = None
    inspect_only: bool = False
    keep_intermediates: bool = True


@dataclass
class _Process:
    popen: subprocess.Popen
    log_file: object
    lines: list[str] = field(default_factory=list)


def _toml_string(path: Path) -> str:
    return json.dumps(str(path.resolve()).replace("\\", "/"))


def _patch_general_config(text: str, elf: Path, output: Path, ghidra: Path | None = None) -> str:
    replacements = {
        "input": _toml_string(elf),
        "output": json.dumps(str(output.resolve()).replace("\\", "/").rstrip("/") + "/"),
        "single_file_output": "true",
    }
    if ghidra is not None:
        replacements["ghidra_output"] = _toml_string(ghidra)
    lines = text.splitlines()
    in_general = False
    found_general = False
    seen = set()
    result = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_general:
                for key, value in replacements.items():
                    if key not in seen:
                        result.append(f"{key} = {value}")
                        seen.add(key)
            in_general = stripped == "[general]"
            found_general |= in_general
            result.append(line)
            continue
        if in_general and "=" in line and not stripped.startswith("#"):
            key = line.split("=", 1)[0].strip()
            if key in replacements:
                result.append(f"{key} = {replacements[key]}")
                seen.add(key)
                continue
        result.append(line)
    if in_general:
        for key, value in replacements.items():
            if key not in seen:
                result.append(f"{key} = {value}")
    if not found_general:
        raise ConversionError("CONFIG_INVALID", "PS2Recomp configuration has no [general] section")
    return "\n".join(result) + "\n"


def _read_toml(path: Path) -> dict:
    try:
        with path.open("rb") as source:
            return tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ConversionError("CONFIG_INVALID", f"cannot read PS2Recomp TOML: {error}") from error


class ConverterPipeline:
    STAGES = {
        "inspect": 10,
        "analyze": 25,
        "recompile": 45,
        "coverage": 65,
        "build": 85,
        "package": 95,
        "complete": 100,
    }

    def __init__(
        self,
        options: ConversionOptions,
        callback: Callable[[PipelineEvent], None] | None = None,
    ):
        self.options = options
        self.callback = callback or (lambda event: None)
        self.cancel_event = threading.Event()
        self._lock = threading.Lock()
        self._process: _Process | None = None
        self.job_dir: Path | None = None
        self.report: dict = {
            "schema": 1,
            "status": "pending",
            "standalone_game_port": False,
            "runtime_hardware_emulation_required": True,
            "cemu_execution_verified": False,
            "wiiu_execution_verified": False,
        }

    def cancel(self) -> None:
        self.cancel_event.set()
        with self._lock:
            process = self._process
        if process and process.popen.poll() is None:
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(process.popen.pid), "/T", "/F"],
                        capture_output=True,
                        timeout=10,
                    )
                else:
                    process.popen.terminate()
            except (OSError, subprocess.TimeoutExpired):
                pass

    def _emit(self, stage: str, message: str, log: bool = False) -> None:
        self.callback(PipelineEvent(stage, message, self.STAGES.get(stage, 0), log))

    def _checkpoint(self) -> None:
        if self.cancel_event.is_set():
            raise ConversionCancelled()

    def _write_report(self) -> None:
        if self.job_dir:
            temporary = self.job_dir / "conversion-report.tmp"
            temporary.write_text(json.dumps(self.report, indent=2) + "\n", encoding="utf-8")
            temporary.replace(self.job_dir / "conversion-report.json")

    def _run_command(self, stage: str, command: list[str], cwd: Path, env: dict | None = None) -> None:
        self._checkpoint()
        log_dir = self.job_dir / "work" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{stage}.log"
        self._emit(stage, "$ " + " ".join(f'"{part}"' if " " in part else part for part in command), True)
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        with log_path.open("w", encoding="utf-8") as log_file:
            popen = subprocess.Popen(
                [str(part) for part in command],
                cwd=str(cwd),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
            process = _Process(popen=popen, log_file=log_file)
            with self._lock:
                self._process = process
            try:
                assert popen.stdout is not None
                for line in popen.stdout:
                    line = line.rstrip("\r\n")
                    process.lines.append(line)
                    if len(process.lines) > 80:
                        process.lines.pop(0)
                    log_file.write(line + "\n")
                    log_file.flush()
                    self._emit(stage, line, True)
                    self._checkpoint()
                returncode = popen.wait()
            finally:
                if popen.stdout is not None:
                    popen.stdout.close()
                with self._lock:
                    self._process = None
        self._checkpoint()
        if returncode:
            tail = "\n".join(process.lines[-12:])
            raise ConversionError(
                f"{stage.upper()}_FAILED",
                f"external tool exited with code {returncode}. Log: {log_path}\n{tail}",
            )

    def _prepare(self) -> None:
        options = self.options
        image = Path(options.input_image)
        if not image.is_file() or image.suffix.lower() not in (".iso", ".chd"):
            raise ConversionError("INPUT_INVALID", "select an existing PS2 .iso or .chd file")
        if options.bios:
            bios = Path(options.bios)
            if not bios.is_file() or bios.stat().st_size != 4 * 1024 * 1024:
                raise ConversionError("BIOS_INVALID", "the optional PS2 BIOS must be your own 4 MiB dump")
        root = Path(options.output_root)
        root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = f"Gekko2-Conversion-{stamp}"
        self.job_dir = root / base
        suffix = 1
        while self.job_dir.exists():
            self.job_dir = root / f"{base}-{suffix}"
            suffix += 1
        (self.job_dir / "work").mkdir(parents=True)
        self.report.update(
            status="running",
            input={"file_name": image.name, "kind": image.suffix.lower()[1:], "sha256": file_sha256(image)},
            started_utc=datetime.now(timezone.utc).isoformat(),
            inspect_only=options.inspect_only,
        )
        self._write_report()

    def _inspect(self) -> tuple[Path, Path]:
        image = Path(self.options.input_image)
        work = self.job_dir / "work"
        raw = work / ("disc.raw" if image.suffix.lower() == ".chd" else "disc.iso")
        if image.suffix.lower() == ".chd":
            chdman = self.options.toolchain.require_chdman()
            self._emit("inspect", "Extracting raw CHD sectors with chdman")
            self._run_command(
                "inspect",
                [str(chdman), "extractraw", "-i", str(image.resolve()), "-o", str(raw.resolve())],
                cwd=work,
            )
        else:
            try:
                raw.hardlink_to(image.resolve())
            except OSError:
                shutil.copyfile(image, raw)
        elf = work / "game.elf"
        self._emit("inspect", "Reading SYSTEM.CNF and extracting the PS2 boot ELF")
        inspection = inspect_and_extract(raw, elf)
        info = inspect_elf(elf)
        self.report["disc"] = inspection.public_dict()
        self.report["elf"] = info.public_dict()
        self._write_report()
        self._emit(
            "inspect",
            f"Boot ELF: {inspection.boot_record}; {info.function_symbols} function symbols",
        )
        return raw, elf

    def _analyze(self, elf: Path) -> tuple[Path, Path]:
        work = self.job_dir / "work" / "ps2recomp"
        work.mkdir(parents=True, exist_ok=True)
        generated = work / "output"
        config = work / "config.toml"
        tools = self.options.toolchain
        if self.report["elf"]["stripped"] and not self.options.recomp_config:
            raise ConversionError(
                "GHIDRA_REQUIRED",
                "this stripped ELF needs a Ghidra-exported TOML/CSV function map; "
                "automatic JAL scanning is disabled by the full-coverage gate",
            )
        if self.options.recomp_config:
            source = Path(self.options.recomp_config).resolve()
            data = _read_toml(source)
            general = data.get("general", {})
            ghidra = general.get("ghidra_output", "")
            ghidra_path = None
            if self.report["elf"]["stripped"] and not ghidra:
                raise ConversionError(
                    "GHIDRA_REQUIRED",
                    "this stripped ELF needs a Ghidra-exported TOML/CSV function map; "
                    "heuristic JAL scanning is not accepted as full-game discovery",
                )
            if ghidra:
                ghidra_path = Path(ghidra)
                if not ghidra_path.is_absolute():
                    ghidra_path = source.parent / ghidra_path
                ghidra_path = ghidra_path.resolve()
                if not ghidra_path.is_file():
                    raise ConversionError("GHIDRA_MAP_MISSING", f"Ghidra CSV not found: {ghidra_path}")
            tools.require_recompilers()
            config.write_text(
                _patch_general_config(
                    source.read_text(encoding="utf-8"), elf, generated, ghidra_path
                ),
                encoding="utf-8",
            )
            self._emit("analyze", "Using the supplied Ghidra/PS2Recomp configuration")
        else:
            tools.require_recompilers()
            generated_config = work / "analyzer.toml"
            self._emit("analyze", "Analyzing symbol-rich ELF with ps2_analyzer")
            self._run_command(
                "analyze",
                [str(tools.analyzer), str(elf.resolve()), str(generated_config.resolve())],
                cwd=work,
            )
            config.write_text(
                _patch_general_config(
                    generated_config.read_text(encoding="utf-8"), elf, generated
                ),
                encoding="utf-8",
            )
            generated_config.replace(work / "analyzer.original.toml")
        return config, generated

    def _build_wiiu(self, private: Path) -> dict[str, Path]:
        tools = self.options.toolchain
        script, bash = tools.require_wiiu_build()
        env = os.environ.copy()
        if os.name == "nt":
            script_arg = tools.msys_path(script)
            private_arg = tools.msys_path(private)
            env["DEVKITPRO"] = tools.msys_path(tools.devkitpro)
            env["DEVKITPPC"] = tools.msys_path(tools.devkitpro / "devkitPPC")
            env["PATH"] = str(bash.parent) + os.pathsep + env.get("PATH", "")
            command = [str(bash), script_arg, private_arg]
        else:
            env["DEVKITPRO"] = str(tools.devkitpro.resolve())
            env["DEVKITPPC"] = str((tools.devkitpro / "devkitPPC").resolve())
            command = [str(bash), str(script.resolve()), str(private.resolve())]
        self._emit("build", "Cross-compiling the ELF-bound AOT runtime with devkitPPC/wut")
        self._run_command("build", command, cwd=tools.gekko2_root, env=env)
        target = "gekko2-wiiu-private-aot"
        artifacts = {extension: private / f"{target}.{extension}" for extension in ("elf", "rpx", "wuhb")}
        for extension, path in artifacts.items():
            if not path.is_file() or path.stat().st_size < 52:
                raise ConversionError("BUILD_ARTIFACT_MISSING", f"missing or empty {extension.upper()}: {path}")
        with artifacts["rpx"].open("rb") as source:
            header = source.read(20)
        if len(header) != 20 or header[:7] != b"\x7fELF\x01\x02\x01" or struct.unpack_from(">H", header, 18)[0] != 20:
            raise ConversionError("RPX_INVALID", "built RPX is not big-endian ELF32 PowerPC")
        with artifacts["wuhb"].open("rb") as source:
            if source.read(4) != b"WUHB":
                raise ConversionError("WUHB_INVALID", "built WUHB has an invalid container signature")
        return artifacts

    def _package(self, artifacts: dict[str, Path], coverage: dict) -> Path:
        final_export = self.job_dir / "export"
        export = self.job_dir / "export.incomplete"
        if export.exists() or final_export.exists():
            raise ConversionError("EXPORT_EXISTS", "refusing to overwrite an existing export")
        cemu = export / "cemu"
        apps = export / "wiiu" / "apps" / "Gekko2-Converted"
        games = export / "sdcard" / "wiiu" / "gekko2" / "games"
        for directory in (cemu, apps, games):
            directory.mkdir(parents=True, exist_ok=True)
        rpx = cemu / "Gekko2-Converted.rpx"
        wuhb = apps / "Gekko2-Converted.wuhb"
        shutil.copyfile(artifacts["rpx"], rpx)
        shutil.copyfile(artifacts["wuhb"], wuhb)
        source_image = Path(self.options.input_image)
        game_name = "game" + source_image.suffix.lower()
        packaged_game = games / game_name
        shutil.copyfile(source_image, packaged_game)
        (games.parent / "autostart_disc.txt").write_text(game_name + "\n", encoding="ascii")
        bios_included = False
        if self.options.bios:
            bios = Path(self.options.bios)
            bios_dir = games.parent / "bios"
            bios_dir.mkdir(exist_ok=True)
            shutil.copyfile(bios, bios_dir / "ps2bios.bin")
            bios_included = True
        hashes = {
            "rpx_sha256": file_sha256(rpx),
            "wuhb_sha256": file_sha256(wuhb),
            "game_sha256": file_sha256(packaged_game),
        }
        if hashes["game_sha256"] != self.report["input"]["sha256"]:
            raise ConversionError("INPUT_CHANGED", "the input image changed during conversion")
        (export / "SHA256SUMS.txt").write_text(
            f"{hashes['rpx_sha256']}  cemu/{rpx.name}\n"
            f"{hashes['wuhb_sha256']}  wiiu/apps/Gekko2-Converted/{wuhb.name}\n"
            f"{hashes['game_sha256']}  sdcard/wiiu/gekko2/games/{game_name}\n",
            encoding="ascii",
        )
        (export / "README.txt").write_text(
            "Gekko2 converted AOT runtime package - UNVERIFIED ON CEMU/WII U\n\n"
            "Cemu:\n"
            "1. Point Cemu's SD card directory at this package's sdcard folder.\n"
            "2. File > Load: cemu/Gekko2-Converted.rpx.\n"
            "3. If no BIOS was supplied, put your own 4 MiB PS2 BIOS at\n"
            "   sdcard/wiiu/gekko2/bios/ps2bios.bin.\n\n"
            "Wii U/Aroma:\n"
            "Copy wiiu/apps/Gekko2-Converted and the contents of sdcard/wiiu to the SD card.\n"
            "The disc remains external game data; it is not embedded in the WUHB.\n\n"
            "Important:\n"
            "The package passed generated-source coverage and a real cross-build only.\n"
            "It has not been run or proven playable. Gekko2 still emulates IOP, VU, GS,\n"
            "DMA and other PS2 hardware. Keep all private game/BIOS/generated files local.\n",
            encoding="utf-8",
        )
        self.report.update(
            status="built_unverified",
            bios_included=bios_included,
            artifacts=hashes,
            coverage={
                key: coverage[key]
                for key in (
                    "complete_generated_source_coverage",
                    "functions_discovered",
                    "functions_lowered",
                    "instructions_lowered",
                )
            },
            export_directory=str(final_export),
            finished_utc=datetime.now(timezone.utc).isoformat(),
        )
        shutil.copyfile(self.job_dir / "work" / "coverage-report.json", export / "coverage-report.json")
        self._write_report()
        shutil.copyfile(self.job_dir / "conversion-report.json", export / "conversion-report.json")
        export.replace(final_export)
        return final_export

    def run(self) -> dict:
        try:
            self._prepare()
            _, elf = self._inspect()
            if self.options.inspect_only:
                self.report.update(
                    status="inspected",
                    finished_utc=datetime.now(timezone.utc).isoformat(),
                )
                self._write_report()
                self._emit("complete", "Disc inspection complete; no conversion was requested")
                return self.report
            config, generated = self._analyze(elf)
            self._emit("recompile", "Generating C++ with the pinned ps2_recomp executable")
            self._run_command(
                "recompile",
                [str(self.options.toolchain.recompiler), str(config.resolve())],
                cwd=config.parent,
            )
            private = self.job_dir / "work" / "aot"
            self._emit("coverage", "Validating all generated functions and lowering verified words")
            coverage = lower_generated_source(
                self.options.toolchain.gekko2_root, generated, elf, private
            )
            artifacts = self._build_wiiu(private)
            export = self._package(artifacts, coverage)
            if not self.options.keep_intermediates:
                shutil.rmtree(self.job_dir / "work")
            self._emit("complete", f"Package built (not run-tested): {export}")
        except ConversionCancelled as error:
            self.report.update(
                status="cancelled",
                error={"code": error.code, "message": error.message},
                finished_utc=datetime.now(timezone.utc).isoformat(),
            )
            self._write_report()
            self._emit("complete", error.message)
        except CoverageError as error:
            self.report.update(
                status="blocked",
                error={"code": "COVERAGE_INCOMPLETE", "message": str(error)},
                coverage_report=str(self.job_dir / "work" / "coverage-report.json") if self.job_dir else None,
                finished_utc=datetime.now(timezone.utc).isoformat(),
            )
            self._write_report()
            self._emit("complete", f"Conversion blocked: {error}")
        except (ConversionError, ToolError, DiscError, ElfError, OSError, ValueError) as error:
            code = error.code if isinstance(error, ConversionError) else type(error).__name__.upper()
            self.report.update(
                status="failed",
                error={"code": code, "message": str(error)},
                finished_utc=datetime.now(timezone.utc).isoformat(),
            )
            self._write_report()
            self._emit("complete", f"Conversion failed [{code}]: {error}")
        except Exception as error:
            self.report.update(
                status="failed",
                error={"code": type(error).__name__.upper(), "message": str(error)},
                finished_utc=datetime.now(timezone.utc).isoformat(),
            )
            self._write_report()
            self._emit("complete", f"Unexpected conversion failure: {error}")
        finally:
            if self.job_dir and self.report.get("status") != "built_unverified":
                shutil.rmtree(self.job_dir / "export.incomplete", ignore_errors=True)
        return self.report
