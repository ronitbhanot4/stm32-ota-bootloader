# OTA Bootloader — Project Tracker & Engineering Notebook

**Secure STM32 firmware updates** · **Team:** Ismail Ahmed & Ronit Bhanot · **Last updated:** 2026-12-05

> Living team doc. Tracks milestones, progress commits, bugs, failure-test evidence, known debt, and core concepts worth bringing to an interview.

---

## Project at a glance

An STM32 that can receive new firmware, reject damaged or fake images, trial-boot the new version under a watchdog, and automatically roll back to the last confirmed working version if the trial fails. Built following six milestones: wired updates first, then rollback, then signatures, then Wi-Fi.

| Piece | Choice | Why |
|---|---|---|
| MCU board | NUCLEO-F411RE | 512 KB flash, built-in ST-LINK programmer + USB serial, same board as the IMU Logger |
| Wi-Fi radio | Seeed XIAO ESP32-C3 | Small, cheap, already owned; only added after rollback works |
| Board-to-radio link | USART1 (PA9 TX / PA10 RX) at 115200 baud | Simple 2-wire serial; ST-LINK serial (USART2) stays free for logs |
| Integrity check | CRC-32 (IEEE 802.3 / `zlib.crc32`) | Catches accidental corruption (flipped bit, dropped byte) |
| Authenticity check | Digital signature (Ed25519, tested library) | Proves the image came from us; never write custom crypto |
| Safety net | Watchdog + automatic rollback | A new app that hangs gets reset and replaced by the last good slot |
| Toolchain | STM32CubeIDE (HAL), Arduino IDE (ESP32), Python 3 (host tools & update server) | Free, fast bring-up with HAL; Python stdlib HTTP server directly reuses `tools/package.py` & `tools/signing.py` |
| Version control | GitHub, one clear commit per milestone | Rule: don't start the next milestone until the current one is verified and committed |

**Ownership:**
- **Ronit** leads the device side (bootloader, flash driver, UART receiver, metadata/watchdog).
- **Ismail** leads the host & server side (Python packager and UART sender, Python HTTP range update server, ESP32 download client & protocol).
- **Both** build, review, and test every milestone together so either teammate can explain the entire system end-to-end.

### Why a bootloader at all
Without a bootloader, the only way to change firmware is plugging in a debugger. A bootloader is a small program that always runs first after reset and decides which app to start — letting a device in the field update itself and recover automatically when an update goes wrong.

### Why wired first, Wi-Fi last
Wi-Fi adds a second chip, a network, and a server — three extra places for bugs to hide. Proving updates and rollback over a plain USB serial cable first means that when Wi-Fi breaks in M6, we already know the bootloader isn't the problem.

---

## Flash map

Flash is split into non-overlapping regions. The STM32F4 can only erase a whole sector at a time, so every region starts on a sector boundary — erasing Slot B can never touch the bootloader or Slot A.

| Region | Start address | Size | Flash sectors | Holds |
|---|---|---|---|---|
| Bootloader | `0x08000000` | 32 KB | 0–1 (16 KB × 2) | Runs first after reset; never updated |
| Metadata | `0x08008000` | 32 KB | 2–3 (16 KB × 2) | Active slot, pending/trial state, attempts, version, CRC (dual power-safe records) |
| Slot A | `0x08010000` | 192 KB | 4–5 (64 KB + 128 KB) | Current or fallback app |
| Slot B | `0x08040000` | 256 KB | 6–7 (128 KB × 2) | New or fallback app |

**Hard limit:** every app binary must be at most **196,608 bytes (192 KB)** — the size of the smaller slot — so any image can fit in either Slot A or Slot B. Enforced in both the app linker scripts (`LENGTH = 192K`) and [`tools/package.py`](../tools/package.py).

---

## Milestones and progress

**Rule:** don't start the next milestone until the current checkpoint works repeatedly on hardware and is committed.

| # | Milestone | Done when (checkpoint) | Target week | Status |
|---|---|---|---|---|
| 1 | Set up and prove the board | LED blinks and `"APP A"` prints once a second; both CubeIDE projects exist | Wk 1 (15–21 Oct) | **Done** |
| 2 | Place and jump to an app | Bootloader prints, then jumps to Slot A; breakpoints work in both projects | Wk 2 (22–28 Oct) | **Done** |
| 3 | Receive and program a second image | App B arrives over UART, lands in Slot B, read-back CRC matches (not booted yet) | Wk 3 (29 Oct–4 Nov) | **Done** |
| 4 | Metadata + safe trial boot | Good image becomes active; a broken one rolls back on its own | Wk 4–5 (5–18 Nov) | **Done** (`f5b7e20`) |
| 5 | Authenticity (signatures) | Signed image installs; a 1-byte change or wrong key is rejected | Wk 6 (19–25 Nov) | **Done** (`b628125`) |
| 6 | Wi-Fi + server | Signed image downloads over Wi-Fi, trial-boots, confirms, reports status | Wk 7–8 (26 Nov–9 Dec) | **Done on Ronit's hardware** (`60a7b5e`; evidence in this commit) |
| — | Failure tests + cleanup | Evidence recorded for every required test below | Wk 9 (10–16 Dec) | **Not started** |
| — | Final demo + README | Someone else can reproduce the demo from the README | Wk 10 (17–23 Dec) | **Not started** |

