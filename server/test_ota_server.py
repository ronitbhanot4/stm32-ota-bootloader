import json
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

SERVER_DIR = Path(__file__).resolve().parent
TOOLS_DIR = SERVER_DIR.parent / "tools"
for p in (SERVER_DIR, TOOLS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import fake_board  # noqa: E402
import ota_server  # noqa: E402
import package  # noqa: E402
import signing  # noqa: E402
import uart_protocol as up  # noqa: E402
import wifi_relay  # noqa: E402

FAST_TIMEOUTS = {up.START: 0.2, up.DATA: 0.2, up.END: 0.2}


def fake_app(slot="B", size=4300, fill=0x5A):
    base = package.SLOTS[slot]
    body = bytes((fill + i) & 0xFF for i in range(size - 8))
    return struct.pack("<II", 0x20020000, base | 0x201) + body


class TestRangeParser(unittest.TestCase):
    def test_valid_ranges(self):
        self.assertEqual(ota_server.parse_range_header("bytes=0-127", 1000), (0, 127))
        self.assertEqual(ota_server.parse_range_header("bytes=128-999", 1000), (128, 999))
        self.assertEqual(ota_server.parse_range_header("bytes=500-5000", 1000), (500, 999))
        self.assertEqual(ota_server.parse_range_header("bytes=900-", 1000), (900, 999))
        self.assertEqual(ota_server.parse_range_header("bytes=-16", 1000), (984, 999))
        self.assertEqual(ota_server.parse_range_header("bytes=-5000", 1000), (0, 999))

    def test_invalid_ranges(self):
        for bad in (
            "",
            "items=0-10",
            "bytes=1000-1010",
            "bytes=1000-",
            "bytes=50-10",
            "bytes=-0",
            "bytes=0-10,20-30",
            "bytes=abc-def",
            "bytes=-",
        ):
            self.assertIsNone(ota_server.parse_range_header(bad, 1000), msg=bad)


class TestOtaServerHTTP(unittest.TestCase):
    def setUp(self):
        self.priv, self.pub = signing.generate_keypair()
        self.image = package.build_image(
            fake_app("B", size=4300), "B", fw_version=7, private_key=self.priv
        )
        self.store = ota_server.OtaImageStore(self.image, public_key=self.pub)
        self.server = ota_server.create_server(
            self.store, host="127.0.0.1", port=0, quiet=True
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_unsigned_rejected_by_default_and_allowed_with_flag(self):
        unsigned = package.build_image(fake_app("B", size=512), "B", fw_version=1)
        with self.assertRaises(package.ImageError):
            ota_server.OtaImageStore(unsigned)
        allowed = ota_server.OtaImageStore(unsigned, allow_unsigned=True)
        self.assertFalse(allowed.manifest["signed"])

    def test_wrong_pubkey_rejected_at_startup(self):
        _, wrong_pub = signing.generate_keypair()
        with self.assertRaises(package.ImageError):
            ota_server.OtaImageStore(self.image, public_key=wrong_pub)

    def test_health_and_manifest(self):
        with urlopen(f"{self.base}/health") as resp:
            self.assertEqual(resp.status, 200)
            health = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(health["ok"])
        self.assertEqual(health["fw_version"], 7)
        self.assertEqual(health["image_size"], len(self.image))

        with urlopen(f"{self.base}/manifest") as resp:
            self.assertEqual(resp.status, 200)
            manifest = json.loads(resp.read().decode("utf-8"))

        parsed = package.parse_image(self.image, public_key=self.pub)
        self.assertEqual(manifest["fw_version"], 7)
        self.assertEqual(manifest["slot"], "B")
        self.assertEqual(manifest["load_addr"], "0x08040000")
        self.assertEqual(manifest["header_size"], 128)
        self.assertEqual(manifest["payload_size"], parsed["payload_size"])
        self.assertEqual(manifest["image_size"], len(self.image))
        self.assertEqual(manifest["payload_crc32"], f"0x{parsed['payload_crc32']:08x}")
        self.assertEqual(manifest["payload_sha256"], parsed["payload_sha256"].hex())
        self.assertEqual(manifest["signature"], parsed["signature"].hex())
        self.assertTrue(manifest["signed"])
        self.assertEqual(manifest["url"], "/firmware.ota")

    def test_full_download_and_head(self):
        head_req = Request(f"{self.base}/firmware.ota", method="HEAD")
        with urlopen(head_req) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers["Accept-Ranges"], "bytes")
            self.assertEqual(int(resp.headers["Content-Length"]), len(self.image))
            self.assertEqual(resp.read(), b"")

        with urlopen(f"{self.base}/firmware.ota") as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers["Accept-Ranges"], "bytes")
            self.assertEqual(resp.read(), self.image)

    def test_byte_range_requests_and_416(self):
        req = Request(f"{self.base}/firmware.ota", headers={"Range": "bytes=0-127"})
        with urlopen(req) as resp:
            self.assertEqual(resp.status, 206)
            self.assertEqual(
                resp.headers["Content-Range"], f"bytes 0-127/{len(self.image)}"
            )
            self.assertEqual(resp.read(), self.image[:128])

        # Range extending past EOF is clamped to last byte.
        start = len(self.image) - 200
        req2 = Request(
            f"{self.base}/firmware.ota",
            headers={"Range": f"bytes={start}-{len(self.image) + 500}"},
        )
        with urlopen(req2) as resp:
            self.assertEqual(resp.status, 206)
            self.assertEqual(
                resp.headers["Content-Range"],
                f"bytes {start}-{len(self.image) - 1}/{len(self.image)}",
            )
            self.assertEqual(resp.read(), self.image[start:])

        # Out-of-bounds range returns 416.
        bad_req = Request(
            f"{self.base}/firmware.ota",
            headers={"Range": f"bytes={len(self.image)}-"},
        )
        with self.assertRaises(HTTPError) as ctx:
            urlopen(bad_req)
        try:
            self.assertEqual(ctx.exception.code, 416)
            self.assertEqual(
                ctx.exception.headers["Content-Range"], f"bytes */{len(self.image)}"
            )
        finally:
            ctx.exception.close()

    def test_status_post_get_and_validation(self):
        body = json.dumps({
            "device_id": "xiao-01",
            "state": "flashing",
            "fw_version": 7,
            "chunks_done": 10,
            "chunks_total": 17,
            "detail": "in progress",
        }).encode("utf-8")
        req = Request(
            f"{self.base}/status",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])

        with urlopen(f"{self.base}/status") as resp:
            snap = json.loads(resp.read().decode("utf-8"))
        self.assertIn("xiao-01", snap["devices"])
        self.assertEqual(snap["devices"]["xiao-01"]["state"], "flashing")
        self.assertEqual(len(snap["events"]), 1)

        # Invalid state -> 400
        bad_req = Request(
            f"{self.base}/status",
            data=json.dumps({"device_id": "xiao-01", "state": "bogus"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as ctx:
            urlopen(bad_req)
        try:
            self.assertEqual(ctx.exception.code, 400)
        finally:
            ctx.exception.close()

        # Unknown path -> 404
        with self.assertRaises(HTTPError) as ctx2:
            urlopen(f"{self.base}/nope")
        try:
            self.assertEqual(ctx2.exception.code, 404)
        finally:
            ctx2.exception.close()

    def test_status_log_jsonl_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "status.jsonl"
            s = ota_server.StatusStore(log_path=log_file)
            s.record({"device_id": "xiao-01", "state": "confirmed", "fw_version": 7})
            lines = log_file.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0])["state"], "confirmed")


