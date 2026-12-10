# STM32 OTA Bootloader

Signed firmware updates over Wi-Fi for the **STM32 NUCLEO-F411RE**, delivered through a **Seeed XIAO ESP32-C3**, with watchdog trial boot and automatic rollback.

Built by **Ronit Bhanot** and **Ismail Ahmed** using Embedded C, STM32 HAL, Arduino C++, and Python.

**All six implementation milestones passed on Ronit’s hardware.** Remaining failure testing, independent partner reproduction, and final demo documentation are tracked separately.

[Engineering tracker](docs/tracker.md) · [Wi-Fi update evidence](docs/evidence/m6_status.json)

## What it does

- Receives firmware through an ESP32-C3 Wi-Fi-to-UART relay.
- Verifies an Ed25519 signature before erasing the destination slot.
- Checks the programmed payload using CRC-32 and SHA-256.
- Boots the candidate under a hardware watchdog.
- Confirms a healthy application or rolls back after three unsuccessful trial boots.
- Stores boot metadata in alternating flash sectors with sequence numbers and CRCs.
- Reports transfer progress and application confirmation to the Python server.

## Architecture

```mermaid
flowchart TD
    PC["PC: package and sign firmware"] --> Server["Python HTTP server"]
    Server -->|"Wi-Fi: HTTP byte ranges"| ESP["XIAO ESP32-C3"]
    ESP <-->|"USART1: checked UART frames"| STM["STM32 bootloader and application"]
    ESP -->|"HTTP status reports"| Server
```

The STM32 is the image-verification boundary. The ESP32 transports firmware; it does not decide whether the image is trusted.

## Verified demonstration

On **December 7, 2026**, signed App B version 7 downloaded over Wi-Fi, was programmed into STM32 Slot B, automatically trial-booted, confirmed itself, and reported confirmation to the server.

| Measurement | Observed result |
|---|---|
| Payload size | 11,812 bytes |
| Payload CRC-32 | `0xEAA8135F` |
| UART transfer | 47 chunks, zero retries |
| HTTP download | 13 byte-range requests |
| Time through END ACK | 4.2 seconds |
| Application response | `APP B CONFIRMED` |
| Server status | `confirmed`, version 7, 47/47 chunks |
| Final metadata | Sequence 20; B confirmed with zero attempts remaining |
| Fallback | App A remained confirmed |

Implementation commit: `60a7b5e`
Hardware evidence commit: `d783dac`

The server’s recorded event history is saved in [docs/evidence/m6_status.json](docs/evidence/m6_status.json).

## Milestones

| # | Milestone | Verified checkpoint |
|---|---|---|
| 1 | Board bring-up | Application LED and USART2 output |
| 2 | Application placement and jump | Vector validation, VTOR relocation, jump to Slot A |
| 3 | UART updates | Slot B programming with acknowledged chunks and read-back CRC |
| 4 | Trial boot and rollback | Healthy confirmation, watchdog recovery, simulated torn metadata |
| 5 | Signed images | Valid signatures accepted; unsigned, wrong-key, and tampered images rejected |
| 6 | Wi-Fi delivery | Signed download, automatic reboot, application confirmation, server reporting |

All six checkpoints passed on Ronit’s setup. See the tracker for individual test evidence and outstanding validation.

## Flash layout

The STM32F411RE has 512 KB of internal flash. Regions follow erase-sector boundaries.

| Region | Start address | Physical size | Sectors |
|---|---|---|---|
| Bootloader | `0x08000000` | 32 KB | 0–1 |
| Metadata | `0x08008000` | 32 KB | 2–3 |
| Slot A | `0x08010000` | 192 KB | 4–5 |
| Slot B | `0x08040000` | 256 KB | 6–7 |

Application payloads are limited to **192 KB / 196,608 bytes**. Both application linker configurations and the packager enforce this limit.

The bootloader is programmed through ST-LINK and is not updated through OTA.

## Update sequence

1. **Package and sign.** The host pads the application binary to four-byte alignment and creates a 128-byte header. Ed25519 signs header bytes 0–63, including the payload SHA-256 digest.
2. **Download.** The ESP32 obtains the manifest and downloads the image in HTTP byte-range windows of up to 1 KB.
3. **START.** The STM32 validates the header and signature before changing metadata or erasing Slot B.
4. **DATA.** The ESP32 sends numbered UART chunks of up to 256 bytes. Each frame has a CRC; ACKs identify the request type and sequence. A duplicate of the most recently written chunk is acknowledged without writing it twice.
5. **END.** The STM32 reads the payload back from flash and checks CRC-32 and SHA-256. Only a successful result is recorded as `PENDING`.
6. **Trial boot.** After transmitting the successful END ACK, the bootloader resets. It persists a trial attempt and starts the candidate under the IWDG watchdog.
7. **Confirmation or rollback.** A healthy app confirms its metadata and sends `APP B CONFIRMED` over USART1. An app that fails to confirm exhausts three trial attempts and falls back to confirmed App A.
8. **Status reporting.** The ESP32 forwards progress and the application’s confirmation to the server.

