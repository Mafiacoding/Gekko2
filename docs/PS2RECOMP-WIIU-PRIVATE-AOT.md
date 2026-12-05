# PS2Recomp → Gekko2 Wii U: private AOT build

Status: **build integration for the existing A11–A19 subset; not a whole-game converter**.
The Wii U app already executes the portable Gekko2 core. This path compiles validated,
ELF-bound PS2Recomp functions into an Espresso RPX/WUHB at build time. It does not execute
upstream `R5900Context` C++, generate code at runtime, or replace emulation of the IOP, VU,
DMA, GS and other PS2 hardware.

## Privacy and input boundary

Use only your own legally obtained ELF and generated source. Keep them and every generated
AOT include outside the checkout. Do not commit or publish game ELFs, ISO/CHD images, BIOS
files, generated game code, memory cards, private logs or the resulting per-game packages.
The output directory must be new and outside the repository; the parser and build script
reject an in-checkout destination.

## Build

Generate the private includes with the strict parser. Repeat `--function` for every exact
function name you intentionally lower; this is not an automatic whole-ELF batch command.

```sh
python3 tools/ps2recomp_strict_parser.py \
  --source /private/ps2recomp/generated.cpp \
  --function example_0x00100000 \
  --elf /private/game.elf \
  --output-dir /private/gekko2-wiiu-aot
```

Build with devkitPPC and the devkitPro `wiiu-dev` group (wut, elf2rpl and wuhbtool):

```sh
export DEVKITPRO=/opt/devkitpro
export DEVKITPPC="$DEVKITPRO/devkitPPC"
bash tools/build_wiiu_private_aot.sh /private/gekko2-wiiu-aot
```

The script copies the public source to a temporary directory, overlays only the two private
generated includes, builds with `JIT=0` and `-DGEKKO2_EE_AOT`, and writes these private files:

- `gekko2-wiiu-private-aot.rpx`
- `gekko2-wiiu-private-aot.wuhb`
- `gekko2-wiiu-private-aot.elf`
- `wiiu-aot-build.log`

Install the WUHB as its own test app, for example
`sd:/wiiu/apps/gekko2-aot/gekko2-wiiu-private-aot.wuhb`. Supply your own BIOS and disc using
the normal Wii U paths documented in `wiiu/RELEASE-NOTES-0.1.0-alpha.md`.

## Runtime admission and evidence

The ordinary non-JIT Wii U app clears the EE native-block option because it cannot execute
runtime-generated code. A dedicated `GEKKO2_EE_AOT` build instead enables only the shared
AOT admission bits, disables the actual EE/VU/IOP JIT paths and turns interpreted fast-runs
off so they cannot preempt AOT. Every unsupported PC or failed guard still uses the scalar
interpreter. Existing live-source, memory, exception, retirement and scheduler checks remain
in the shared AOT implementation.

Enable the verbose log before testing. Evidence in `session.log`:

- the header says `build=ps2recomp-aot`;
- startup reports `EE AOT on: <N> ELF-bound blocks; interpreter fallback active`;
- periodic `# aot` lines report `blocks=`, `retired=` and `ee_instr=`.

`retired=0` means no compiled block retired. A nonzero counter alone does not prove correct
graphics, game progression or a speed improvement. Compare the same input against the normal
interpreter build and report Cemu and physical Wii U results separately.

## Supported subset and limits

The current strict parser/lowering work (A11–A19) covers selected scalar integer ALU
operations, byte/halfword/word loads and stores, conditional branches, direct calls and
jumps, and a terminal `jr $ra`, with their audited delay-slot forms. Unsupported syntax is
rejected fail-closed. Indirect jumps/calls other than the final return, branch-likely forms,
whole-disc automatic discovery, VU/GS native conversion and general PS2Recomp runtime ABI
execution remain open.

This milestone makes the existing validated subset buildable and observable on Wii U. It
must not be described as an ISO-to-WUHB converter, a complete PS2Recomp integration, or proof
that a commercial game runs natively without emulation.
