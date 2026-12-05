"""External tool discovery and pinned PS2Recomp provenance checks."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from . import UPSTREAM_PS2RECOMP_COMMIT


class ToolError(ValueError):
    pass


@dataclass
class Toolchain:
    gekko2_root: Path
    analyzer: Path | None = None
    recompiler: Path | None = None
    chdman: Path | None = None
    devkitpro: Path | None = None
    bash: Path | None = None
    manifest: Path | None = None

    @classmethod
    def discover(cls, root: Path | None = None) -> "Toolchain":
        source_root = Path(__file__).resolve().parents[2]
        if root is None:
            candidates = [
                Path(os.environ["GEKKO2_ROOT"]) if os.environ.get("GEKKO2_ROOT") else None,
                Path.cwd(),
                source_root,
                Path(sys.executable).parent,
            ]
            root = next(
                (candidate for candidate in candidates if candidate and (candidate / "tools/build_wiiu_private_aot.sh").is_file()),
                source_root,
            )
        root = Path(root).resolve()
        install = root / "converter" / "vendor" / "ps2recomp" / "install"
        manifest = install / "ps2recomp-toolchain.json"
        analyzer = recompiler = None
        if manifest.is_file():
            try:
                data = json.loads(manifest.read_text(encoding="utf-8-sig"))
                analyzer = install / data.get("analyzer", "bin/ps2_analyzer.exe")
                recompiler = install / data.get("recompiler", "bin/ps2_recomp.exe")
            except (OSError, ValueError, TypeError):
                analyzer = recompiler = None
        devkitpro = Path(os.environ["DEVKITPRO"]) if os.environ.get("DEVKITPRO") else None
        bash = None
        if devkitpro:
            for candidate in (
                devkitpro / "msys2/usr/bin/bash.exe",
                devkitpro / "usr/bin/bash.exe",
            ):
                if candidate.is_file():
                    bash = candidate
                    break
        return cls(
            gekko2_root=root,
            analyzer=analyzer,
            recompiler=recompiler,
            chdman=shutil.which("chdman"),
            devkitpro=devkitpro,
            bash=bash or (Path(shutil.which("bash")) if shutil.which("bash") else None),
            manifest=manifest if manifest.is_file() else None,
        )

    def require_recompilers(self) -> dict:
        if not self.analyzer or not self.analyzer.is_file():
            raise ToolError("ps2_analyzer executable is missing; run converter/setup_windows.ps1")
        if not self.recompiler or not self.recompiler.is_file():
            raise ToolError("ps2_recomp executable is missing; run converter/setup_windows.ps1")
        if not self.manifest or not self.manifest.is_file():
            raise ToolError(
                "ps2recomp-toolchain.json is missing; executable provenance cannot be verified"
            )
        try:
            data = json.loads(self.manifest.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as error:
            raise ToolError(f"invalid PS2Recomp toolchain manifest: {error}") from error
        commit = data.get("upstream_commit")
        if commit != UPSTREAM_PS2RECOMP_COMMIT:
            raise ToolError(
                "PS2Recomp commit mismatch: the strict bridge requires "
                f"{UPSTREAM_PS2RECOMP_COMMIT}, not {commit!r}"
            )
        install = self.manifest.resolve().parent
        expected = {
            "analyzer": (install / data.get("analyzer", "bin/ps2_analyzer.exe")).resolve(),
            "recompiler": (install / data.get("recompiler", "bin/ps2_recomp.exe")).resolve(),
        }
        actual = {"analyzer": self.analyzer.resolve(), "recompiler": self.recompiler.resolve()}
        for key, path in actual.items():
            if not expected[key].is_relative_to(install):
                raise ToolError(f"{key} manifest path escapes the install prefix")
            if path != expected[key]:
                raise ToolError(f"{key} path differs from the verified toolchain manifest")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            expected_hash = data.get("sha256", {}).get(key)
            if not expected_hash or digest != expected_hash:
                raise ToolError(f"{key} executable hash differs from the toolchain manifest")
        return data

    def require_chdman(self) -> Path:
        if not self.chdman or not Path(self.chdman).is_file():
            raise ToolError("chdman is required for CHD input; add MAME's chdman to the settings")
        return Path(self.chdman)

    def require_wiiu_build(self) -> tuple[Path, Path]:
        if not self.devkitpro or not self.devkitpro.is_dir():
            raise ToolError("DEVKITPRO must point to a devkitPro installation with wiiu-dev")
        if not (self.devkitpro / "wut/share/wut_rules").is_file():
            raise ToolError("wut was not found under DEVKITPRO; install the devkitPro wiiu-dev group")
        if not self.bash or not self.bash.is_file():
            raise ToolError("devkitPro/MSYS2 bash is required for the Wii U build")
        script = self.gekko2_root / "tools/build_wiiu_private_aot.sh"
        if not script.is_file():
            raise ToolError(f"Wii U private AOT build script is missing: {script}")
        return script, self.bash

    def msys_path(self, path: Path) -> str:
        path = Path(path).resolve()
        if os.name != "nt":
            return str(path)
        if not self.bash:
            raise ToolError("MSYS2 bash is not configured")
        cygpath = self.bash.parent / "cygpath.exe"
        if not cygpath.is_file():
            raise ToolError(f"cygpath.exe was not found next to {self.bash}")
        done = subprocess.run(
            [str(cygpath), "-u", str(path)],
            check=True,
            capture_output=True,
            text=True,
        )
        return done.stdout.strip()