The watchdog timeout is approximately four seconds at nominal LSI frequency; actual timing varies with the oscillator.

## Hardware and wiring

### Required hardware

- STM32 NUCLEO-F411RE
- Seeed XIAO ESP32-C3
- USB data cables for both boards
- Three jumper wires
- A 2.4 GHz Wi-Fi network accessible to the ESP32 and server computer

Disconnect power before changing wiring. Power each board through its own USB connection and connect their grounds.

| XIAO ESP32-C3 | NUCLEO-F411RE | Direction |
|---|---|---|
| D6 / GPIO21 / TX | D2 / PA10 / USART1 RX | ESP32 → STM32 |
| D7 / GPIO20 / RX | D8 / PA9 / USART1 TX | STM32 → ESP32 |
| GND | GND | Shared reference |

No connection between the boards’ 3.3V or 5V supply pins is needed for this USB-powered setup.

**USART1:** 115200 baud, 8 data bits, no parity, one stop bit, no flow control.
**USART2:** ST-LINK virtual COM port for STM32 debug logs.

## Development setup

### Python

From the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install pyserial cryptography
```

The HTTP server uses the Python standard library.

### STM32 builds

Import the existing projects in `stm32/bootloader` and `stm32/app` into STM32CubeIDE.

Build these configurations:

| Project | Configuration | Output |
|---|---|---|
| bootloader | Debug | `stm32/bootloader/Debug/bootloader.elf` |
| app | Debug | Slot A application |
| app | SlotB | `stm32/app/SlotB/app.bin` |

The bootloader Debug configuration uses **`-Os`** to fit the 32 KB bootloader region. Shared source links are repository-relative. Crypto sources are excluded from both application configurations.

Keep `APP_SIMULATE_HANG` disabled when building a healthy application.

### Signing keys

The image’s private signing key must correspond to the public key compiled into `shared/ota_pubkey.h`.

Private keys are not distributed in this repository. For a new installation, generate your own keypair and public-key header:

```bash
python3 tools/signing.py keygen \
  --out-priv keys/ota_private.pem \
  --out-pub keys/ota_public.pem \
  --out-c shared/ota_pubkey.h
```

Generate keys before building the bootloader. Changing `ota_pubkey.h` requires rebuilding and reflashing it.

Do not overwrite an existing keypair needed by a programmed board. Back it up securely or use different output paths. Private keys and local Wi-Fi credentials are Git-ignored.

The project’s existing development key must be replaced before deployment.

### ESP32 configuration

Copy:

```text
esp32/ota_client/secrets.example.h
```

to:

```text
esp32/ota_client/secrets.h
```

Set the local Wi-Fi name, password, server LAN address, and port in `secrets.h`.

In Arduino IDE:

1. Open `esp32/ota_client/ota_client.ino`.
2. Select **XIAO_ESP32C3**.
3. Enable **USB CDC On Boot**.
4. Select the board’s USB port and upload.
5. Open Serial Monitor at **115200 baud**.
6. Check for `[WiFi] Connected`.

Keep `secrets.h` local.

## Running the Wi-Fi demo

### Board preparation

The demo requires:

- The matching-key bootloader programmed through ST-LINK.
- A working Slot A application.
- Valid metadata selecting confirmed Slot A.
- A replaceable Slot B.

**A confirmed or trial Slot B is deliberately protected from overwrite.** A second demonstration cannot simply overwrite the successfully confirmed B image.

For the recorded demonstration, the team deliberately installed a newer metadata record selecting confirmed A and marking B replaceable. This was manual test preparation, not automatic rollback. Inspect the current records before preparing another test; do not blindly reuse historical sequence numbers.

See [shared/metadata.md](shared/metadata.md) and the [tracker](docs/tracker.md) for metadata layout and the recorded setup.

When programming with STM32CubeProgrammer, use the intended image address and sector-scoped operations. Do not mass-erase a board whose applications or metadata need preserving.

### Package the Slot B image

With the Python environment activated:

```bash
python3 tools/package.py pack stm32/app/SlotB/app.bin \
  --slot B \
  --version 7 \
  --key keys/ota_private.pem \
  -o /tmp/app_b_signed.ota
```

Version 7 is the recorded demonstration version. Choose the version intended for your own build.

### Start the server

```bash
python3 server/ota_server.py /tmp/app_b_signed.ota \
  --host 0.0.0.0 \
  --port 8080 \
  --pubkey keys/ota_public.pem \
  --status-log /tmp/ota_status.jsonl
