# Update image format (v1)

The exact byte layout of a firmware update file. The Python packager (`tools/package.py`) writes it; the bootloader reads it. **Change this file first, then both sides** — if they drift apart, every update gets rejected.

An image is a **128-byte header** followed by the **payload** (the app's raw `.bin`, padded).

All numbers are **little-endian** (lowest byte first — what the STM32 and Python's `struct '<'` both use).

## Header

| Offset | Size | Field | Value |
|---|---|---|---|
| 0 | 4 | `magic` | ASCII `OTA1` (bytes `4F 54 41 31`, read as a u32 = `0x3141544F`) |
| 4 | 2 | `header_version` | `1` |
| 6 | 2 | `header_size` | `128` |
| 8 | 4 | `fw_version` | App version number. Must go up each release. |
| 12 | 4 | `payload_size` | Payload length in bytes, after padding. Multiple of 4. Max 196,608 (192 KB). |
| 16 | 4 | `payload_crc32` | CRC-32 of the payload (see below) |
| 20 | 4 | `load_addr` | Slot the app was linked for: `0x08010000` (A) or `0x08040000` (B) |
| 24 | 4 | `flags` | Bitfield: bit 0 (`0x00000001`) = `FLAG_SIGNED` (`payload_sha256` + `signature` present). `0` = unsigned (legacy M3/M4). |
| 28 | 4 | `header_crc32` | CRC-32 of header bytes 0–27 |
| 32 | 32 | `payload_sha256` | SHA-256 digest of the padded payload (all `0x00` if unsigned) |
| 64 | 64 | `signature` | Ed25519 signature over header bytes 0–63 (all `0x00` if unsigned) |

## Signing & Authenticity (Milestone 5)

When `flags & 0x00000001` (`FLAG_SIGNED`) is set:

1. Compute `payload_sha256 = SHA-256(padded_payload)` and write the 32-byte digest into header bytes `32–63`.
2. Compute `header_crc32 = CRC-32(header[0..27])` (which covers `flags`) and write it into bytes `28–31`.
3. Compute a standard **PureEd25519** (RFC 8032) signature over the 64-byte slice `header[0..63]` using the 32-byte Ed25519 private key, and write the 64-byte signature into bytes `64–127`.

Why hash the payload into bytes `32–63` and sign `header[0..63]`?
- The signature covers every header field (`magic`, `fw_version`, `payload_size`, `payload_crc32`, `load_addr`, `flags`, `header_crc32`, and `payload_sha256`), so tampering with any header field or the payload breaks verification.
- On the STM32, Ed25519 verification only needs the 64-byte header in RAM (single-shot verify, no streaming Ed25519 needed), and can run on `START` **before erasing Slot B**. On `END`, the bootloader streams Slot B from flash through SHA-256 and compares the 32-byte digest against `header[32..63]`.

### Test vector (RFC 8032, empty message)

Both host tools and the C bootloader should verify against RFC 8032 Section 7.1 Test 1 (empty message `""`):
- **Public key (32 bytes):** `d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a`
- **Signature (64 bytes):** `e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b`

## Payload

- The app's `.bin` exactly as CubeIDE outputs it, padded with `0xFF` up to a multiple of 4 bytes (flash is written 4 bytes at a time; `0xFF` is what erased flash already holds).
- Word 0 must be a stack pointer inside RAM (`0x20000000`–`0x20020000`).
- Word 1 must be a reset address inside the slot named by `load_addr`.

## CRC-32

Standard CRC-32 (the zip/Ethernet one): polynomial `0x04C11DB7` reflected (`0xEDB88320`), start `0xFFFFFFFF`, final XOR `0xFFFFFFFF`. Same as Python's `zlib.crc32()`.

Check value: CRC-32 of ASCII `123456789` = `0xCBF43926`.

**Bootloader warning:** the STM32F4's built-in CRC hardware does **not** compute this variant (no bit reflection, no final XOR, works on whole words). Use a software CRC in C, and test it against `0xCBF43926` before trusting it.

## Bootloader rejects the image if

1. `magic`, `header_version` or `header_size` don't match
2. `header_crc32` is wrong
3. `payload_size` is 0, not a multiple of 4, or over 196,608
4. `load_addr` isn't the slot being written
5. *(Milestone 5)* `FLAG_SIGNED` is not set, or Ed25519 signature over `header[0..63]` fails verification against the compiled-in public key (checked on `START`, before erasing Slot B)
6. `payload_crc32` doesn't match after the payload is written and read back from flash (checked on `END`)
7. *(Milestone 5)* `SHA-256` of the payload read back from flash doesn't match `header[32..63]` (checked on `END`)
