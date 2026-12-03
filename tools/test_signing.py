import os
import struct
import tempfile
import unittest

import package as p
import signing
import uart_protocol as up
from fake_board import FakeBoard, FakePort
from send_update import UpdateError, send_image
from test_package import fake_bin

FAST = {up.START: 0.2, up.DATA: 0.05, up.END: 0.1}


def send(board, image, public_key=None):
    return send_image(
        FakePort(board, timeout=0.002),
        image,
        timeouts=FAST,
        log=lambda m: None,
        public_key=public_key,
    )


class TestSigning(unittest.TestCase):
    def setUp(self):
        self.priv, self.pub = signing.generate_keypair()
        self.other_priv, self.other_pub = signing.generate_keypair()

    def test_rfc8032_self_test(self):
        signing.rfc8032_self_test()

    def test_keygen_pem_round_trip_and_c_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            priv_path = os.path.join(tmp, "ota_private.pem")
            pub_path = os.path.join(tmp, "ota_public.pem")
            c_path = os.path.join(tmp, "ota_pubkey.h")
            rc = signing.main([
                "keygen",
                "--out-priv", priv_path,
                "--out-pub", pub_path,
                "--out-c", c_path,
            ])
            self.assertEqual(rc, 0)

            loaded_priv = signing.load_private_key(priv_path)
            loaded_pub = signing.load_public_key(pub_path)
            sig = signing.sign_bytes(loaded_priv, b"hello stm32")
            self.assertTrue(signing.verify_bytes(loaded_pub, sig, b"hello stm32"))

            with open(c_path, "r", encoding="utf-8") as f:
                header_text = f.read()
            raw = signing.public_key_bytes(loaded_pub)
            self.assertIn("static const uint8_t OTA_PUBLIC_KEY[32]", header_text)
            for b in raw:
                self.assertIn(f"0x{b:02X}u", header_text)

    def test_signed_image_round_trip(self):
        image = p.build_image(fake_bin("B"), "B", 5, private_key=self.priv)
        info = p.parse_image(image, public_key=self.pub)
        self.assertTrue(info["signed"])
        self.assertEqual(info["flags"], p.FLAG_SIGNED)
        self.assertEqual(info["fw_version"], 5)
        self.assertEqual(info["payload_sha256"], p.sha256(image[p.HEADER_SIZE:]))

    def test_wrong_key_rejected(self):
        image = p.build_image(fake_bin("B"), "B", 5, private_key=self.priv)
        with self.assertRaisesRegex(p.ImageError, "signature"):
            p.parse_image(image, public_key=self.other_pub)

    def test_unsigned_image_rejected_when_key_required(self):
        image = p.build_image(fake_bin("B"), "B", 5)
        with self.assertRaisesRegex(p.ImageError, "not signed"):
            p.parse_image(image, public_key=self.pub)

    def test_tampered_signature_byte_rejected(self):
        image = bytearray(p.build_image(fake_bin("B"), "B", 5, private_key=self.priv))
        image[p.SIG_OFFSET] ^= 0x01
        with self.assertRaisesRegex(p.ImageError, "signature"):
            p.parse_image(bytes(image), public_key=self.pub)

    def test_tampered_sha256_byte_rejected(self):
        image = bytearray(p.build_image(fake_bin("B"), "B", 5, private_key=self.priv))
        image[p.SHA256_OFFSET] ^= 0x01
        with self.assertRaisesRegex(p.ImageError, "signature"):
            p.parse_image(bytes(image), public_key=self.pub)

    def test_tampered_header_with_recomputed_crc_rejected(self):
        # Attacker bumps fw_version and recomputes header_crc32, but cannot forge Ed25519.
        image = bytearray(p.build_image(fake_bin("B"), "B", 5, private_key=self.priv))
        struct.pack_into("<I", image, 8, 99)
        struct.pack_into("<I", image, 28, p.crc32(bytes(image[:28])))
        with self.assertRaisesRegex(p.ImageError, "signature"):
            p.parse_image(bytes(image), public_key=self.pub)

    def test_tampered_payload_with_recomputed_crc_rejected(self):
        # Attacker modifies payload and recomputes both payload_crc32 and header_crc32.
        image = bytearray(p.build_image(fake_bin("B"), "B", 5, private_key=self.priv))
        image[-1] ^= 0x01
        payload = bytes(image[p.HEADER_SIZE:])
        struct.pack_into("<I", image, 16, p.crc32(payload))
        struct.pack_into("<I", image, 28, p.crc32(bytes(image[:28])))
        with self.assertRaisesRegex(p.ImageError, "signature"):
            p.parse_image(bytes(image), public_key=self.pub)

    def test_fake_board_accepts_valid_signed_image(self):
        image = p.build_image(fake_bin("B", 2048), "B", 5, private_key=self.priv)
        board = FakeBoard(public_key=self.pub)
        stats = send(board, image, public_key=self.pub)
        self.assertEqual(stats["chunks"], 8)
        self.assertEqual(board.erases, 1)
        self.assertEqual(bytes(board.flash[:2048]), image[p.HEADER_SIZE:])

    def test_fake_board_rejects_wrong_key_without_erasing_flash(self):
        image = p.build_image(fake_bin("B", 2048), "B", 5, private_key=self.other_priv)
        board = FakeBoard(public_key=self.pub)
        with self.assertRaisesRegex(UpdateError, "BAD_SIGNATURE"):
            send(board, image)
        self.assertEqual(board.erases, 0)

    def test_fake_board_rejects_unsigned_without_erasing_flash(self):
        image = p.build_image(fake_bin("B", 2048), "B", 5)
        board = FakeBoard(public_key=self.pub)
        with self.assertRaisesRegex(UpdateError, "BAD_SIGNATURE"):
            send(board, image)
        self.assertEqual(board.erases, 0)

    def test_fake_board_rejects_sha256_mismatch_on_end(self):
        # Craft a validly-signed header whose payload_crc32 matches streamed bytes,
        # but whose payload_sha256 does not, proving END verifies SHA-256 independently.
        payload = p.pad4(fake_bin("B", 512))
        first28 = p.HEADER_FIELDS.pack(
            p.MAGIC, p.HEADER_VERSION, p.HEADER_SIZE, 5,
            len(payload), p.crc32(payload), p.SLOTS["B"], p.FLAG_SIGNED,
        )
        wrong_sha = p.sha256(b"different firmware")
        header64 = first28 + struct.pack("<I", p.crc32(first28)) + wrong_sha
        header = header64 + signing.sign_bytes(self.priv, header64)

        board = FakeBoard(public_key=self.pub)

        def reply(ftype, seq, data=b""):
            board.receive(up.encode(up.SOF_PC, ftype, seq, data))
            (f,) = up.Decoder(up.SOF_BOARD).feed(bytes(board.out))
            board.out.clear()
            return f

        self.assertEqual(reply(up.START, 0, header).type, up.ACK)
        self.assertEqual(reply(up.DATA, 0, payload[:256]).type, up.ACK)
        self.assertEqual(reply(up.DATA, 1, payload[256:]).type, up.ACK)
        end_reply = reply(up.END, 0)
        self.assertEqual((end_reply.type, end_reply.payload[1]), (up.NAK, up.BAD_SIGNATURE))

    def test_package_cli_pack_and_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            priv_path = os.path.join(tmp, "priv.pem")
            pub_path = os.path.join(tmp, "pub.pem")
            bin_path = os.path.join(tmp, "app_b.bin")
            ota_path = os.path.join(tmp, "app_b.ota")

            signing.save_private_key(self.priv, priv_path)
            signing.save_public_key(self.pub, pub_path)
            with open(bin_path, "wb") as f:
                f.write(fake_bin("B", 1024))

            self.assertEqual(
                p.main(["pack", bin_path, "--slot", "B", "--version", "5", "--key", priv_path, "-o", ota_path]),
                0,
            )
            self.assertEqual(p.main(["verify", ota_path, "--pubkey", pub_path]), 0)

            other_pub_path = os.path.join(tmp, "other_pub.pem")
            signing.save_public_key(self.other_pub, other_pub_path)
            self.assertEqual(p.main(["verify", ota_path, "--pubkey", other_pub_path]), 1)


if __name__ == "__main__":
    unittest.main()