```

Leave the server running. The ESP32 must be able to reach the computer’s LAN address on the chosen port.

### Trigger the update

1. Confirm that the ESP32 has connected to Wi-Fi.
2. Hold the Nucleo’s blue USER button while tapping RESET.
3. Wait one second, then release USER.
4. In the ESP32 Serial Monitor, send `m` to fetch the manifest.
5. Send `u` to start the update.
6. Wait without resetting either board.

Expected successful output includes:

```text
[OTA] SUCCESS: END ACKed ...
[OTA] Watching USART1 for STM32 boot confirmation ...
[STM32] APP B CONFIRMED
```

Check the server’s status endpoint, substituting its LAN address:

```bash
curl -fsS http://<server-ip>:8080/status
```

The latest event should report `confirmed`, the installed version, and all chunks completed.

Status reporting is diagnostic; it is not cryptographic attestation.

## Tests and evidence

### Python tests

Run from the repository root with the environment activated:

```bash
python3 -m unittest discover -s tools -p 'test_*.py'
python3 -m unittest discover -s server -p 'test_*.py'
```

The recorded checkpoint passed **50 tools tests and 12 server tests**.

These cover packaging, frame decoding, retransmission, signing, metadata selection, HTTP ranges, and simulated end-to-end delivery.

### C validation

The recorded checkpoint passed **28 C checks** across:

- `tools/test_boot_meta.c`
- `tools/test_ed25519.c`
- `tools/test_sha256.c`
- `tools/test_update_auth.c`

These exercise metadata transitions, RFC 8032 Ed25519 verification, SHA-256 vectors, and signed-header validation. Header-authentication checks use generated signed fixtures.

### Hardware validation

| Check | Recorded result |
|---|---|
| UART programming and read-back CRC | Passed |
| Healthy trial boot and app confirmation | Passed |
| Hanging trial app and watchdog rollback | Passed |
| Simulated torn metadata recovery | Passed |
| Unsigned, wrong-key, and altered-header rejection | Passed |
| Payload SHA-256 mismatch rejection | Passed |
| Full signed Wi-Fi update and server confirmation | Passed |
| Physical power loss during programming | Outstanding |
| Physical power loss during metadata save | Outstanding |
| Interrupted Wi-Fi hardware transfer | Outstanding |

For M5 START rejection tests, the metadata and both application regions remained byte-for-byte unchanged. For the deliberately inconsistent signed payload test, END was rejected and metadata plus App A remained unchanged.

A simulated torn record is not a physical power-cut test. Host simulations are not evidence of hardware Wi-Fi interruption recovery.

Detailed results are in [docs/tracker.md](docs/tracker.md).

## Current scope and limitations

- Updates currently target Slot B from confirmed Slot A, with rollback to A. Reverse-direction and repeated alternating-slot updates are not implemented.
- The STM32 verifies signatures during installation. The header/signature is not persisted for signature revalidation on every boot.
- Firmware version numbers are recorded, but anti-rollback version enforcement is not implemented.
- HTTP delivery and status reporting are unauthenticated. The STM32 independently verifies the image before accepting it.
- Metadata recovery was validated using a simulated torn record. Physical power-cut validation remains outstanding.
- Independent partner hardware reproduction remains pending where identified in the tracker.
- This is a development prototype. Completing the implementation milestones does not establish production readiness.

## Team contributions

**Ronit Bhanot — device firmware lead**

- STM32 flash programming and UART receiver
- Shared dual-sector metadata integration
- Watchdog trial boot, app confirmation, and rollback
- On-device Ed25519 and SHA-256 integration
- USART1 transport integration and automatic post-update reboot
- Device-side testing and recorded end-to-end hardware verification

**Ismail Ahmed — host, server, and ESP32 lead**

- Image, UART, metadata, and HTTP protocol specifications
- Python packaging, signing, sender, simulation, and inspection tools
- Dual-slot linker configuration and early jump-to-app bring-up
- Application watchdog preparation
- Python HTTP byte-range server
- XIAO ESP32-C3 download client
- Host and server automated tests

The tracker records ownership, commits, and the hardware setup used for each result.

## Repository layout

| Path | Purpose |
|---|---|
| `stm32/bootloader/` | STM32 bootloader project |
| `stm32/app/` | Slot A and Slot B application builds |
| `stm32/board_test/` | Legacy board bring-up project |
| `shared/` | Protocol specifications, metadata, CRC, public key, and crypto sources |
| `tools/` | Packaging, signing, UART tools, and validation checks |
| `server/` | HTTP update server, relay simulator, and tests |
| `esp32/ota_client/` | XIAO ESP32-C3 Wi-Fi client |
| `esp32/esp32_uart_test/` | Early UART wiring test |
| `docs/` | Engineering tracker and saved evidence |

## Cryptographic dependencies

- **Monocypher 4.0.3:** optional Ed25519 implementation
- **BearSSL 0.6:** SHA-256 implementation

Upstream license files are retained under `shared/crypto/`. The project uses established cryptographic implementations rather than custom signature algorithms.
