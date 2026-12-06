# STM32 OTA Bootloader

Custom A/B bootloader and over-the-air (OTA) firmware update system for the **STM32 NUCLEO-F411RE** and **Seeed XIAO ESP32-C3**.

Built by **Ismail Ahmed** and **Ronit Bhanot** in six staged milestones: wired UART updates first, then dual-sector power-safe metadata and watchdog rollback, then Ed25519 digital signatures, and finally Wi-Fi delivery through a Python HTTP byte-range update server and ESP32-C3.

> Full engineering notebook, validation evidence, and bug log: **[`docs/tracker.md`](docs/tracker.md)**

## Status

| # | Milestone | Checkpoint | Status |
|---|---|---|---|
| 1 | Board bring-up | CubeIDE bootloader + app projects; `"APP A"` over USART2 | **Done** |
| 2 | Dual-slot layout & jump | Bootloader validates vector table, relocates `VTOR`, jumps to Slot A | **Done** |
| 3 | UART firmware update | Packager + acknowledged-chunk sender flash Slot B; read-back CRC-32 matches | **Done** |
| 4 | Metadata & watchdog rollback | Dual-sector metadata, 3-attempt trial boot under IWDG, auto-rollback to Slot A | **Done** |
| 5 | Digital signatures | Ed25519 image signing & on-device verification (Monocypher + BearSSL SHA-256) | **Done** |
| 6 | Wi-Fi + HTTP server | Python HTTP byte-range server + XIAO ESP32-C3 download client + STM32 USART1 | **In progress** (server, spec & ESP32 client ready; STM32 USART1 hook next) |

## Flash map (STM32F411RE — 512 KB)

Every region starts on an STM32F4 flash sector boundary so erasing Slot B can never touch the bootloader, metadata, or Slot A.

| Region | Start address | Size | Sectors | Role |
|---|---|---|---|---|
| Bootloader | `0x08000000` | 32 KB | 0–1 (16 KB × 2) | Runs first on reset; never updated |
| Metadata | `0x08008000` | 32 KB | 2–3 (16 KB × 2) | Dual power-safe 64-byte `BootMeta` records (sequence # + CRC-32) |
| Slot A | `0x08010000` | 192 KB | 4–5 (64 KB + 128 KB) | Confirmed or fallback application |
| Slot B | `0x08040000` | 256 KB | 6–7 (128 KB × 2) | Incoming trial or active application |

Maximum application size is **192 KB (196,608 bytes)** so any build fits in either slot — enforced in both the app linker scripts (`LENGTH = 192K`) and `tools/package.py`.

## How an update works

1. **Package & Sign (`tools/package.py`, `tools/signing.py`):** Prepends a 128-byte versioned header (`magic`, `fw_version`, `payload_size`, `payload_crc32`, `load_addr`, `flags`, `header_crc32`, `payload_sha256`, and Ed25519 `signature` over header bytes `0–63`) and pads the binary with `0xFF` to 4-byte alignment.
2. **Transfer (`tools/send_update.py` or `server/ota_server.py` + `esp32/ota_client`):** Streams `START`, ≤256-byte `DATA`, and `END` frames over 115200-baud UART, each with its own CRC-32. Every `ACK`/`NAK` echoes the frame type and sequence number; resent chunks are re-ACKed without double-writing flash. In Milestone 6, `esp32/ota_client` pulls 1 KB HTTP byte-range windows (`206 Partial Content`) from `server/ota_server.py`, relays the same UART frames over USART1, and posts status updates to `POST /status`.
3. **Authenticate, trial boot & rollback:** On `START`, the bootloader verifies the Ed25519 signature against the compiled-in public key before erasing Slot B. On `END`, it verifies Slot B's read-back CRC-32 and SHA-256 and marks it `PENDING`. On reset, it arms the hardware watchdog (IWDG, ~4 s nominal), marks the slot `TRIAL`, and jumps to the new app. If the app confirms itself (`boot_confirm()`), it becomes `CONFIRMED`; if it hangs, IWDG resets the MCU and after 3 failed attempts the bootloader marks Slot B `BAD` and automatically rolls back to confirmed Slot A.
4. **Power-safe metadata:** Metadata alternates between Sectors 2 and 3 with a monotonic sequence number and CRC-32. If a write is torn by power loss, the CRC fails and the bootloader falls back to the previous valid copy.

## Running the Milestone 6 Wi-Fi OTA server

```bash
# 1. Start the Python HTTP byte-range update server (verifies Ed25519 signature on startup)
python server/ota_server.py path/to/app_b_signed.ota --pubkey keys/ota_public.pem

# 2. Optional: test the full HTTP-range -> UART -> Ed25519 pipeline against the simulated board
python server/wifi_relay.py http://127.0.0.1:8080 --fake --pubkey keys/ota_public.pem

# 3. For hardware: copy esp32/ota_client/secrets.example.h -> esp32/ota_client/secrets.h,
#    fill in Wi-Fi + the LAN IP printed by ota_server.py, flash to XIAO ESP32-C3, and type 'u'
#    in Serial Monitor while the STM32 is in update mode.
```

## Testing & verification

- **Automated tests:** **62 Python tests** (`tools/test_package.py`, `tools/test_update.py`, `tools/test_metadata.py`, `tools/test_signing.py`, `server/test_ota_server.py`) covering image packaging, Ed25519 signing, lost ACKs, corrupted chunks, junk bytes, oversized images, torn-metadata recovery, HTTP byte-range serving/resume, and end-to-end Wi-Fi relay, plus **28 C tests** (`tools/test_boot_meta.c`, `tools/test_ed25519.c`, `tools/test_sha256.c`, `tools/test_update_auth.c`).
- **Hardware verification (NUCLEO-F411RE):** End-to-end UART flashing to Slot B, Ed25519 signed updates & tampering/wrong-key rejection (`BAD_SIGNATURE`), healthy trial boot and confirmation (`APP B`), hanging-app automatic rollback to `APP A` via IWDG, and simulated torn-metadata recovery. `esp32/ota_client` compile-verified for `esp32:esp32:XIAO_ESP32C3`.

## Team ownership

- **Ronit Bhanot** — device firmware lead (bootloader, flash driver, UART receiver, dual-sector metadata driver, IWDG trial/rollback state machine).
- **Ismail Ahmed** — host & server lead (image/protocol/metadata/HTTP specs, Python packager, Ed25519 signing tools, UART sender, fake board, metadata host tooling, dual-slot linker configs, jump-to-app bring-up, app watchdog prep, Python HTTP byte-range update server, XIAO ESP32-C3 Wi-Fi OTA client).
- Both teammates review and verify each milestone on hardware.

## Repository layout

```text
stm32/bootloader/   Custom STM32 bootloader (0x08000000, 32 KB)
stm32/app/          Application with Slot A (0x08010000) and Slot B (0x08040000) build configs
shared/             Byte-level specs (image_format.md, uart_protocol.md, metadata.md, ota_server_protocol.md) & shared C code
tools/              Python packager, Ed25519 signing CLI, UART sender, fake board, metadata inspector, and unit tests
server/             Python HTTP byte-range update server (ota_server.py), host Wi-Fi relay simulator, and tests
esp32/              XIAO ESP32-C3 UART link test (esp32_uart_test/) and M6 Wi-Fi OTA client (ota_client/)
docs/               Project tracker, validation evidence, and bug log
```