class TestEndToEndWifiRelay(unittest.TestCase):
    def setUp(self):
        self.priv, self.pub = signing.generate_keypair()
        self.raw_app = fake_app("B", size=4300)
        self.image = package.build_image(
            self.raw_app, "B", fw_version=9, private_key=self.priv
        )
        self.store = ota_server.OtaImageStore(self.image, public_key=self.pub)
        self.server = ota_server.create_server(
            self.store, host="127.0.0.1", port=0, quiet=True
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_happy_path_signed_http_range_to_fake_board(self):
        board = fake_board.FakeBoard(public_key=self.pub)
        stats = wifi_relay.relay_update(
            self.base,
            fake_board.FakePort(board),
            device_id="xiao-e2e",
            timeouts=FAST_TIMEOUTS,
            log=lambda _: None,
        )
        self.assertEqual(stats["fw_version"], 9)
        self.assertEqual(stats["uart_retries"], 0)
        self.assertEqual(board.erases, 1)
        self.assertEqual(bytes(board.flash[:len(self.raw_app)]), self.raw_app)

        snap = self.server.status_store.snapshot()
        states = [e["state"] for e in snap["events"]]
        self.assertEqual(states, ["checking", "downloading", "flashing", "flashed"])
        self.assertEqual(snap["devices"]["xiao-e2e"]["state"], "flashed")

    def test_http_dropout_resumes_and_uart_faults_recover(self):
        # Drop the 2nd payload HTTP range fetch once, drop UART ACK on seq 5,
        # corrupt UART DATA seq 9, and inject UART junk bytes.
        dropped_once = {"done": False}

        def flaky_fetcher(path, start, end):
            if start == 128 + 1024 and not dropped_once["done"]:
                dropped_once["done"] = True
                raise OSError("simulated Wi-Fi dropout")
            req = Request(
                f"{self.base}{path}",
                headers={"Range": f"bytes={start}-{end}"},
                method="GET",
            )
            with urlopen(req, timeout=5.0) as resp:
                return resp.status, resp.read()

        board = fake_board.FakeBoard(
            drop_ack=[5], corrupt=[9], junk=True, public_key=self.pub
        )
        stats = wifi_relay.relay_update(
            self.base,
            fake_board.FakePort(board),
            device_id="xiao-flaky",
            timeouts=FAST_TIMEOUTS,
            log=lambda _: None,
            range_fetcher=flaky_fetcher,
        )
        self.assertTrue(dropped_once["done"])
        self.assertEqual(stats["uart_retries"], 2)
        self.assertEqual(bytes(board.flash[:len(self.raw_app)]), self.raw_app)
        self.assertEqual(
            self.server.status_store.snapshot()["devices"]["xiao-flaky"]["state"],
            "flashed",
        )

    def test_wrong_key_rejected_by_board_and_reported_as_failed(self):
        _, other_pub = signing.generate_keypair()
        board = fake_board.FakeBoard(public_key=other_pub)
        with self.assertRaises(Exception) as ctx:
            wifi_relay.relay_update(
                self.base,
                fake_board.FakePort(board),
                device_id="xiao-badkey",
                timeouts=FAST_TIMEOUTS,
                log=lambda _: None,
            )
        self.assertIn("BAD_SIGNATURE", str(ctx.exception))
        self.assertEqual(board.erases, 0)
        latest = self.server.status_store.snapshot()["devices"]["xiao-badkey"]
        self.assertEqual(latest["state"], "failed")
        self.assertIn("BAD_SIGNATURE", latest["detail"])


if __name__ == "__main__":
    unittest.main()
