# OTA Update Server & Wi-Fi Delivery Protocol (v1 — Milestone 6)

How the Python update server (`server/ota_server.py`) serves signed `.ota` firmware images to the **Seeed XIAO ESP32-C3** (`esp32/ota_client/`) over Wi-Fi/HTTP, and how the ESP32-C3 relays those images to the **STM32 NUCLEO-F411RE** over USART1 using `shared/uart_protocol.md`.

**Status: active (M6).** Change this file first, then update the server and client together.

---

## Architecture overview

```text
[PC: server/ota_server.py]  <-- Wi-Fi / HTTP (JSON + Range) -->  [XIAO ESP32-C3: esp32/ota_client]
                                                                          |
                                                          USART1 (115200 8N1, uart_protocol.md v1)
                                                                          v
                                                               [STM32 NUCLEO-F411RE Bootloader]
```

- **Server (`server/ota_server.py`, Python stdlib):** Hosts a signed `.ota` file built by `tools/package.py`. Parses the 128-byte header directly so the JSON manifest can never drift from the binary. Supports HTTP byte-range downloads (`206 Partial Content`) and records device status updates.
- **Wi-Fi client (`esp32/ota_client/`, XIAO ESP32-C3):** Polls `/manifest`, fetches the `.ota` file in **1 KB HTTP range chunks**, relays it to the STM32 using the exact `START` / `DATA` / `END` frames from `shared/uart_protocol.md`, and posts progress/results to `/status`.
- **STM32 bootloader (`stm32/bootloader`):** Remains the security boundary. The ESP32-C3 is treated as an untrusted transport — the STM32 still verifies the Ed25519 signature on `START`, checks read-back CRC-32 and SHA-256 on `END`, writes dual-sector `PENDING` metadata, and runs the 3-attempt IWDG trial boot.

---

## HTTP API (Server ↔ ESP32-C3)

Base URL: `http://<server-ip>:8080` (configurable via `--host` and `--port`).

### 1. `GET /health`

Simple liveness check.

**Response (`200 OK`, `application/json`):**
```json
{
  "ok": true,
  "fw_version": 6,
  "image_size": 11664,
  "signed": true
}
```

### 2. `GET /manifest`

Describes the currently hosted `.ota` image. All fields are parsed directly from the `.ota` header (`shared/image_format.md`).

**Response (`200 OK`, `application/json`):**
```json
{
  "fw_version": 6,
  "slot": "B",
  "load_addr": "0x08040000",
  "header_size": 128,
  "payload_size": 11536,
  "image_size": 11664,
  "payload_crc32": "0x2fbbda42",
  "payload_sha256": "<64-char lowercase hex>",
  "signed": true,
  "signature": "<128-char lowercase hex>",
  "url": "/firmware.ota"
}
```

| Field | Type | Notes |
|---|---|---|
| `fw_version` | integer | `fw_version` from `.ota` header |
| `slot` | string | `"A"` or `"B"` (Slot B for M6 updates) |
| `load_addr` | string | Hex load address (`"0x08040000"` for Slot B) |
| `header_size` | integer | Always `128` |
| `payload_size` | integer | Padded payload length in bytes (multiple of 4, ≤ 196,608) |
| `image_size` | integer | Total `.ota` file size (`128 + payload_size`) |
| `payload_crc32` | string | `"0x"` + 8 lowercase hex digits |
| `payload_sha256` | string | 64 lowercase hex chars (all zeros if unsigned) |
| `signed` | boolean | `true` when `FLAG_SIGNED` is set |
| `signature` | string | 128 lowercase hex chars (all zeros if unsigned) |
| `url` | string | Path to download the image (`"/firmware.ota"`) |

### 3. `GET /firmware.ota` and `HEAD /firmware.ota`

Serves the raw `.ota` file (128-byte header + padded payload) with full HTTP/1.1 byte-range support (RFC 9110).

- Always returns `Accept-Ranges: bytes`, `Content-Type: application/octet-stream`, and `ETag: "<sha256-prefix>"`.
- Without a `Range` header: returns `200 OK` and the complete `.ota` file.
- With `Range: bytes=<start>-<end>` (also supports open-ended `bytes=<start>-` and suffix `bytes=-<n>`):
  - Returns `206 Partial Content`
  - `Content-Range: bytes <start>-<end>/<image_size>`
  - `Content-Length: <end - start + 1>`
  - Body: exact slice of `.ota` bytes `[start : end + 1]`
- Invalid or out-of-bounds range:
  - Returns `416 Range Not Satisfiable`
  - `Content-Range: bytes */<image_size>`

