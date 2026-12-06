"""HTTP firmware update server for Milestone 6 (Python stdlib).

Serves a signed .ota image produced by tools/package.py over HTTP with:
  - GET  /health        liveness check
  - GET  /manifest      JSON metadata parsed directly from the .ota header
  - GET  /firmware.ota  full download (200) or byte-range chunks (206 Partial Content)
  - HEAD /firmware.ota  headers/size check with Accept-Ranges: bytes
  - POST /status        device OTA progress & confirmation reports
  - GET  /status        latest per-device status and recent event history

Contract: shared/ota_server_protocol.md
"""

import argparse
from datetime import datetime, timezone
import hashlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import sys
import threading
from urllib.parse import urlsplit

TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import package  # noqa: E402
import signing  # noqa: E402

VALID_STATES = frozenset({
    "idle",
    "checking",
    "downloading",
    "flashing",
    "flashed",
    "confirmed",
    "failed",
})
MAX_STATUS_BODY = 4096
MAX_STATUS_EVENTS = 200


def parse_range_header(header_value, total_size):
    """Parse a single HTTP Range header into an inclusive (start, end) tuple.

    Supports bytes=<start>-<end>, bytes=<start>-, and bytes=-<suffix>.
    Returns None if the range is malformed or unsatisfiable (caller sends 416).
    """
    if not header_value or total_size <= 0:
        return None
    raw = header_value.strip()
    if not raw.lower().startswith("bytes="):
        return None
    spec = raw[6:].strip()
    # Multi-range requests are not needed for OTA chunking.
    if not spec or "," in spec or "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    start_s = start_s.strip()
    end_s = end_s.strip()

    try:
        if start_s == "":
            # Suffix range: bytes=-<N>
            if not end_s:
                return None
            suffix = int(end_s)
            if suffix <= 0:
                return None
            start = max(0, total_size - suffix)
            end = total_size - 1
        elif end_s == "":
            # Open-ended range: bytes=<start>-
            start = int(start_s)
            if start < 0 or start >= total_size:
                return None
            end = total_size - 1
        else:
            start = int(start_s)
            end = int(end_s)
            if start < 0 or end < start or start >= total_size:
                return None
            end = min(end, total_size - 1)
    except ValueError:
        return None

    return start, end


class OtaImageStore:
    """Validated .ota firmware image and derived JSON manifest."""

    def __init__(self, image_bytes, public_key=None, allow_unsigned=False, source_name="<memory>"):
        self.data = bytes(image_bytes)
        self.source_name = source_name
        self.info = package.parse_image(self.data, public_key=public_key)
        if not allow_unsigned and not self.info["signed"]:
            raise package.ImageError(
                "image is unsigned; sign with tools/package.py --key or pass --allow-unsigned"
            )
        self.etag = f'"{hashlib.sha256(self.data).hexdigest()[:16]}"'
        self.manifest = {
            "fw_version": self.info["fw_version"],
            "slot": self.info["slot"],
            "load_addr": f"0x{self.info['load_addr']:08x}",
            "header_size": package.HEADER_SIZE,
            "payload_size": self.info["payload_size"],
            "image_size": len(self.data),
            "payload_crc32": f"0x{self.info['payload_crc32']:08x}",
            "payload_sha256": self.info["payload_sha256"].hex(),
            "signed": self.info["signed"],
            "signature": self.info["signature"].hex(),
            "url": "/firmware.ota",
        }

    @classmethod
    def from_file(cls, path, public_key=None, allow_unsigned=False):
        p = Path(path)
        return cls(
            p.read_bytes(),
            public_key=public_key,
            allow_unsigned=allow_unsigned,
            source_name=str(p),
        )


class StatusStore:
    """Thread-safe recorder for device OTA status events."""

    def __init__(self, max_events=MAX_STATUS_EVENTS, log_path=None, on_event=None):
        self._lock = threading.Lock()
        self._devices = {}
        self._events = []
        self._max_events = max_events
        self._log_path = Path(log_path) if log_path else None
        self._on_event = on_event

    def record(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("status body must be a JSON object")

        device_id = payload.get("device_id")
        state = payload.get("state")
        if not isinstance(device_id, str) or not device_id.strip():
            raise ValueError("missing or invalid 'device_id'")
        if not isinstance(state, str) or state not in VALID_STATES:
            raise ValueError(f"invalid 'state' (expected one of {sorted(VALID_STATES)})")

        event = {
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "device_id": device_id.strip(),
            "state": state,
        }

        for int_field in ("fw_version", "chunks_done", "chunks_total"):
            if int_field in payload and payload[int_field] is not None:
                val = payload[int_field]
                if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                    raise ValueError(f"'{int_field}' must be a non-negative integer")
                event[int_field] = val

        if "detail" in payload and payload["detail"] is not None:
            if not isinstance(payload["detail"], str):
                raise ValueError("'detail' must be a string")
            event["detail"] = payload["detail"]

        with self._lock:
            self._devices[event["device_id"]] = event
            self._events.append(event)
            if len(self._events) > self._max_events:
                del self._events[:-self._max_events]
            if self._log_path is not None:
                with self._log_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(event) + "\n")

        if self._on_event is not None:
            self._on_event(event)
        return event

    def snapshot(self):
        with self._lock:
            return {
                "devices": dict(self._devices),
                "events": list(self._events),
            }