> **Schedule risk:** Weeks 8–10 land on December exams. As of **22 Nov (Week 6)**, M1–M3 are done and M4 is ~1 week behind schedule. If the gap grows, push Wi-Fi (M6) to January — **M1–M5 alone is already a complete, defensible project**.

---

## Status and next steps

**Current snapshot (27 Nov 2026):** M1–M3 remain complete. Ronit verified the M4 device checkpoint: healthy App B confirms itself; a hanging App B exhausts trial attempts and rolls back automatically to confirmed App A. A simulated torn metadata record is rejected in favor of the older valid copy. Normal App A startup was verified after removing temporary inspection code. Bootloader Debug, App Debug, and App SlotB builds pass with portable shared-folder links. M4 commit/push and partner reproduction remain pending. Physical power-cut tests have not been performed.

**M4 scope:** A → B updates and B → A rollback first, three trial attempts, manual reset after update, shared metadata/CRC code. The receiver preserves confirmed or trial Slot B rather than overwriting it. Reverse-direction updates are not implemented.

### Checklist

- [x] **[Both]** Finish Milestone 1: print `"APP A"` once a second over USART2 (ST-LINK serial), not just the ESP32 link
- [x] **[Both]** Replace `board_test` with two real CubeIDE projects: `stm32/bootloader` and `stm32/app`
- [x] **[Both]** Confirm the board's flash is 512 KB and the sector map matches RM0383
- [x] **[Ismail]** Write [`shared/image_format.md`](../shared/image_format.md) before either side codes against it
- [x] **[Both]** Commit M1, then implement Milestone 2 (linker scripts + `jump_to_app()`)
- [x] **[Ismail]** M2 breakpoint check: breakpoints stop in both bootloader and app
- [x] **[Ronit]** Review `jump_to_app()` and [`shared/uart_protocol.md`](../shared/uart_protocol.md)
- [x] **[Ronit]** Software CRC-32 in C (`0xCBF43926` for `"123456789"`), Slot B flash driver, UART receiver, blue-button update mode
- [x] **[Both]** Real sender to real receiver over COM3, Slot B read-back CRC matches (M3 checkpoint)
- [x] **[Ismail]** Pull `f276934` and repeat the M3 hardware test on Ismail's board with [`tools/send_update.py`](../tools/send_update.py) (proves reproducibility on both setups)
- [x] **[Both]** Design and agree on metadata struct & dual-sector layout in [`shared/metadata.md`](../shared/metadata.md)
- [ ] **[Both]** Delete `stm32/board_test` (agree before removing) and remove `(DRAFT)` status from [`shared/uart_protocol.md`](../shared/uart_protocol.md)
- [x] **[Ismail]** Host metadata build/inspect tooling and tests delivered in `f575d0f`; 13 metadata tests passed. App watchdog refresh and hanging-test option supplied; Ronit built and tested the healthy and hanging Slot B images.
- [x] **[Ronit]** Device-side M4: dual-sector `boot_meta` driver (Sectors 2–3), bootloader trial-boot state machine + IWDG watchdog, and `PENDING` metadata write on `END`
- [x] **[Ronit]** App-side confirmation integrated with shared driver; healthy confirmation and hanging-app rollback verified on Ronit’s Nucleo.
- [ ] **[Ismail]** Reproduce M4 hardware checkpoint after pulling the device commit.
- [x] **[Ronit]** Commit and push the verified M4 implementation and evidence (`f5b7e20`).
- [x] **[Ismail]** M5 spec & host signing: updated `shared/image_format.md` (Option A: `FLAG_SIGNED`, `payload_sha256` at bytes 32–63, Ed25519 signature over bytes 0–63) and `shared/uart_protocol.md` (`BAD_SIGNATURE = 9`); added `tools/signing.py`, signed `package.py`, `fake_board.py`, `send_update.py`, and 14 signing tests (50 total Python tests pass).
- [x] **[Ronit]** Device-side M5: integrated Monocypher Ed25519 + BearSSL SHA-256 verification in `stm32/bootloader` and verified signed/unsigned/wrong-key/tampered updates on hardware (`b628125`).
- [ ] **[Ismail]** Reproduce M5 hardware checkpoint on Ismail's board (optional if rolling directly into M6 Wi-Fi hardware checkpoint).
- [x] **[Ismail]** M6 spec, Python server & ESP32-C3 client: wrote [`shared/ota_server_protocol.md`](../shared/ota_server_protocol.md), implemented stdlib Python HTTP Range server ([`server/ota_server.py`](../server/ota_server.py)), host HTTP-to-UART relay simulator ([`server/wifi_relay.py`](../server/wifi_relay.py)), 12 server/end-to-end tests ([`server/test_ota_server.py`](../server/test_ota_server.py)), and XIAO ESP32-C3 Wi-Fi OTA client ([`esp32/ota_client/`](../esp32/ota_client/)) compile-verified with `arduino-cli` (`esp32:esp32:XIAO_ESP32C3`).
- [x] **[Ronit]** Device-side M6: enable `USART1` (PA9 TX / PA10 RX, 115200 8N1) in `stm32/bootloader` `run_update_mode()` (keeping `USART2` for debug logs), optionally auto-reboot after `ACK END`, and optionally print confirmation line on `USART1` from `stm32/app`.
- [x] **[Both]** M6 hardware checkpoint: signed App B downloads over Wi-Fi from `server/ota_server.py` through the XIAO ESP32-C3 into STM32 Slot B, trial-boots, confirms, and reports status to `POST /status`.

