import argparse
import hashlib
import struct
import sys
import zlib

import signing

MAGIC = b"OTA1"
HEADER_VERSION = 1
HEADER_SIZE = 128
MAX_PAYLOAD = 192 * 1024
SLOTS = {"A": 0x08010000, "B": 0x08040000}
SLOT_SIZE = {"A": 192 * 1024, "B": 256 * 1024}
RAM_START = 0x20000000
RAM_END = 0x20020000

FLAG_SIGNED = 1 << 0
SHA256_OFFSET = 32
SHA256_SIZE = 32
SIG_OFFSET = 64
SIG_SIZE = 64
SIGNED_HEADER_LEN = 64

HEADER_FIELDS = struct.Struct("<4sHHIIIII")


class ImageError(Exception):
    pass


def crc32(data):
    return zlib.crc32(data) & 0xFFFFFFFF


def sha256(data):
    return hashlib.sha256(data).digest()


def pad4(data):
    return data + b"\xFF" * (-len(data) % 4)


def check_vectors(payload, slot):
    if len(payload) < 8:
        raise ImageError("binary too small to hold a vector table")
    sp, reset = struct.unpack_from("<II", payload, 0)
    start = SLOTS[slot]
    end = start + SLOT_SIZE[slot]
    if not RAM_START <= sp <= RAM_END:
        raise ImageError(f"stack pointer 0x{sp:08X} is not in RAM")
    if not start <= reset < end:
        raise ImageError(
            f"reset address 0x{reset:08X} is not in slot {slot} "
            f"(0x{start:08X}-0x{end - 1:08X}); was the app linked for slot {slot}?"
        )


def build_image(binary, slot, fw_version, private_key=None):
    payload = pad4(binary)
    if len(payload) > MAX_PAYLOAD:
        raise ImageError(f"payload is {len(payload)} bytes, max is {MAX_PAYLOAD}")
    check_vectors(payload, slot)
    flags = FLAG_SIGNED if private_key is not None else 0
    first28 = HEADER_FIELDS.pack(
        MAGIC, HEADER_VERSION, HEADER_SIZE, fw_version,
        len(payload), crc32(payload), SLOTS[slot], flags,
    )
    first32 = first28 + struct.pack("<I", crc32(first28))
    if private_key is not None:
        header64 = first32 + sha256(payload)
        sig = signing.sign_bytes(private_key, header64)
        header = header64 + sig
    else:
        header = first32 + b"\x00" * (HEADER_SIZE - len(first32))
    return header + payload


def parse_header(header, public_key=None):
    if len(header) < HEADER_SIZE:
        raise ImageError("shorter than a header")
    magic, hver, hsize, fw_version, size, pcrc, load_addr, flags = \
        HEADER_FIELDS.unpack_from(header, 0)
    (hcrc,) = struct.unpack_from("<I", header, 28)
    if magic != MAGIC:
        raise ImageError(f"bad magic {magic!r}")
    if hver != HEADER_VERSION or hsize != HEADER_SIZE:
        raise ImageError(f"unsupported header version {hver} / size {hsize}")
    if flags & ~FLAG_SIGNED:
        raise ImageError(f"unsupported header flags 0x{flags:08X}")
    if hcrc != crc32(header[:28]):
        raise ImageError("header CRC mismatch")
    if size == 0 or size % 4 or size > MAX_PAYLOAD:
        raise ImageError(f"bad payload size {size}")
    slot = next((s for s, a in SLOTS.items() if a == load_addr), None)
    if slot is None:
        raise ImageError(f"load address 0x{load_addr:08X} is not a slot")
    signed = bool(flags & FLAG_SIGNED)
    payload_sha256 = bytes(header[SHA256_OFFSET:SHA256_OFFSET + SHA256_SIZE])
    signature = bytes(header[SIG_OFFSET:SIG_OFFSET + SIG_SIZE])
    if public_key is not None:
        if not signed:
            raise ImageError("image is not signed")
        if not signing.verify_bytes(public_key, signature, bytes(header[:SIGNED_HEADER_LEN])):
            raise ImageError("Ed25519 signature verification failed")
    return {
        "fw_version": fw_version,
        "payload_size": size,
        "payload_crc32": pcrc,
        "load_addr": load_addr,
        "slot": slot,
        "flags": flags,
        "signed": signed,
        "header_crc32": hcrc,
        "payload_sha256": payload_sha256,
        "signature": signature,
    }


def parse_image(image, public_key=None):
    info = parse_header(image, public_key=public_key)
    payload = image[HEADER_SIZE:]
    if len(payload) != info["payload_size"]:
        raise ImageError(
            f"header says {info['payload_size']} payload bytes, file has {len(payload)}"
        )
    if crc32(payload) != info["payload_crc32"]:
        raise ImageError("payload CRC mismatch")
    if info["signed"] and sha256(payload) != info["payload_sha256"]:
        raise ImageError("payload SHA-256 mismatch")
    check_vectors(payload, info["slot"])
    return info


def describe(info):
    sig_desc = (
        f"signed (sha256 {info['payload_sha256'].hex()[:12]}...)"
        if info["signed"] else "unsigned"
    )
    return (
        f"slot {info['slot']} (0x{info['load_addr']:08X}), "
        f"version {info['fw_version']}, "
        f"{info['payload_size']} bytes, "
        f"payload CRC 0x{info['payload_crc32']:08X}, "
        f"{sig_desc}"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build or inspect OTA update images.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    pack = sub.add_parser("pack", help="wrap an app .bin in an update header")
    pack.add_argument("bin")
    pack.add_argument("--slot", choices=SLOTS, required=True)
    pack.add_argument("--version", type=int, required=True)
    pack.add_argument("--key", help="Ed25519 private key PEM to sign the image")
    pack.add_argument("-o", "--out", required=True)

    info = sub.add_parser("info", help="check an image and print its header")
    info.add_argument("image")
    info.add_argument("--pubkey", help="Ed25519 public key PEM to verify signature")

    verify = sub.add_parser("verify", help="verify a signed image against a public key")
    verify.add_argument("image")
    verify.add_argument("--pubkey", required=True, help="Ed25519 public key PEM")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "pack":
            priv = signing.load_private_key(args.key) if args.key else None
            with open(args.bin, "rb") as f:
                image = build_image(f.read(), args.slot, args.version, private_key=priv)
            with open(args.out, "wb") as f:
                f.write(image)
            pub = priv.public_key() if priv is not None else None
            print(f"wrote {args.out}: {describe(parse_image(image, public_key=pub))}")
        elif args.cmd == "info":
            pub = signing.load_public_key(args.pubkey) if args.pubkey else None
            with open(args.image, "rb") as f:
                print(f"OK: {describe(parse_image(f.read(), public_key=pub))}")
        else:
            pub = signing.load_public_key(args.pubkey)
            with open(args.image, "rb") as f:
                print(f"VERIFIED: {describe(parse_image(f.read(), public_key=pub))}")
    except (ImageError, signing.SigningError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
