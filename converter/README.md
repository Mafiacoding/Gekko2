# Gekko2 Wii U Converter (Windows, experimental)

A native Windows GUI and command pipeline for private PS2 `.iso` / `.chd` inputs. It extracts the disc-declared boot ELF, runs the **pinned upstream PS2Recomp analyzer/recompiler**, validates and lowers every generated function through Gekko2's strict ELF-bound bridge, and only then invokes the real devkitPPC/wut build for `.rpx` and `.wuhb`.

**This is not an emulation-free retail-game converter.** Full generated-source coverage is only one gate. Gekko2 still owns and emulates the IOP, VU, GS, DMA, scheduler, memory and other PS2 hardware. A successful cross-build is not evidence that Cemu or a Wii U runs the game, and no FPS/playability claim is made. Most retail games are expected to stop at the coverage gate until the bridge grows beyond its current subset.

## Privacy

Jobs, generated C++, extracted ELFs, AOT includes, tool logs and packages stay in the local output folder. Never commit or upload disc images, BIOS files, generated game code, private AOT profiles/traces or private logs. Tests use synthetic, legally distributable data only.

## Requirements

- 64-bit Windows 10/11.
- Python 3.11+ with `tkinter` when running from source (`python.org` installer).
- CMake, Git and a C++20 compiler for the one-time PS2Recomp tool build.
- devkitPro with `wiiu-dev`, including devkitPPC, wut, `elf2rpl` and `wuhbtool`.
- MAME's `chdman.exe` for CHD input (not needed for ISO).
- For stripped/retail ELFs: Ghidra and upstream `ExportPS2Functions.java`, producing TOML plus CSV. The analyzer's heuristic JAL scan is deliberately rejected as full-game discovery.
- Optional: your own 4 MiB PS2 BIOS dump. It is never downloaded or supplied.

## One-time setup

From a PowerShell window in this directory:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\setup_windows.ps1
```

The script downloads `ran-j/PS2Recomp` at exactly `e5636981a1c9de368f6b71e819c3dc188dfedbf4`, builds `ps2_analyzer.exe` and `ps2_recomp.exe`, and writes a manifest with their paths and SHA-256 hashes. The converter refuses unmanifested tools, another upstream commit, changed executables or paths outside the install prefix.

Install devkitPro's Wii U group separately, normally through devkitPro pacman:

```sh
pacman -S wiiu-dev
```

## Run the GUI

```bat
run_windows.bat
```

1. **Convert** tab: select the ISO/CHD and an output folder.
2. For a stripped ELF, select the Ghidra-generated TOML. Its CSV path is resolved relative to that TOML and then made absolute in the private job config.
3. Optionally select your own BIOS. Without it, add `ps2bios.bin` to the exported SD layout before running.
4. **Toolchain** tab: auto-detect or verify all paths. The Gekko2 source folder must contain `tools/build_wiiu_private_aot.sh` and the normal Wii U sources.
5. Use **Inspect disc** to validate only the image, `SYSTEM.CNF` and boot ELF. Use **Convert and build** for the complete fail-closed pipeline.
6. Read **Logs and coverage** when conversion stops. Cancelling terminates the active external tool process/tree; it does not produce an export.

## Build a single Windows EXE

```bat
py -3.11 -m pip install pyinstaller
build_windows.bat
```

Output: `dist/Gekko2WiiUConverter.exe`. The EXE is only the frontend. It still needs the Gekko2 source tree, pinned PS2Recomp tools, devkitPro/wut and (for CHD) `chdman` configured in its Toolchain tab.

## Pipeline gates

1. **Input:** existing `.iso` or `.chd`; source SHA-256 recorded.
2. **CHD:** `chdman extractraw` to a private raw image.
3. **Disc:** bounded ISO9660 reader supporting 2048-byte sectors and common raw CD layouts; exactly one `SYSTEM.CNF`, safe `BOOT2`/`BOOT` path, and a 52-byte..32-MiB boot ELF.
4. **ELF:** little-endian ELF32 MIPS `ET_EXEC`, executable `PT_LOAD` backing and entry-point validation. Stripped input requires Ghidra TOML/CSV.
5. **Analyze/recompile:** real pinned `ps2_analyzer` (symbol-rich input only) and `ps2_recomp`, never a source-code simulator.
6. **Coverage:** every generated definition must match its declaration; runtime stubs without a Gekko2 bridge reject; every function must pass the strict parser, 32-word block rules, generated-text reconstruction, ELF-word/symbol binding and AOT lowering. No partial export is labelled complete.
7. **Build:** real `build_wiiu_private_aot.sh` in a scratch source copy, `JIT=0`, `GEKKO2_EE_AOT`, wut RPX/WUHB generation. RPX must be ELF32 big-endian PowerPC and WUHB must have a valid container signature.
8. **Package:** copied disc hash must still equal the source hash. Export is staged as `export.incomplete` and renamed only after all artifacts and reports exist.

## Output layout

Each run creates `Gekko2-Conversion-<timestamp>/`. On failure, its `conversion-report.json` and private `work/` directory retain diagnostics; there is no final `export/` directory. A successful, but **run-unverified**, build creates:

```text
export/
  cemu/Gekko2-Converted.rpx
  wiiu/apps/Gekko2-Converted/Gekko2-Converted.wuhb
  sdcard/wiiu/gekko2/
    autostart_disc.txt
    games/game.iso                 # or game.chd
    bios/ps2bios.bin               # only if supplied
  conversion-report.json
  coverage-report.json
  SHA256SUMS.txt
  README.txt
```

The disc is external game data; it is **not embedded in the WUHB**. For Cemu, point its SD-card directory at `export/sdcard`, then use **File → Load** on the RPX. For Aroma, copy the exported app and the contents of `sdcard/wiiu` to the SD card. A separate Cemu/Wii U run is required before making any execution claim.

## Current blockers

- Gekko2's strict bridge supports only its documented scalar integer/memory/direct-control subset and 32-word blocks. Large functions, other MIPS instructions, unresolved shapes and upstream runtime stubs block full-coverage export.
- Generated-source coverage does not prove that Ghidra/analyzer discovered every dynamic or self-modifying code path.
- The upstream PS2Recomp C++ runtime is not executed by this bridge; validated raw words are lowered into Gekko2 AOT with interpreter ownership/fallback.
- No commercial-game success, Cemu execution, physical Wii U execution, graphics correctness or performance is asserted by this frontend.