---

## Progress log

Newest first. One entry per meaningful step forward, linked to its commit.

| Date | What happened | Commit | Who |
|---|---|---|---|
| 2026-12-05 | **M6 host, server & ESP32 client ready (Ismail's part):** kept the update server in Python stdlib (zero extra toolchain; directly reuses `tools/package.py` & `tools/signing.py`). Added [`shared/ota_server_protocol.md`](../shared/ota_server_protocol.md), [`server/ota_server.py`](../server/ota_server.py) (`/health`, `/manifest`, `/firmware.ota` with RFC 9110 `Range`/`206`/`416`, `POST`/`GET /status`), [`server/wifi_relay.py`](../server/wifi_relay.py), 12 tests in [`server/test_ota_server.py`](../server/test_ota_server.py) (62/62 Python tests pass), and [`esp32/ota_client/`](../esp32/ota_client/). Verified live signed v7 transfer via `ota_server.py` + `wifi_relay.py --fake` (46 UART chunks, 13 HTTP 206 ranges, 0 retries, 0.13 s) and flashed/booted `esp32/ota_client` on XIAO ESP32-C3 (`COM4`, CRC-32 self-test `0xCBF43926` passed; caught and fixed Wi-Fi retry Bug 2). | Pending | Ismail |
| 2026-12-04 | **M5 device verification complete:** integrated Monocypher 4.0.3 Ed25519 + BearSSL 0.6 SHA-256 in `stm32/bootloader` (`-Os`, 22.4 KB text). Verified signed App B v6 update, and rejected unsigned, wrong-key, altered-header, and tampered-payload images with `BAD_SIGNATURE`. | `b628125` | Ronit |
| 2026-12-03 | **M5 started (spec + host side):** finalized Option A signing layout in `shared/image_format.md` (`payload_sha256` in bytes 32–63, Ed25519 over bytes 0–63, RFC 8032 vector) and added `BAD_SIGNATURE = 9` in `shared/uart_protocol.md`. Added `tools/signing.py` (keygen, PEM I/O, C header export, RFC 8032 self-test), signed packaging/verification in `tools/package.py`, signature enforcement in `tools/fake_board.py`, `--pubkey` in `tools/send_update.py`, and 14 new unit tests in `tools/test_signing.py` (50/50 Python tests pass). | `0b2127b` | Ismail |
| 2026-11-27 | **M4 hardware checkpoint verified:** shared dual-sector metadata, pending-on-END, three-attempt trial logic, IWDG, app confirmation, and automatic rollback. Simulated torn-record recovery and clean App A restart verified; 14 C tests and all three active build configurations passed. See M4 validation evidence below. | `f5b7e20` | Ronit |
| 2026-11-22 | Metadata host tools and 13 tests delivered; app watchdog refresh and hanging-test option prepared. | `f575d0f` | Ismail |
| 2026-11-22 | **M3 verified on both boards + M4 started:** repeated M3 UART update on Ismail's board (`app_b.ota`, 8,568 bytes, CRC `0xB68CF200`, clean `ACK` on `END`). Wrote and agreed on [`shared/metadata.md`](../shared/metadata.md) (dual-sector ping-pong `BootMeta` in Sectors 2–3, trial-boot state machine, ~4 s IWDG). | `b2111d4` | Ismail |
| 2026-11-14 | **M3 done (device side):** bootloader receives App B over UART and writes it to Slot B; `END` re-reads Slot B and verifies CRC-32 against the header. Holding the blue USER button at reset enters update mode. Added `crc32.c`, `flash_slot_b.c` (erases sectors 6–7, writes 4-byte words, refuses addresses outside Slot B), `update_frame.c`, `update_image.c`, `update_session.c` (re-ACKs resent chunks without double-writing), `update_uart.c`. Matches `shared/uart_protocol.md` reason codes 1–8. | `f276934` | Ronit |
| 2026-10-24 | **Architecture decision:** M6 update server will be written in Go instead of Python (stdlib HTTP server, C-like readability). Packager and UART sender stay in Python. | — | Ismail |
| 2026-10-24 | **M2 done + M5 prep:** confirmed hardware breakpoints stop in app (`main.c:107`, `0x0801051E`) and bootloader (`main.c:139`, `0x08000646`). Updated `.gitignore` to block signing keys (`*.pem`, `*.key`, `keys/`) ahead of M5. Hit the 6-breakpoint hardware limit (Bug 1). | `18ee3f0` | Ismail |
| 2026-10-24 | **M3 host side done:** drafted [`shared/uart_protocol.md`](../shared/uart_protocol.md), implemented [`tools/send_update.py`](../tools/send_update.py), [`tools/uart_protocol.py`](../tools/uart_protocol.py), and [`tools/fake_board.py`](../tools/fake_board.py). 23 unit tests in [`tools/test_update.py`](../tools/test_update.py) pass (lost ACKs, damaged chunks, junk bytes, wrong slot, silent board, full 192 KB image). Replies name the frame type they answer. | `3a85e53`, `6da3f36` | Ismail |
| 2026-10-24 | Added `SlotB` build config in `stm32/app` with `STM32F411RETX_FLASH_B.ld` so both Slot A and Slot B binaries build from one project. | `8b2aa41` | Ismail |
| 2026-10-24 | **M3 started:** wrote [`shared/image_format.md`](../shared/image_format.md) (128-byte header with magic, version, size, CRC-32, load addr, header CRC, reserved signature slot) and [`tools/package.py`](../tools/package.py) (`pack` + `info`) with 8 unit tests in [`tools/test_package.py`](../tools/test_package.py). | `8d49fa2` | Ismail |
| 2026-10-24 | **M2 hardware jump working:** created separate `stm32/bootloader` (`0x08000000`, 32 KB) and `stm32/app` (`0x08010000`, 192 KB) CubeIDE projects. Bootloader validates SP and reset vector, disables interrupts/clocks, sets VTOR, and jumps; app prints `"APP A"`. | `19544e6` | Ismail |
| 2026-10-24 | Repeated ESP32 ↔ STM32 link test on Ismail's boards (passes). Added non-blocking 1 Hz `"APP A"` print over USART2 (`HAL_GetTick`). Observed junk bytes on XIAO while STM32 was reflashing (TX pin undriven during reset). | `c22ba27` | Ismail |
| 2026-10-20 | Two-way UART link verified: XIAO sends `'T'` every second, Nucleo toggles LED and replies `'A'`. Wiring: XIAO D6 (TX) → PA10, XIAO D7 (RX) ← PA9, shared GND. | `40b2a8e`, `5dbe781` | Ronit |
| 2026-10-15 | LED blink bring-up on NUCLEO-F411RE (`stm32/board_test`, HAL). | `95215d0` | Ronit |
| 2026-10-15 | Repo initialized with `stm32/`, `esp32/`, `tools/`, `docs/` folder layout. | `95209a9`, `322412b` | Ronit |

---

## M4 validation evidence

Verified on Ronit's NUCLEO-F411RE on 27 Nov 2026. The serial and debugger results below summarize the observed outputs.

| Check | Observed result |
|---|---|
| Healthy update | App B v4, 11,536 bytes, CRC `0x2FBBDA42`; 46 UART chunks, zero retries, 4.8 seconds. Serial: `BOOT: trial App B`, then repeated `APP B`. |
| Confirmation | Copy 1 seq 6: B TRIAL, two attempts. Copy 0 seq 7: active B, B CONFIRMED, zero attempts; A remained CONFIRMED. |
| Controlled rollback setup | Host-created seq 8 selected confirmed A and marked B replaceable. Programmed only metadata sector 3. This setup was not counted as automatic rollback. |
| Hanging update | App B v5, 8,484 bytes, CRC `0xCFD686CC`; 34 chunks, zero retries, 4.1 seconds. App skipped confirmation and watchdog refresh. |
| Automatic rollback | Serial showed trial resets, then `BOOT: rolling back to App A` and stable `APP A`. Copy 1 seq 12: B TRIAL, zero attempts. Copy 0 seq 13: active A, A CONFIRMED, B BAD, zero attempts. Sequence progression is consistent with three persisted attempts; serial excerpt captured two trial messages. |
| Simulated torn write | Programmed Copy 1 with seq 14 but final CRC word left `FFFFFFFF`. Debugger showed `recovery_copy = 0`, metadata seq 13, active A. Temporary inspection code removed afterward. No physical power cut performed. |
| Clean restart and builds | Clean bootloader flashed; reset selected confirmed App A with stable serial output. Hanging-test flag disabled. Bootloader Debug, App Debug, and App SlotB builds passed after portable links were installed. |
| Software checks | 14 C metadata tests passed. Earlier 13 Python metadata tests passed. `git diff --check` passed before documentation update. |

The watchdog uses prescaler /64 and reload 2000 (about four seconds at nominal LSI); the exact duration varies with the oscillator. Metadata writes precede trial jumps and final update ACKs. Shared links use `PARENT-2-PROJECT_LOC/shared`, avoiding Ronit's absolute Mac path.

### Significant integration fixes

- A header include path made declarations visible but did not compile linked implementations. Including the Shared source folder in both app configurations resolved undefined metadata load/save references.
- Absolute Shared links worked locally but were not portable. Replaced them with repository-relative links and rebuilt all three tested configurations successfully.

---

## Bug log

A working demo proves little; a bug we diagnosed and explained proves we can debug. Logged in the order hit using four parts: **Symptom**, **Root cause**, **Fix**, **Lesson**.

### Bug 1 — "Failed to insert all hardware breakpoints" (2026-10-24)
- **Symptom:** Debugging the bootloader, CubeIDE refused to resume with *"too many hardware breakpoints/watchpoints"*. After clearing them, a breakpoint on `jump_to_app()` still failed to halt once — the bootloader ran straight into the app.
- **Root cause:** Code executes from flash, which the debugger cannot patch with a software breakpoint instruction, so the Cortex-M4 uses built-in hardware address comparators — only **6** of them. CubeIDE applies every breakpoint across the entire workspace (including old IMU Logger, `board_test`, and `app` breakpoints) to every debug session, exceeding 6. Once the session hit that error, its state stayed corrupted.
- **Fix:** Breakpoints view → **Remove All**, set only the single needed breakpoint, and start a fresh debug session. Confirmed via Run to Line (`Ctrl+R`): halted at `main.c:139` (`0x08000646`).
- **Lesson:** An MCU running from flash has a small, fixed pool of hardware breakpoints (6 on Cortex-M4) — clear stale workspace breakpoints before debugging a different project.

### Bug 2 — ESP32-C3 Wi-Fi retry rejected with `wifi:sta is connecting, cannot set config` (2026-12-05)
- **Symptom:** On XIAO ESP32-C3 (`COM4`), after an initial Wi-Fi connection attempt timed out (15 s) in `setup()`, triggering a subsequent `ensure_wifi()` call (via the `m` command) printed `E (21005) wifi:sta is connecting, cannot set config` from ESP-IDF and failed to reconfigure the station.
- **Root cause:** `WiFi.begin()` on ESP32 starts an asynchronous STA connection state machine that keeps attempting to associate in the background even after the sketch's 15 s polling loop returns. Calling `WiFi.begin(ssid, pass)` again while STA is still in the connecting state causes ESP-IDF to reject the new config.
- **Fix:** Call `WiFi.disconnect(false)` followed by a 50 ms delay before `WiFi.begin(WIFI_SSID, WIFI_PASSWORD)` in `ensure_wifi()` ([`esp32/ota_client/ota_client.ino`](../esp32/ota_client/ota_client.ino)) so any stale in-flight connection attempt is cleanly cancelled before reconnecting.
- **Lesson:** On ESP32, a connection timeout in user code does not stop the underlying Wi-Fi STA state machine — always explicitly cancel (`WiFi.disconnect(false)`) before retrying `WiFi.begin()`.

### Watchlist — where bugs are most likely to show up
- Erasing the sector the running bootloader lives in *(mitigation: strict address-range checks before every erase/write)*
- Jumping to the app without relocating `VTOR`, causing interrupts to land in the bootloader
- Header or protocol format drifting between Python host tools and C bootloader *(mitigation: single source of truth in `shared/`)*
- Linker-script addresses not matching the flash map
- Power cut mid-write leaving half-written metadata *(mitigation: dual metadata records with sequence number + CRC)*

---

## Core concepts & architecture reference

Plain-English explanations tied directly to our codebase.

| Concept | Plain English | Where it shows up |
|---|---|---|
| Flash memory | Non-volatile on-chip storage that keeps code when power is off | Bootloader, metadata, Slot A, Slot B |
| Sector | Smallest erasable chunk of flash. On STM32F411: four 16 KB, one 64 KB, three 128 KB | Drives the flash map boundaries |
| Bootloader | Small program at `0x08000000` that always runs first and decides which slot to boot | `stm32/bootloader` (M2+) |
| Linker script (`.ld`) | Tells the linker which flash/RAM addresses a binary will live at | `STM32F411RETX_FLASH.ld` / `FLASH_B.ld` |
| Vector table | First words of an app: initial stack pointer (word 0), then reset handler and ISR addresses | Bootloader validates words 0–1 before jumping |
| `VTOR` | CPU register pointing to the active vector table | Must be set to the app's slot address so interrupts hit the app |
| CRC-32 | 4-byte checksum catching accidental corruption; proves nothing about authenticity | Every UART frame, image header, payload, and metadata record |
| Digital signature | Signed with private key (on PC), verified with public key (in bootloader); proves origin + integrity | Milestone 5 (Ed25519 in header bytes 64–127) |
| Watchdog (IWDG) | Hardware timer that resets the MCU if firmware hangs and stops petting it | Milestone 4 trial boot safety net |
| Rollback | Falling back to the last confirmed slot after a new image fails its trial | Milestone 4 |
| A/B slots | Two app regions: one runs while the other receives the update; the working copy is untouched until the new one confirms | Entire design |

### Boot states (Milestone 4)
Each slot is always in exactly one state:
1. `EMPTY` — nothing valid stored
2. `PENDING` — new image received and CRC passed; try it on next reset
3. `TRIAL` — bootloader started it with the watchdog active
4. `CONFIRMED` — app called `boot_confirm()` in time; now the known-good copy
5. `BAD` — failed its trial attempts; never booted again

### Power-safe metadata (Milestone 4)
If power dies while writing *"Slot B is now active"*, a half-written record could brick the board. We store **two records** (across sectors 2–3), each with a monotonically increasing sequence number and its own CRC-32. A new record is written in full before it counts; on boot, the bootloader picks the newest record with a valid CRC and ignores any torn write.

### Update delivery pipeline
- **Packager (`tools/package.py`):** prepends the 128-byte header (`magic`, `fw_version`, `payload_size`, `payload_crc32`, `load_addr`, `header_crc32`, and reserved `signature` space) and pads the payload with `0xFF` to a 4-byte boundary.
- **Serial sender (`tools/send_update.py`, M3):** streams numbered ≤256-byte frames over UART (`START` / `DATA` / `END`), each with its own CRC-32, waiting for an `ACK` naming the frame type before sending the next chunk.
- **Update server (`server/ota_server.py`, Python stdlib, M6):** hosts the current signed `.ota` image, serves a JSON manifest derived directly from the image header (`/manifest`), supports HTTP byte-range requests (`/firmware.ota`, `206 Partial Content`) so the ESP32-C3 can pull 1 KB chunks and resume cleanly after dropouts, and records device status reports (`POST`/`GET /status`).

---

## Required failure tests

Breaking the system on purpose and proving it recovers is the real demo. Record evidence (serial logs, screenshots, or short videos) in `docs/` as each test is run.

| Test | How to cause it | Expected result | Result | Evidence |
|---|---|---|---|---|
| Bad header | Corrupt the `OTA1` magic bytes | Rejected before erasing or booting anything | Not run | — |
| Corrupt payload | Flip one byte in the app payload | CRC-32 fails; old app keeps running | Not run | — |
| Invalid signature | Sign with a different private key | Signature verification fails; old app keeps running | Not run | — |
| Interrupted transfer | Unplug UART / drop Wi-Fi mid-download | Old app unaffected; next attempt resumes or restarts cleanly | Not run | — |
| Power loss while writing | Cut power at repeatable points during flash write | Next boot ignores the half-written image | Not run | — |
| Trial app hangs | Flash an app that loops forever before confirming | Watchdog resets; rolls back after allowed attempts | Passed on Ronit’s board | M4 validation evidence above; seq 12 → 13 and serial rollback |
| Metadata write interrupted | Cut power while saving a new metadata record | Bootloader picks the older valid record, never guesses | Physical cut not run | Simulated torn-record test passed separately below |
| Simulated torn metadata | Install newer record with final CRC word erased | Older valid copy selected | Passed on Ronit’s board | Copy 1 seq 14 rejected; debugger loaded Copy 0 seq 13 |
| Oversized image | Package a binary larger than 192 KB | Linker or packager refuses it before sending | Not run | — |

---

## Interview talking points

### "Walk me through the project."
> Current implementation: An STM32 bootloader receives firmware over UART, checks its CRC, trial-boots it under a hardware watchdog, and rolls back to confirmed App A if App B hangs. Dual-sector metadata preserves an older valid record if the newer record is torn. Ronit leads device firmware and Ismail leads host tooling. Signatures and Wi-Fi delivery are planned for M5 and M6.

### "What happens if power dies halfway through an update?"
> The running app lives in the other slot and is never touched until the new image confirms itself. Metadata is stored as two records with sequence numbers and CRCs, so a torn write fails its CRC and the bootloader falls back to the previous valid record.

### "Why isn't a CRC enough?"
> A CRC catches accidental corruption, not attackers — anyone can modify a binary and recompute the CRC. A digital signature requires our private key (which never leaves the PC). CRC = *"is it damaged?"*, signature = *"is it ours?"*

### "How does the bootloader hand control to the app?"
> Read the app's first two words: verify the initial stack pointer points into SRAM (`0x20000000`–`0x20020000`) and the reset handler points inside the target slot. Then disable interrupts, de-init peripherals/clocks, set MSP to the app's stack pointer, point `VTOR` to the app's vector table, and jump to its reset handler.

### "Why didn't you write your own crypto?"
> M5 plan: use an established signature implementation and validate standard test vectors before integrating it on the MCU. Cryptographic verification is not implemented yet.

### Details to have ready
- Why the flash map follows sector boundaries (STM32F4 erases per whole sector).
- Why the max app size is **192 KB**, not 256 KB (must fit in either slot, and Slot A is 192 KB).
- Why the STM32F4 hardware CRC peripheral wasn't used (no bit reflection, no final XOR, word-only — doesn't match standard IEEE CRC-32 `0xCBF43926`).
- What the per-chunk `ACK` prevents (overrunning flash write speed over UART).
- Why every `ACK`/`NAK` echoes the frame `type` (`START`, `END`, and `DATA 0` all use `seq 0`, so a late `ACK` for `START` could otherwise be mistaken for `DATA 0`).
- Why a resent chunk isn't written twice (if an `ACK` is lost, the PC retries; the bootloader sees the duplicate `seq` and re-ACKs without re-programming flash).
- Why the XIAO saw junk bytes while the STM32 was reflashing (STM32 TX pin goes undriven during reset).
- IWDG prescaler /64 and reload 2000: about four seconds nominal, allowing metadata confirmation while keeping recovery reasonably fast. Timing varies with LSI tolerance.

