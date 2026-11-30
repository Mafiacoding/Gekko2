# Wii U Interpreter-Fastruns: Zugangs- und Heißpfad-Optimierungen (Runde 1)

**Branch:** `perf/wiiu-speed-20261130`. **Nur `GEKKO2_WIIU`-Interpreter-Pfad** (Wii-/JIT-Code
unverändert außer einem Zähler-Inkrement im gemeinsamen Interleave-Accounting, siehe unten).
Kein neuer Geschwindigkeits-Anspruch für Cemu/Wii U — das vermessen der Besitzer.

## Ausgangslage

gprof des nativen Host-Builds (`-O1`, synthetischer RAM-Loop, Fast-Run 99 % Deckung):
`ee_core_step_n` 47 % Eigenzeit, `ee_iw_exec` 15 %, `iop_*`-Pipeline zusammen ~15 %,
dazu pro Zugang ~7 externe State-Calls (`dma_get_state` 84 M, `vu1_get_state` 56 M,
`gif_get_state` 28 M, `sif_ee_tick_pending` 28 M Aufrufe je 15 s Lauf).

## Änderungen (alle `source/core/ee/ee_core.c`, Wii-U-Teil)

1. **Special-PC-Bitmap:** `ee_iw_special_pc` prüfte pro Instruktion eine Kette aus
   ~12 Vergleichen (inkl. zweier 64/128-Wort-Ranges). Jetzt 4096-Bit-Bitmap über
   `(pc>>2)&4095` mit fauler Initialisierung aus denselben Konstanten; Kette nur
   noch bei Bitmap-Treffer (inkl. Kollisionen) — keine Semantikänderung.
2. **State-Pointer-Caching in `ee_iw_admit`:** `vu1_get_state()` 2×→1×, `dma_get_state()`
   3×→1×, `gif_get_state()` 1×; Felder werden weiterhin bei jeder Zugangsprüfung neu gelesen.
3. **Fetch-Page-Seeding:** Der Pre-Check von `ee_iw_run` liefert `p0`/`avail` bereits;
   die Run-Schleife seedt daraus ihre Page-Variablen statt `ee_core_block_pointer`
   ein zweites Mal aufzurufen (identische Room-Berechnung).
4. **Zertifizierte Wiederzulassung (carry-forward):** `ee_iw_run(st,budget,&cert)` trägt
   die zertifizierte ereignisfreie Fensterrestweite innerhalb eines `ee_core_step_n`-Aufrufs.
   Begründung: alle Zugangswächter sind linear in der zurückgelegten Instruktionszahl
   (Count, Display-Phase, Timer-Batch-Uhr), also bleibt das Restfenster ereignisfrei.
   Der Aufrufer verwirft die Zertifizierung an jeder Interleave-Grenze:
   `ee_interleave_activity` (neuer Zähler, wird inkrementiert wo `ee_core_interleave_account`
   geräteverändernde Arbeit läuft: Interleave-Callback bzw. `ee_core_event_sync` inkl.
   Urgent-Pfad) wird um `ee_core_interleave_account(w)` herum verglichen; zusätzlich wird
   das Zertifikat auf die aktuelle Quanten-Obergrenze gekappt (Urgent-Clamps).
   Im Default-8-Slot-Modus feuert die Grenze pro Run → dort neutral; wirksam wird es bei
   größeren Quanten (EE-Services-/Event-Scheduler-Fenster).

## Messung (Host x86-64, `-O1`, synthetischer BIOS-RAM-Loop, deterministiches A/B)

| Modus | vorher | nachher |
|---|---|---|
| Fast-Run, 8-Slot-Scheduler | 31,6 M ips | 31,7–32,8 M ips (±2 % Rauschen) |
| Fast-Run, Event-Scheduler | (Basis 12.33) | 46,5 M ips |
| Scalar (unverändert erwartet) | 14,9 M ips | 15,7 M ips |

Ablationsversuche: komplett weggelassene Zugangsprüfung ≈ 0 % → die Wächter selbst sind
nicht der Flaschenhals; Inline-Dispatch der ALU-Ops im Run-Loop machte es ~4 % schlechter
(Registerdruck) und wurde verworfen. Verbleibende Kosten liegen im fixen Run-/Publish-/
Interleave-Gerüst, das durch die 8-Instruktions-Quanten des Default-Schedulers begrenzt ist.

**Korrektheitsbeweis dieser Änderungen:** deterministischer A/B-Test mit exakt
64.000.000 Instruktionen: Fast-Run ≡ Scalar-Modus ≡ Baseline-Fingerabdruck
(r1..r9, PC) in beiden Scheduler-Modi; `iw_cover=99 %`.

## Weitere Änderungen

- `wiiu/app/host_gx2_stubs.c` (neu): Host-Stubs für `gekko2_wiiu_g2trace`, `gekko2_wiiu_rb_check`,
  `gekko2_wiiu_rb_stats`, `gekko2_gx2_gs_target_info`, `gekko2_wiiu_exiting` — `g2_app.c` auf
  `main` referenziert sie unbedingt, `host_smoke.sh` linkte seitdem nicht mehr.
  Leer bei `GEKKO2_WIIU_GX2`, darher im Wii-U-Wildcard sicher.
- `wiiu/tools/host_smoke.sh`: baut die Stubs mit.

## Teststände

- 10 EE-/Interleave-/Zugangs-nahe Host-Tests (siehe Commit-Nachricht für die tatsächliche
  Ausgabe). Aufruf-Rezept wie in der CI (`.github/workflows/ps2recomp-bridge-host-test.yml`):
  `GEKKO2_TEST_EXTRA_CFLAGS="-Ithird_party/libchdr/include
  -Ithird_party/libchdr/deps/lzma-25.01/src -Ithird_party/libchdr/deps/miniz-3.1.1
  -Ithird_party/libchdr/deps/zstd-1.5.7 -Ithird_party/wiidrc
  -ffunction-sections -fdata-sections -Wl,--gc-sections" sh tests/run_test.sh <name>`
  (`--gc-sections` lässt ungenutzte chd_reader-Pfade weg — sonst fehlen libchdr-Symbole).
- `wiiu/tools/host_smoke.sh` läuft wieder (war auf `main` durch unbedingte GX2-Referenzen
  in `g2_app.c` kaputt; Host-Stubs in `wiiu/app/host_gx2_stubs.c` reparieren das).
- `make` (Interpreter-RPX) und `make JIT=1` bauen mit devkitPPC r51/GCC 16.2.0.
- Vollständige 392-Test-Suite: als PR-Workflow-Gate vorgesehen (lokal nicht seriell
  durchlaufen).

## Offen / nächste Runden

- IOP-Pipeline (`iop_prepare/step/execute_prepared/retire/check_hw_interrupt` pro IOP-
  Instruktion, ~15 % Gesamtzeit) — eigenständiger Batch, alle Builds betroffen.
- Skalarer Pfad: always-on Probes (R832-PC-Kette, R1176-Sampling) pro Instruktion —
  betrifft alle Builds, separat begründen/vermessen.
- `ee_iw_exec`-Memory-Pfad (`ee_jit_block_memory_width`-Doppelaufruf, Store-Notify-Kette)
  gating, sobald ein eigener Profilerlauf es rechtfertigt.
- Keine Cemu-/Real-Wii-U-Messung durch den Autor — Besitzer-Prüfung mit `session.log`
  (ips/vb-s) erforderlich, bevor irgendein Speed-Claim nach außen geht.
