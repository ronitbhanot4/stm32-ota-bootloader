import hashlib
import struct
import sys
import time
import zlib
from pathlib import Path

import serial
import signing
from uart_protocol import encode, Decoder, SOF_PC, SOF_BOARD
from uart_protocol import START, DATA, END, ACK, NAK

image = bytearray(Path(sys.argv[1]).read_bytes())
assert len(image) > 128
size = struct.unpack_from("<I", image, 12)[0]
assert len(image) == 128 + size
assert size % 4 == 0

original_digest = bytes(image[32:64])
image[-1] ^= 1
payload = bytes(image[128:])

struct.pack_into("<I", image, 16, zlib.crc32(payload))
struct.pack_into("<I", image, 28, zlib.crc32(image[:28]))

key = signing.load_private_key("keys/ota_private.pem")
image[64:128] = signing.sign_bytes(key, bytes(image[:64]))

assert hashlib.sha256(payload).digest() != original_digest
assert signing.verify_bytes(
    key.public_key(), bytes(image[64:128]), bytes(image[:64])
)

decoder = Decoder(SOF_BOARD)

with serial.Serial(sys.argv[2], 115200,
                   timeout=0.1, write_timeout=2) as port:
    port.reset_input_buffer()

    def exchange(ftype, seq, data, timeout):
        port.write(encode(SOF_PC, ftype, seq, data))
        port.flush()
        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline:
            for reply in decoder.feed(port.read(256)):
                if not reply.ok or reply.seq != seq:
                    continue
                if not reply.payload or reply.payload[0] != ftype:
                    continue
                if reply.type in (ACK, NAK):
                    return reply

        raise AssertionError(f"No reply: type={ftype}, seq={seq}")

    reply = exchange(START, 0, bytes(image[:128]), 15)
    assert reply.type == ACK and reply.payload == bytes([START]), reply
    print("PASS: board accepted the validly signed test header")

    chunks = 0
    for offset in range(0, size, 256):
        seq = offset // 256
        reply = exchange(DATA, seq, payload[offset:offset + 256], 1)
        assert reply.type == ACK and reply.payload == bytes([DATA]), reply
        chunks += 1

    print(f"PASS: board accepted all {chunks} DATA chunks")

    reply = exchange(END, 0, b"", 3)
    assert reply.type == NAK and reply.payload == bytes([END, 9]), reply
    print("PASS: board rejected END with BAD_SIGNATURE for SHA-256 mismatch")