---

## Known debt & housekeeping

- **`stm32/board_test` still in repo:** throwaway M1 bring-up project (`USER CODE BEGIN 2` markers are still doubled in its `main.c`). Agree and delete it rather than fixing it.
- **`shared/uart_protocol.md` header still says `DRAFT`:** M3 is now implemented against it (`f276934`); update the header status to finalized.
- **ESP32 link built ahead of plan:** fine as an early wiring check (`40b2a8e`, `5dbe781`), but pause all Wi-Fi work until M4 rollback is verified.
- **CubeIDE configuration:** commit intentional app/bootloader `.project` and `.cproject` changes needed for shared sources and portable links. Keep unrelated board_test, debugger, and per-machine settings out of the M4 commit; do not discard needed build configuration.
- **`.gitignore` key protection (done):** blocks `*.pem`, `*.key`, and `keys/` (`18ee3f0`), verified ahead of M5.
- **192 KB limit enforced twice (done):** both app linker scripts (`LENGTH = 192K`) and `tools/package.py` reject oversized binaries.
- **Repo layout note (done):** M6 Python update server and end-to-end tests live in `server/`; ESP32 Wi-Fi OTA client lives in `esp32/ota_client/` (`secrets.h` gitignored).

---

## Tie-in with the IMU Logger

