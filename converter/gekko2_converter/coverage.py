"""Fail-closed PS2Recomp generated-source coverage and Gekko2 AOT lowering."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import sys


class CoverageError(ValueError):
    def __init__(self, message: str, report: dict):
        super().__init__(message)
        self.report = report


def _load_strict_parser(gekko2_root: Path):
    path = gekko2_root / "tools" / "ps2recomp_strict_parser.py"
    if not path.is_file():
        raise CoverageError(f"strict parser is missing: {path}", {})
    name = "gekko2_private_ps2recomp_strict_parser"
    spec = importlib.util.spec_from_file_location(name, path)
    if not spec or not spec.loader:
        raise CoverageError("could not load the strict parser", {})
    module = importlib.util.module_from_spec(spec)
    previous = sys.modules.get(name)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        if previous is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous
        raise
    return module


DECLARATION = re.compile(
    r"^void\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*uint8_t\s*\*\s*rdram\s*,",
    re.MULTILINE,
)
DEFINITION = re.compile(
    r"^void\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*uint8_t\s*\*\s*rdram\s*,"
    r"\s*R5900Context\s*\*\s*ctx\s*,\s*PS2Runtime\s*\*\s*runtime\s*\)\s*\{",
    re.MULTILINE,
)


def _names_in_header(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    return set(DECLARATION.findall(path.read_text(encoding="utf-8")))


def _generated_functions(output: Path) -> tuple[dict[str, Path], dict[str, str]]:
    functions: dict[str, Path] = {}
    sources: dict[str, str] = {}
    ignored = {"register_functions.cpp"}
    for path in sorted(output.rglob("*.cpp")):
        if path.name in ignored:
            continue
        text = path.read_text(encoding="utf-8")
        for name in DEFINITION.findall(text):
            if name in functions:
                raise CoverageError(f"generated function {name} is defined more than once", {})
            functions[name] = path
            sources[name] = text
    return functions, sources


def lower_generated_source(
    gekko2_root: Path,
    generated_output: Path,
    elf_path: Path,
    private_output: Path,
) -> dict:
    """Lower every generated function or write no private AOT build at all.

    Full generated-source coverage is a necessary gate, not proof of complete
    game discovery or elimination of runtime hardware emulation.
    """
    parser = _load_strict_parser(Path(gekko2_root))
    generated_output = Path(generated_output)
    private_output = Path(private_output)
    report: dict = {
        "schema": 1,
        "status": "blocked",
        "complete_generated_source_coverage": False,
        "standalone_game_port": False,
        "runtime_hardware_emulation_required": True,
        "cemu_execution_verified": False,
        "wiiu_execution_verified": False,
        "functions_discovered": 0,
        "functions_lowered": 0,
        "instructions_lowered": 0,
        "failures": [],
        "unbridged_runtime_stubs": [],
    }
    try:
        functions, sources = _generated_functions(generated_output)
        declared = _names_in_header(generated_output / "ps2_recompiled_functions.h")
        stubs = sorted(_names_in_header(generated_output / "ps2_recompiled_stubs.h"))
        report["functions_discovered"] = len(functions)
        report["functions_declared"] = len(declared)
        report["unbridged_runtime_stubs"] = stubs
        if not functions:
            raise CoverageError("PS2Recomp generated no recompiled functions", report)
        for name in sorted(declared - functions.keys()):
            report["failures"].append(
                {"function": name, "stage": "inventory", "reason": "declared_but_not_defined"}
            )
        for name in sorted(functions.keys() - declared):
            report["failures"].append(
                {"function": name, "stage": "inventory", "reason": "defined_but_not_declared"}
            )
        if stubs:
            for name in stubs:
                report["failures"].append(
                    {"function": name, "stage": "runtime", "reason": "upstream_stub_has_no_gekko2_bridge"}
                )
        parsed = {}
        for name, path in functions.items():
            try:
                parsed[name] = parser.parse_function(sources[name], name)
            except (parser.ParseError, OSError, UnicodeError) as error:
                report["failures"].append(
                    {
                        "function": name,
                        "source": str(path.relative_to(generated_output)),
                        "stage": "strict_parse",
                        "reason": str(error),
                    }
                )
        # Avoid rereading a large private ELF for every function when parsing has
        # already proved that the package cannot pass the full-coverage gate.
        if not report["failures"]:
            bound = []
            for name, result in parsed.items():
                try:
                    bound.append(parser.bind_to_elf(result, elf_path))
                except (parser.ParseError, OSError, UnicodeError) as error:
                    report["failures"].append(
                        {"function": name, "stage": "elf_binding", "reason": str(error)}
                    )
            if not report["failures"]:
                lowering = parser.write_private_build(bound, private_output)
                report["functions_lowered"] = len(bound)
                report["instructions_lowered"] = sum(len(item["words"]) for item in bound)
                report["lowering"] = {
                    "parser_version": lowering["parser_version"],
                    "upstream_commit": lowering["upstream_commit"],
                    "aot_sha256": lowering["aot_sha256"],
                }
        if report["failures"]:
            report["failure_counts"] = {
                stage: sum(1 for item in report["failures"] if item["stage"] == stage)
                for stage in sorted({item["stage"] for item in report["failures"]})
            }
            raise CoverageError(
                f"coverage gate blocked {len(report['failures'])} function/runtime issue(s)",
                report,
            )
        report["status"] = "complete"
        report["complete_generated_source_coverage"] = True
        return report
    finally:
        destination = private_output.parent / "coverage-report.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