#### Recommended ESP32-C3 download pattern
1. Fetch the 128-byte header: `GET /firmware.ota` with `Range: bytes=0-127`.
2. Send UART `START` (`seq = 0`, 128-byte payload) to STM32 and wait up to **15 s** for `ACK START`.
3. Loop over payload byte offsets `offset = 0, 1024, 2048, ... < payload_size`:
   - Fetch up to **1024 bytes** (`4 × 256` UART chunks):
     `Range: bytes=<128 + offset>-<128 + offset + window - 1>`.
   - If Wi-Fi or HTTP fails, reconnect/retry the **same byte range** (up to 5 tries) without restarting the whole update.
   - Slice the HTTP window into ≤256-byte chunks and send UART `DATA` frames (`seq = (offset + j) / 256`) one by one, waiting up to **1 s** for `ACK DATA` (retrying up to 5 times on timeout or `NAK FRAME_CRC`).
4. Send UART `END` (`seq = 0`, empty payload) and wait up to **3 s** for `ACK END`.

Because the ESP32 streams 1 KB at a time directly into 256-byte UART frames, it only needs ~1.5 KB of RAM for buffers regardless of firmware size (up to the full 192 KB limit).

### 4. `POST /status` and `GET /status`

Allows the ESP32-C3 to report OTA progress, final result, and post-reboot confirmation back to the server.

**Request (`POST /status`, `application/json`):**
```json
{
  "device_id": "xiao-esp32c3-01",
  "state": "flashing",
  "fw_version": 6,
  "chunks_done": 16,
  "chunks_total": 46,
  "detail": "streaming slot B"
}
```

| Field | Required | Type | Notes |
|---|---|---|---|
| `device_id` | yes | string | Identifies the board/radio (e.g. `"xiao-esp32c3-01"`) |
| `state` | yes | string | One of: `idle`, `checking`, `downloading`, `flashing`, `flashed`, `confirmed`, `failed` |
| `fw_version` | no | integer | Version being installed or running |
| `chunks_done` | no | integer | UART chunks ACKed so far |
| `chunks_total` | no | integer | Total UART chunks in the image |
| `detail` | no | string | Human-readable context (e.g. `"NAK BAD_SIGNATURE"`, `"APP B confirmed"`) |

**Response (`200 OK`, `application/json`):**
```json
{
  "ok": true
}
```

Invalid JSON or missing `device_id`/`state` returns `400 Bad Request`.

**`GET /status` (`200 OK`, `application/json`):**
Returns the latest status per `device_id` and a bounded history of recent events (newest last):
```json
{
  "devices": {
    "xiao-esp32c3-01": { "...latest event..." }
  },
  "events": [ ... ]
}
```

---

## ESP32-C3 ↔ STM32 USART1 Wiring & Handoff Contract

### Wiring (same as M1 UART link test)
| XIAO ESP32-C3 | STM32 NUCLEO-F411RE | Signal |
|---|---|---|
| D6 (`GPIO21`, `Serial1` TX) | `PA10` (`USART1_RX`) | ESP32 → STM32 |
| D7 (`GPIO20`, `Serial1` RX) | `PA9` (`USART1_TX`) | STM32 → ESP32 |
| `GND` | `GND` | Shared ground |

Settings: **115200 baud, 8N1, no flow control**. ST-LINK serial (`USART2`, PA2/PA3) stays free for PC debug logs.

### Protocol over USART1
- Identical to `shared/uart_protocol.md` v1 (`0xA5` ESP32 → STM32, `0x5A` STM32 → ESP32, `START`/`DATA`/`END`, `ACK`/`NAK` reasons 1–9).
- **STM32 device-side checklist (Ronit's part of M6):**
  1. Enable `USART1` (PA9 TX / PA10 RX, 115200 8N1) in `stm32/bootloader`.
  2. Point `run_update_mode()` at `&huart1` (or accept frames on either `&huart1` or `&huart2`), keeping human-readable `BOOT:` logs on `&huart2`.
  3. *(Optional for hands-free demo)* After `update_session_end()` returns `0` and `ACK END` finishes transmitting, call `NVIC_SystemReset()` so the STM32 immediately enters trial boot without pressing RESET.
  4. *(Optional for end-to-end confirmation reporting)* In `stm32/app`, after `boot_confirm()` succeeds, send one line over `USART1` (e.g. `APP B CONFIRMED\r\n` or `APP A CONFIRMED\r\n`). After receiving `ACK END`, `esp32/ota_client` listens on `Serial1` for up to 15 seconds and forwards `confirmed` (on `APP B`) or `failed` (on rollback to `APP A`) to `POST /status`.