Once Milestone 4 works, the IMU Logger becomes a real application in Slot A: relocate its linker script start to `0x08010000` (192 KB) and set `VTOR` accordingly.

---

## Repository map

- **GitHub:** `github.com/ronitbhanot4/stm32-ota-bootloader`
- `stm32/bootloader/` — custom bootloader (`0x08000000`, 32 KB)
- `stm32/app/` — application project with Slot A (`0x08010000`) and Slot B (`0x08040000`) build configs
- `stm32/board_test/` — legacy M1 bring-up project (scheduled for deletion)
- `shared/` — byte-level specs ([`image_format.md`](../shared/image_format.md), [`uart_protocol.md`](../shared/uart_protocol.md), [`metadata.md`](../shared/metadata.md), [`ota_server_protocol.md`](../shared/ota_server_protocol.md)), shared C CRC/metadata/crypto code
- `tools/` — Python packager, Ed25519 signing CLI, UART sender, fake board, and unit tests
- `server/` — Python stdlib HTTP byte-range update server (`ota_server.py`), host Wi-Fi-to-UART relay (`wifi_relay.py`), and unit/e2e tests (`test_ota_server.py`)
- `esp32/` — XIAO ESP32-C3 UART link test (`esp32_uart_test/`) and M6 Wi-Fi OTA client (`ota_client/`)
- `docs/` — this tracker and future failure-test evidence

