"""Host-side Wi-Fi-to-UART OTA relay (mirrors esp32/ota_client/ota_client.ino).

Downloads a signed .ota image from server/ota_server.py in 1 KB HTTP byte-range
chunks, streams it to a real STM32 (via --port) or FakeBoard (via --fake) using
shared/uart_protocol.md v1 frames, and reports status to POST /status.

Useful for testing the full Milestone 6 pipeline end-to-end on a PC before
flashing the XIAO ESP32-C3 or before STM32 USART1 is wired.
"""

import argparse
import json
import math
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import package  # noqa: E402
import send_update  # noqa: E402
import signing  # noqa: E402
import uart_protocol as up  # noqa: E402

HTTP_RANGE_CHUNK = 1024  # 4 x 256-byte UART DATA frames
HTTP_RETRIES = 5


class RelayError(Exception):
    pass


def http_get_json(base_url, path, timeout=5.0):
    req = Request(f"{base_url.rstrip('/')}{path}", method="GET")
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_post_status(base_url, payload, timeout=5.0):
    body = json.dumps(payload).encode("utf-8")
    req = Request(
        f"{base_url.rstrip('/')}/status",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=timeout) as resp:
        return resp.status


def http_get_range(base_url, path, start, end, timeout=5.0, fetcher=None):
    """Fetch inclusive byte range [start, end] with retry/resume semantics."""
    expected = end - start + 1
    last_err = None
    for attempt in range(1, HTTP_RETRIES + 1):
        try:
            if fetcher is not None:
                status, data = fetcher(path, start, end)
            else:
                req = Request(
                    f"{base_url.rstrip('/')}{path}",
                    headers={"Range": f"bytes={start}-{end}"},
                    method="GET",
                )
                with urlopen(req, timeout=timeout) as resp:
                    status = resp.status
                    data = resp.read()
            if status != 206:
                raise RelayError(f"expected HTTP 206 for range {start}-{end}, got {status}")
            if len(data) != expected:
                raise RelayError(
                    f"short range read for {start}-{end}: got {len(data)}, expected {expected}"
                )
            return data
        except (HTTPError, URLError, OSError, RelayError) as exc:
            last_err = exc
            if attempt < HTTP_RETRIES:
                continue
    raise RelayError(f"HTTP range {start}-{end} failed after {HTTP_RETRIES} tries: {last_err}")


def relay_update(
    base_url,
    port,
    device_id="host-relay",
    http_chunk_size=HTTP_RANGE_CHUNK,
    timeouts=send_update.TIMEOUTS,
    log=print,
    range_fetcher=None,
):
    """Run one complete HTTP-Range -> UART OTA update and report status."""
    if http_chunk_size <= 0 or http_chunk_size % up.MAX_CHUNK != 0:
        raise ValueError("http_chunk_size must be a positive multiple of 256")

    def report(state, fw_version=None, chunks_done=None, chunks_total=None, detail=""):
        payload = {"device_id": device_id, "state": state}
        if fw_version is not None:
            payload["fw_version"] = fw_version
        if chunks_done is not None:
            payload["chunks_done"] = chunks_done
        if chunks_total is not None:
            payload["chunks_total"] = chunks_total
        if detail:
            payload["detail"] = detail
        try:
            http_post_status(base_url, payload)
        except Exception as exc:
            log(f"warning: failed to post status ({state}): {exc}")

    fw_version = None
    chunks_done = 0
    chunks_total = None
    started = time.monotonic()

    try:
        report("checking", detail="fetching manifest")
        manifest = http_get_json(base_url, "/manifest")
        fw_version = int(manifest["fw_version"])
        header_size = int(manifest["header_size"])
        payload_size = int(manifest["payload_size"])
        image_size = int(manifest["image_size"])
        fw_url = manifest.get("url", "/firmware.ota")

        if header_size != package.HEADER_SIZE or image_size != header_size + payload_size:
            raise RelayError("manifest sizes do not match image_format v1")

        chunks_total = math.ceil(payload_size / up.MAX_CHUNK)
        report(
            "downloading",
            fw_version=fw_version,
            chunks_done=0,
            chunks_total=chunks_total,
            detail=f"slot {manifest.get('slot', '?')} ({payload_size} bytes)",
        )

        # Step 1: fetch 128-byte header and send UART START.
        header = http_get_range(
            base_url, fw_url, 0, header_size - 1, fetcher=range_fetcher
        )
        decoder = up.Decoder(up.SOF_BOARD)
        port.reset_input_buffer()

        uart_retries = send_update.transact(
            port, decoder, up.START, 0, header, timeouts, log
        ) - 1

        report(
            "flashing",
            fw_version=fw_version,
            chunks_done=0,
            chunks_total=chunks_total,
            detail="START accepted, streaming payload",
        )

        # Step 2: pull HTTP range windows and stream 256-byte UART DATA frames.
        http_requests = 1
        offset = 0
        while offset < payload_size:
            window = min(http_chunk_size, payload_size - offset)
            range_start = header_size + offset
            range_end = range_start + window - 1
            block = http_get_range(
                base_url, fw_url, range_start, range_end, fetcher=range_fetcher
            )
            http_requests += 1

            pos = 0
            while pos < len(block):
                chunk = block[pos:pos + up.MAX_CHUNK]
                seq = (offset + pos) // up.MAX_CHUNK
                uart_retries += send_update.transact(
                    port, decoder, up.DATA, seq, chunk, timeouts, log
                ) - 1
                chunks_done = seq + 1
                pos += len(chunk)

            offset += window

        # Step 3: send UART END so STM32 verifies CRC-32 + SHA-256 and writes PENDING metadata.
        uart_retries += send_update.transact(
            port, decoder, up.END, 0, b"", timeouts, log
        ) - 1

        elapsed = time.monotonic() - started
        report(
            "flashed",
            fw_version=fw_version,
            chunks_done=chunks_done,
            chunks_total=chunks_total,
            detail=f"END ACKed in {elapsed:.1f}s ({http_requests} HTTP ranges, {uart_retries} UART retries)",
        )
        return {
            "fw_version": fw_version,
            "chunks": chunks_total,
            "http_requests": http_requests,
            "uart_retries": uart_retries,
            "seconds": elapsed,
        }
    except Exception as exc:
        report(
            "failed",
            fw_version=fw_version,
            chunks_done=chunks_done,
            chunks_total=chunks_total,
            detail=str(exc),
        )
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Pull an .ota image via HTTP Range requests and flash over UART."
    )
    parser.add_argument("server_url", help="base URL, e.g. http://127.0.0.1:8080")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--port", help="serial port, e.g. COM3")
    where.add_argument("--fake", action="store_true", help="flash a simulated FakeBoard")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--device-id", default="host-relay")
    parser.add_argument("--pubkey", help="Ed25519 public key PEM for --fake board")
    parser.add_argument("--drop-ack", type=int, nargs="*", default=[])
    parser.add_argument("--corrupt", type=int, nargs="*", default=[])
    parser.add_argument("--junk", action="store_true")
    args = parser.parse_args(argv)

    try:
        pub = signing.load_public_key(args.pubkey) if args.pubkey else None
        port = send_update.open_port(args, public_key=pub)
        try:
            stats = relay_update(args.server_url, port, device_id=args.device_id)
        finally:
            port.close()
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(
        f"done: v{stats['fw_version']} ({stats['chunks']} UART chunks, "
        f"{stats['http_requests']} HTTP ranges, {stats['uart_retries']} UART retries, "
        f"{stats['seconds']:.2f} s)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
