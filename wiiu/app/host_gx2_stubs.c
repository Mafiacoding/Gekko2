/* GPL-3.0-or-later. Host-build stubs for the GX2/trace symbols g2_app.c references unconditionally.
 * The real definitions live in wiiu/gx2/src/gx2_gs.c and source/hw/gif_gx2.inc, which are only compiled
 * into the Wii U build (GEKKO2_WIIU_GX2, needs wut). The host smoke (host_smoke.sh) builds g2_app.c
 * without GX2, so these stand-ins keep that test linkable. This file compiles empty when GX2 is on,
 * so it can stay in the app/ wildcard without duplicating symbols in the Wii U build. */
#if !defined(GEKKO2_WIIU_GX2)
#include <stdint.h>
volatile int gekko2_wiiu_exiting;
char gekko2_wiiu_g2trace[65536];
int gekko2_wiiu_g2trace_on;
int gekko2_wiiu_rb_check;
uint64_t gekko2_wiiu_rb_stats[2];
uint32_t gekko2_gx2_gs_target_info(unsigned i) { (void)i; return 0; }
#endif