## M5 device verification — 2026-12-04

Ronit's implementation and hardware verification passed; commit/push and
Ismail's independent hardware reproduction remain pending.

- START verifies the Ed25519 signature before metadata changes or Slot B erase.
- END checks the flashed payload's SHA-256 against the signed header before
  saving PENDING metadata.
- Unsigned, wrong-key, and altered-header images returned BAD_SIGNATURE.
  The complete metadata/App A/App B region remained byte-for-byte unchanged.
- A deliberately inconsistent signed image passed START and DATA but failed
  END with BAD_SIGNATURE. Metadata and App A remained unchanged.
- Valid signed App B version 6 transferred in 46 chunks with zero retries
  (4.7 seconds), trial-booted, and confirmed itself.
- Latest metadata: sequence 16, active B, B CONFIRMED with zero attempts;
  confirmed App A preserved.
- Validation: 50 Python tests; 4 Ed25519, 4 SHA-256, and 6 C header-authentication
  checks passed.
- Bootloader uses -Os to fit the 32 KB region: text 22,436 bytes plus
  44 bytes initialized data. Crypto is excluded from app Debug and SlotB builds.
- Dependencies: Monocypher 4.0.3 and BearSSL 0.6; upstream licenses retained.
- Scope: authentication during UART installation. Boot-time signature
  revalidation and anti-rollback version enforcement are not implemented.