def _make_handler(image_store, status_store, quiet):
    class OtaRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            if not quiet:
                super().log_message(fmt, *args)

        def _send_json(self, status, obj):
            body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _serve_firmware(self, send_body):
            data = image_store.data
            total = len(data)
            range_header = self.headers.get("Range")

            if range_header is None:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", image_store.etag)
                self.send_header("Content-Length", str(total))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                if send_body:
                    self.wfile.write(data)
                return

            parsed = parse_range_header(range_header, total)
            if parsed is None:
                body = json.dumps({"error": "range not satisfiable"}).encode("utf-8")
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if send_body:
                    self.wfile.write(body)
                return

            start, end = parsed
            chunk = data[start:end + 1]
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", image_store.etag)
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            if send_body:
                self.wfile.write(chunk)

        def do_HEAD(self):
            path = urlsplit(self.path).path
            if path == "/firmware.ota":
                self._serve_firmware(send_body=False)
            elif path in ("/manifest", "/health", "/status"):
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/json")
                self.send_header("Connection", "close")
                self.end_headers()
            else:
                self.send_response(HTTPStatus.NOT_FOUND)
                self.send_header("Connection", "close")
                self.end_headers()

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/health":
                self._send_json(HTTPStatus.OK, {
                    "ok": True,
                    "fw_version": image_store.info["fw_version"],
                    "image_size": len(image_store.data),
                    "signed": image_store.info["signed"],
                })
            elif path == "/manifest":
                self._send_json(HTTPStatus.OK, image_store.manifest)
            elif path == "/firmware.ota":
                self._serve_firmware(send_body=True)
            elif path == "/status":
                self._send_json(HTTPStatus.OK, status_store.snapshot())
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self):
            path = urlsplit(self.path).path
            if path != "/status":
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                return

            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                self._send_json(HTTPStatus.LENGTH_REQUIRED, {"error": "Content-Length required"})
                return
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid Content-Length"})
                return
            if length < 0 or length > MAX_STATUS_BODY:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "body too large"})
                return

            raw_body = self.rfile.read(length)
            try:
                payload = json.loads(raw_body.decode("utf-8"))
                status_store.record(payload)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.OK, {"ok": True})

    return OtaRequestHandler


def create_server(image_store, host="0.0.0.0", port=8080, status_store=None, quiet=False):
    if status_store is None:
        status_store = StatusStore()
    handler = _make_handler(image_store, status_store, quiet=quiet)
    server = ThreadingHTTPServer((host, port), handler)
    server.image_store = image_store
    server.status_store = status_store
    return server


def detect_lan_ip():
    """Best-effort local LAN IP for displaying the URL to put in ESP32 secrets.h."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def format_status_event(event):
    parts = [f"[{event['timestamp']}]", event["device_id"], f"state={event['state']}"]
    if "fw_version" in event:
        parts.append(f"v{event['fw_version']}")
    if "chunks_done" in event and "chunks_total" in event:
        parts.append(f"chunks={event['chunks_done']}/{event['chunks_total']}")
    if "detail" in event and event["detail"]:
        parts.append(f"detail={event['detail']!r}")
    return " ".join(parts)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Serve a signed .ota image over HTTP with byte-range and status support."
    )
    parser.add_argument("image", help="path to packaged .ota image")
    parser.add_argument("--host", default="0.0.0.0", help="bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8080, help="TCP port (default: 8080)")
    parser.add_argument(
        "--pubkey",
        help="Ed25519 public key PEM to verify the image signature on startup",
    )
    parser.add_argument(
        "--allow-unsigned",
        action="store_true",
        help="allow serving unsigned M3/M4 images (disabled by default)",
    )
    parser.add_argument(
        "--status-log",
        help="optional path to append device status events as JSONL",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="suppress per-request HTTP access logs",
    )
    args = parser.parse_args(argv)

    try:
        pub = signing.load_public_key(args.pubkey) if args.pubkey else None
        store = OtaImageStore.from_file(
            args.image,
            public_key=pub,
            allow_unsigned=args.allow_unsigned,
        )
    except (package.ImageError, signing.SigningError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    status_store = StatusStore(
        log_path=args.status_log,
        on_event=lambda ev: print(f"STATUS {format_status_event(ev)}", flush=True),
    )
    server = create_server(
        store,
        host=args.host,
        port=args.port,
        status_store=status_store,
        quiet=args.quiet,
    )

    display_host = detect_lan_ip() if args.host == "0.0.0.0" else args.host
    bound_port = server.server_address[1]
    print(f"Serving {args.image}: {package.describe(store.info)}", flush=True)
    print(f"  Manifest: http://{display_host}:{bound_port}/manifest", flush=True)
    print(f"  Firmware: http://{display_host}:{bound_port}/firmware.ota", flush=True)
    print(f"  Status:   http://{display_host}:{bound_port}/status", flush=True)
    print("Press Ctrl+C to stop.", flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping OTA server.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
