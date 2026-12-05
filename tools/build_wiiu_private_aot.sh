#!/usr/bin/env bash
# GPL-3.0-or-later. Build a Wii U RPX/WUHB containing ELF-bound PS2Recomp AOT
# blocks from a private directory written by
#   tools/ps2recomp_strict_parser.py --source GENERATED.cpp --function NAME \
#     --elf GAME.elf --output-dir PRIVATE_DIR
# The tracked tree is never modified: sources are copied to a scratch tree, the
# private includes are dropped in there, and build products stay in PRIVATE_DIR.
#
#   DEVKITPRO=/opt/devkitpro bash tools/build_wiiu_private_aot.sh PRIVATE_DIR
set -euo pipefail
cd "$(dirname "$0")/.."
root=$(pwd -P)
: "${DEVKITPRO:?Set DEVKITPRO}"
: "${DEVKITPPC:=$DEVKITPRO/devkitPPC}"
export DEVKITPRO DEVKITPPC
export PATH="$DEVKITPRO/tools/bin:$DEVKITPPC/bin:$PATH"

usage() {
  echo "usage: $0 PRIVATE_DIR (from ps2recomp_strict_parser.py --output-dir)" >&2
  exit 2
}
[[ $# == 1 ]] || usage
[[ -f $1/ee_aot_generated.inc && -f $1/core/ee/ee_aot_complex_generated.inc ]] || usage
[[ -f $DEVKITPRO/wut/share/wut_rules ]] || {
  echo "Wii U SDK (wut) not found under $DEVKITPRO; install the devkitPro wiiu-dev group." >&2
  exit 1
}
private=$(cd -- "$1" && pwd -P)
if [[ $private == "$root" || $private == "$root/"* ]]; then
  echo "private directory must be outside the checkout" >&2
  exit 1
fi

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
cp -a Makefile include source third_party tools arm wiiu "$scratch"/
cp -- "$private/ee_aot_generated.inc" "$scratch/source/core/recompiler/ee_aot_generated.inc"
cp -- "$private/core/ee/ee_aot_complex_generated.inc" "$scratch/source/core/ee/ee_aot_complex_generated.inc"
cd "$scratch"

target=gekko2-wiiu-private-aot
common=(-C wiiu JIT=0 BUILD=build-private-aot "TARGET=$target" "EXTRA_CFLAGS=-DGEKKO2_EE_AOT")
# AOT is compiled into the RPX. JIT=0 is intentional: there is no runtime code
# generation, and g2_app.c enables only the shared AOT admission path.
make -j"${JOBS:-$(nproc)}" "${common[@]}" >make.log 2>&1 || { tail -40 make.log >&2; exit 1; }
make "${common[@]}" wuhb >>make.log 2>&1 || { tail -40 make.log >&2; exit 1; }
for ext in elf rpx wuhb; do
  [[ -s wiiu/$target.$ext ]] || { echo "missing Wii U build product: wiiu/$target.$ext" >&2; exit 1; }
  install -m 600 "wiiu/$target.$ext" "$private/$target.$ext"
done
install -m 600 make.log "$private/wiiu-aot-build.log"
sha256sum "$private/$target.elf" "$private/$target.rpx" "$private/$target.wuhb"
echo "Private Wii U AOT build written to $private"
echo "Only the parser-supported functions are native; all other code uses the Gekko2 interpreter."