- Current signing key is for development only; replace before deployment.

## M6 device integration checkpoint — 2026-12-07

- Bootloader update frames and replies moved to USART1 on PA9/PA10;
  USART2 remains available for logs.
- Successful END ACK transmission triggers an automatic reset.
- App sends APP A/B CONFIRMED over USART1 after boot_confirm succeeds.
- ESP32 requires the exact APP B CONFIRMED message to report success.
- Bootloader Debug, App Debug, and App SlotB builds passed.
- All 50 tools tests and 12 server tests passed.
- XIAO ESP32-C3 sketch compiled successfully.
- ESP32 upload, real Wi-Fi connectivity, and full hardware update/status
  verification remain pending. M6 is not complete.

## M6 hardware verification — 2026-12-07

Verified on Ronit's NUCLEO-F411RE and XIAO ESP32-C3 using implementation
commit `60a7b5e` and Ismail's server/client contribution `ebde379`.

- Signed App B v7: 11,812 payload bytes, CRC-32 `0xEAA8135F`,
  SHA-256 prefix `1ad68c15d919`.
- Wi-Fi delivery: 47 UART chunks, 13 HTTP ranges, zero UART retries,
  END ACK received in 4.2 seconds.
- STM32 automatically reset after END ACK, trial-booted, and sent
  `APP B CONFIRMED` after successful metadata confirmation.
- Server recorded state `confirmed`, version 7, and 47/47 chunks.
  Evidence: [m6_status.json](evidence/m6_status.json).
- Copy 0: sequence 19, active B, B TRIAL with two attempts remaining.
- Copy 1: sequence 20, active B, B CONFIRMED with zero attempts;
  App A remained CONFIRMED. Payload size and CRC matched v7.
- Test setup deliberately installed sequence 17 selecting confirmed A
  and marking B BAD, programming only metadata sector 2. This was manual
  test preparation, not an automatic rollback.
- Fixed ESP32 confirmation classification to require exactly
  `APP B CONFIRMED`, preventing `APP A CONFIRMED` from reporting success.
- All 62 Python tests and bootloader/app builds passed before hardware testing.

M1-M6 implementation checkpoints are complete on Ronit's setup.
Independent partner reproduction, remaining failure tests, cleanup,
and final reproducible demo documentation remain separate follow-up work.
