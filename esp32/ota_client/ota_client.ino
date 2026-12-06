/*
 * Seeed XIAO ESP32-C3 Wi-Fi OTA Client (Milestone 6)
 *
 * Downloads a signed .ota image from server/ota_server.py in 1 KB HTTP
 * byte-range chunks, relays it to the STM32 NUCLEO-F411RE bootloader over
 * USART1 using shared/uart_protocol.md v1 frames, and posts progress/results
 * to POST /status.
 *
 * Wiring (same as esp32/esp32_uart_test):
 *   XIAO D6 (GPIO21, Serial1 TX) -> STM32 PA10 (USART1_RX)
 *   XIAO D7 (GPIO20, Serial1 RX) <- STM32 PA9  (USART1_TX)
 *   GND                          -- GND
 *
 * Setup:
 *   1. Copy secrets.example.h to secrets.h and set Wi-Fi + server IP.
 *   2. Flash to Seeed XIAO ESP32-C3 (FQBN: esp32:esp32:XIAO_ESP32C3).
 *   3. Hold STM32 blue USER button and press RESET to enter bootloader update mode.
 *   4. Open Serial Monitor at 115200 baud and type 'u' to run an OTA update.
 */

#include <WiFi.h>
#include <HTTPClient.h>
#include <WiFiClient.h>

#if __has_include("secrets.h")
#include "secrets.h"
#else
#include "secrets.example.h"
#warning "Using secrets.example.h placeholders; create esp32/ota_client/secrets.h before flashing."
#endif

#include "uart_proto.h"

static constexpr int      STM32_UART_RX_PIN    = 20;     // XIAO D7 <- STM32 PA9
static constexpr int      STM32_UART_TX_PIN    = 21;     // XIAO D6 -> STM32 PA10
static constexpr uint32_t STM32_UART_BAUD      = 115200;

static constexpr size_t   OTA_HEADER_SIZE      = 128u;
static constexpr uint32_t OTA_MAX_PAYLOAD      = 192u * 1024u;
static constexpr size_t   HTTP_RANGE_WINDOW    = 1024u;  // 4 x 256-byte UART chunks
static constexpr uint8_t  HTTP_MAX_RETRIES     = 5u;
static constexpr uint32_t HTTP_TIMEOUT_MS      = 5000u;
static constexpr uint32_t WIFI_CONNECT_MS      = 15000u;
static constexpr uint32_t CONFIRM_LISTEN_MS    = 15000u;

// Set to true to automatically attempt an update immediately after Wi-Fi connects.
static constexpr bool     AUTO_UPDATE_ON_BOOT  = false;
// Set to true only for negative/legacy unsigned testing (STM32 still rejects unsigned in M5+).
static constexpr bool     ALLOW_UNSIGNED_IMAGE = false;

static uint8_t g_http_buf[HTTP_RANGE_WINDOW];

struct OtaManifest {
    uint32_t fw_version;
    uint32_t header_size;
    uint32_t payload_size;
    uint32_t image_size;
    bool     signed_flag;
    String   slot;
    String   url;
};

static String build_url(const String &path)
{
    String url = "http://";
    url += OTA_SERVER_HOST;
    url += ":";
    url += String(OTA_SERVER_PORT);
    if (!path.startsWith("/")) {
        url += "/";
    }
    url += path;
    return url;
}

static bool ensure_wifi()
{
    if (WiFi.status() == WL_CONNECTED) {
        return true;
    }

    Serial.printf("[WiFi] Connecting to %s", WIFI_SSID);
    WiFi.mode(WIFI_STA);
    WiFi.disconnect(false);
    delay(50);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

    uint32_t start = millis();
    while (WiFi.status() != WL_CONNECTED && (millis() - start) < WIFI_CONNECT_MS) {
        delay(250);
        Serial.print(".");
    }
    Serial.println();

    if (WiFi.status() != WL_CONNECTED) {
        Serial.println("[WiFi] Connection failed");
        return false;
    }

    Serial.printf("[WiFi] Connected, IP=%s RSSI=%d dBm\n",
                  WiFi.localIP().toString().c_str(), WiFi.RSSI());
    return true;
}

static String json_escape(const String &in)
{
    String out;
    out.reserve(in.length() + 8);
    for (size_t i = 0; i < in.length(); i++) {
        char c = in[i];
        if (c == '"' || c == '\\') {
            out += '\\';
            out += c;
        } else if (c == '\n') {
            out += "\\n";
        } else if (c == '\r') {
            out += "\\r";
        } else if (static_cast<uint8_t>(c) >= 0x20u) {
            out += c;
        }
    }
    return out;
}

static bool json_find_value_start(const String &json, const char *key, int *out_pos)
{
    String needle = "\"";
    needle += key;
    needle += "\"";
    int idx = json.indexOf(needle);
    if (idx < 0) {
        return false;
    }
    int colon = json.indexOf(':', idx + needle.length());
    if (colon < 0) {
        return false;
    }
    int pos = colon + 1;
    while (pos < static_cast<int>(json.length()) &&
           (json[pos] == ' ' || json[pos] == '\t' || json[pos] == '\r' || json[pos] == '\n')) {
        pos++;
    }
    *out_pos = pos;
    return pos < static_cast<int>(json.length());
}

static bool json_get_uint32(const String &json, const char *key, uint32_t *out)
{
    int pos = 0;
    if (!json_find_value_start(json, key, &pos)) {
        return false;
    }
    if (json[pos] < '0' || json[pos] > '9') {
        return false;
    }
    uint32_t val = 0;
    while (pos < static_cast<int>(json.length()) && json[pos] >= '0' && json[pos] <= '9') {
        val = val * 10u + static_cast<uint32_t>(json[pos] - '0');
        pos++;
    }
    *out = val;
    return true;
}

static bool json_get_bool(const String &json, const char *key, bool *out)
{
    int pos = 0;
    if (!json_find_value_start(json, key, &pos)) {
        return false;
    }
    if (json.substring(pos, pos + 4) == "true") {
        *out = true;
        return true;
    }
    if (json.substring(pos, pos + 5) == "false") {
        *out = false;
        return true;
    }
    return false;
}

static bool json_get_string(const String &json, const char *key, String *out)
{
    int pos = 0;
    if (!json_find_value_start(json, key, &pos) || json[pos] != '"') {
        return false;
    }
    int end = json.indexOf('"', pos + 1);
    if (end < 0) {
        return false;
    }
    *out = json.substring(pos + 1, end);
    return true;
}

static void post_status(const char *state,
                        int32_t fw_version,
                        int32_t chunks_done,
                        int32_t chunks_total,
                        const String &detail)
{
    if (!ensure_wifi()) {
        return;
    }

    String body = "{\"device_id\":\"";
    body += json_escape(OTA_DEVICE_ID);
    body += "\",\"state\":\"";
    body += state;
    body += "\"";
    if (fw_version >= 0) {
        body += ",\"fw_version\":";
        body += String(fw_version);
    }
    if (chunks_done >= 0) {
        body += ",\"chunks_done\":";
        body += String(chunks_done);
    }
    if (chunks_total >= 0) {
        body += ",\"chunks_total\":";
        body += String(chunks_total);
    }
    if (detail.length() > 0) {
        body += ",\"detail\":\"";
        body += json_escape(detail);
        body += "\"";
    }
    body += "}";

    WiFiClient client;
    HTTPClient http;
    http.setTimeout(HTTP_TIMEOUT_MS);
    if (!http.begin(client, build_url("/status"))) {
        return;
    }
    http.addHeader("Content-Type", "application/json");
    int code = http.POST(body);
    if (code != 200) {
        Serial.printf("[HTTP] POST /status (%s) -> %d\n", state, code);
    }
    http.end();
}

static bool fetch_manifest(OtaManifest *out, String *err)
{
    if (!ensure_wifi()) {
        *err = "Wi-Fi not connected";
        return false;
    }

    WiFiClient client;
    HTTPClient http;
    http.setTimeout(HTTP_TIMEOUT_MS);
    if (!http.begin(client, build_url("/manifest"))) {
        *err = "HTTP begin(/manifest) failed";
        return false;
    }

    int code = http.GET();
    if (code != 200) {
        *err = "GET /manifest returned HTTP " + String(code);
        http.end();
        return false;
    }

    String body = http.getString();
    http.end();

    bool ok = json_get_uint32(body, "fw_version", &out->fw_version)
           && json_get_uint32(body, "header_size", &out->header_size)
           && json_get_uint32(body, "payload_size", &out->payload_size)
           && json_get_uint32(body, "image_size", &out->image_size)
           && json_get_bool(body, "signed", &out->signed_flag)
           && json_get_string(body, "slot", &out->slot)
           && json_get_string(body, "url", &out->url);

    if (!ok) {
        *err = "manifest missing required fields";
        return false;
    }
    if (out->header_size != OTA_HEADER_SIZE ||
        out->payload_size == 0u ||
        out->payload_size > OTA_MAX_PAYLOAD ||
        (out->payload_size % 4u) != 0u ||
        out->image_size != out->header_size + out->payload_size) {
        *err = "manifest sizes invalid";
        return false;
    }
    if (!ALLOW_UNSIGNED_IMAGE && !out->signed_flag) {
        *err = "manifest reports unsigned image";
        return false;
    }
    return true;
}

static bool http_get_range(const String &path,
                           uint32_t start,
                           uint32_t end,
                           uint8_t *dst,
                           size_t expected_len,
                           String *err)
{
    char range_hdr[48];
    snprintf(range_hdr, sizeof(range_hdr), "bytes=%lu-%lu",
             static_cast<unsigned long>(start),
             static_cast<unsigned long>(end));

    for (uint8_t attempt = 1u; attempt <= HTTP_MAX_RETRIES; attempt++) {
        if (!ensure_wifi()) {
            *err = "Wi-Fi lost during download";
            delay(500);
            continue;
        }

        WiFiClient client;
        HTTPClient http;
        http.setTimeout(HTTP_TIMEOUT_MS);
        if (!http.begin(client, build_url(path))) {
            *err = "HTTP begin failed";
            delay(250);
            continue;
        }

        http.addHeader("Range", range_hdr);
        int code = http.GET();
        if (code == 206) {
            WiFiClient *stream = http.getStreamPtr();
            size_t got = 0;
            uint32_t deadline = millis() + HTTP_TIMEOUT_MS;
            while (got < expected_len && static_cast<int32_t>(deadline - millis()) > 0) {
                int avail = stream->available();
                if (avail > 0) {
                    size_t to_read = expected_len - got;
                    if (static_cast<size_t>(avail) < to_read) {
                        to_read = static_cast<size_t>(avail);
                    }
                    int n = stream->readBytes(dst + got, to_read);
                    if (n > 0) {
                        got += static_cast<size_t>(n);
                        deadline = millis() + HTTP_TIMEOUT_MS;
                    }
                } else if (!stream->connected()) {
                    break;
                } else {
                    delay(1);
                }
            }
            http.end();

            if (got == expected_len) {
                return true;
            }
            *err = "short HTTP range body (" + String(got) + "/" + String(expected_len) + ")";
        } else {
            *err = "HTTP range " + String(range_hdr) + " returned " + String(code);
            http.end();
        }

        Serial.printf("[HTTP] %s, retry %u/%u\n", err->c_str(), attempt, HTTP_MAX_RETRIES);
        delay(300);
    }

    return false;
}

static void drain_stm32_uart()
{
    while (Serial1.available() > 0) {
        Serial1.read();
    }
}

static void listen_for_boot_confirmation(uint32_t fw_version, uint32_t total_chunks)
{
    Serial.printf("[OTA] Watching USART1 for STM32 boot confirmation (%lu ms)...\n",
                  static_cast<unsigned long>(CONFIRM_LISTEN_MS));
    String line;
    uint32_t start = millis();

    while ((millis() - start) < CONFIRM_LISTEN_MS) {
        while (Serial1.available() > 0) {
            char c = static_cast<char>(Serial1.read());
            if (c == '\r') {
                continue;
            }
            if (c == '\n') {
                line.trim();
                if (line.length() > 0) {
                    Serial.printf("[STM32] %s\n", line.c_str());
                    if (line.indexOf("APP B") >= 0 || line.indexOf("CONFIRMED") >= 0) {
                        post_status("confirmed", fw_version, total_chunks, total_chunks, line);
                        return;
                    }
                    if (line.indexOf("rolling back") >= 0 || line.indexOf("APP A") >= 0) {
                        post_status("failed", fw_version, total_chunks, total_chunks,
                                    "STM32 rolled back: " + line);
                        return;
                    }
                }
                line = "";
            } else if (line.length() < 96) {
                line += c;
            }
        }
        delay(10);
    }
}

static bool run_ota_update()
{
    Serial.println("\n[OTA] Starting Wi-Fi OTA update...");
    post_status("checking", -1, -1, -1, "fetching manifest");

    OtaManifest m{};
    String err;
    if (!fetch_manifest(&m, &err)) {
        Serial.printf("[OTA] Manifest error: %s\n", err.c_str());
        post_status("failed", -1, -1, -1, err);
        return false;
    }

    uint32_t total_chunks = (m.payload_size + UP_MAX_CHUNK - 1u) / UP_MAX_CHUNK;
    Serial.printf("[OTA] Manifest OK: v%lu, slot %s, %lu payload bytes (%lu chunks), signed=%s\n",
                  static_cast<unsigned long>(m.fw_version),
                  m.slot.c_str(),
                  static_cast<unsigned long>(m.payload_size),
                  static_cast<unsigned long>(total_chunks),
                  m.signed_flag ? "yes" : "no");

    post_status("downloading", m.fw_version, 0, total_chunks,
                "slot " + m.slot + " (" + String(m.payload_size) + " bytes)");

    // Step 1: download 128-byte header and send UART START.
    if (!http_get_range(m.url, 0u, OTA_HEADER_SIZE - 1u, g_http_buf, OTA_HEADER_SIZE, &err)) {
        Serial.printf("[OTA] Header download failed: %s\n", err.c_str());
        post_status("failed", m.fw_version, 0, total_chunks, err);
        return false;
    }

    drain_stm32_uart();
    uint32_t started_ms = millis();
    uint32_t uart_retries = 0u;
    uint8_t nak_reason = UP_REASON_OK;

    Serial.println("[OTA] Sending START (STM32 verifying Ed25519 signature & erasing Slot B)...");
    UartTxResult res = up_transact(
        Serial1, UP_TYPE_START, 0u, g_http_buf, OTA_HEADER_SIZE,
        UP_TIMEOUT_START_MS, &nak_reason, &uart_retries
    );
    if (res != UartTxResult::OK) {
        String msg = (res == UartTxResult::NAK_FATAL)
                   ? String("STM32 rejected START: ") + up_reason_name(nak_reason)
                   : String("STM32 did not reply to START");
        Serial.printf("[OTA] %s\n", msg.c_str());
        post_status("failed", m.fw_version, 0, total_chunks, msg);
        return false;
    }

    post_status("flashing", m.fw_version, 0, total_chunks, "START ACKed, streaming payload");

    // Step 2: pull payload in 1 KB HTTP range windows and stream 256-byte UART DATA frames.
    uint32_t offset = 0u;
    uint32_t chunks_done = 0u;
    uint32_t http_ranges = 1u;

    while (offset < m.payload_size) {
        uint32_t remaining = m.payload_size - offset;
        size_t window = remaining < HTTP_RANGE_WINDOW ? remaining : HTTP_RANGE_WINDOW;
        uint32_t range_start = OTA_HEADER_SIZE + offset;
        uint32_t range_end = range_start + static_cast<uint32_t>(window) - 1u;

        if (!http_get_range(m.url, range_start, range_end, g_http_buf, window, &err)) {
            Serial.printf("[OTA] Payload range failed at offset %lu: %s\n",
                          static_cast<unsigned long>(offset), err.c_str());
            post_status("failed", m.fw_version, chunks_done, total_chunks, err);
            return false;
        }
        http_ranges++;

        size_t pos = 0u;
        while (pos < window) {
            size_t chunk_len = (window - pos) < UP_MAX_CHUNK ? (window - pos) : UP_MAX_CHUNK;
            uint16_t seq = static_cast<uint16_t>((offset + pos) / UP_MAX_CHUNK);

            res = up_transact(
                Serial1, UP_TYPE_DATA, seq, g_http_buf + pos, static_cast<uint16_t>(chunk_len),
                UP_TIMEOUT_DATA_MS, &nak_reason, &uart_retries
            );
            if (res != UartTxResult::OK) {
                String msg = (res == UartTxResult::NAK_FATAL)
                           ? String("STM32 rejected DATA ") + String(seq) + ": " + up_reason_name(nak_reason)
                           : String("STM32 did not reply to DATA ") + String(seq);
                Serial.printf("[OTA] %s\n", msg.c_str());
                post_status("failed", m.fw_version, chunks_done, total_chunks, msg);
                return false;
            }

            chunks_done = seq + 1u;
            pos += chunk_len;
        }

        Serial.printf("[OTA] Progress: %lu/%lu chunks\n",
                      static_cast<unsigned long>(chunks_done),
                      static_cast<unsigned long>(total_chunks));
        if ((chunks_done % 16u) == 0u || chunks_done == total_chunks) {
            post_status("flashing", m.fw_version, chunks_done, total_chunks, "streaming");
        }

        offset += static_cast<uint32_t>(window);
    }

    // Step 3: send UART END so STM32 checks CRC-32 + SHA-256 and saves PENDING metadata.
    Serial.println("[OTA] Sending END (STM32 verifying CRC-32 & SHA-256)...");
    res = up_transact(
        Serial1, UP_TYPE_END, 0u, nullptr, 0u,
        UP_TIMEOUT_END_MS, &nak_reason, &uart_retries
    );
    if (res != UartTxResult::OK) {
        String msg = (res == UartTxResult::NAK_FATAL)
                   ? String("STM32 rejected END: ") + up_reason_name(nak_reason)
                   : String("STM32 did not reply to END");
        Serial.printf("[OTA] %s\n", msg.c_str());
        post_status("failed", m.fw_version, chunks_done, total_chunks, msg);
        return false;
    }

    float secs = (millis() - started_ms) / 1000.0f;
    String summary = "END ACKed in " + String(secs, 1) + "s ("
                   + String(http_ranges) + " HTTP ranges, "
                   + String(uart_retries) + " UART retries)";
    Serial.printf("[OTA] SUCCESS: %s\n", summary.c_str());
    post_status("flashed", m.fw_version, total_chunks, total_chunks, summary);

    // Optional: if STM32 auto-reboots and prints boot confirmation over USART1, forward it.
    listen_for_boot_confirmation(m.fw_version, total_chunks);
    return true;
}

static void print_help()
{
    Serial.println("Commands:");
    Serial.println("  u  - Start OTA update (put STM32 in update mode first)");
    Serial.println("  m  - Fetch and print /manifest");
    Serial.println("  w  - Show Wi-Fi & server config");
}

void setup()
{
    Serial.begin(115200);
    Serial1.begin(STM32_UART_BAUD, SERIAL_8N1, STM32_UART_RX_PIN, STM32_UART_TX_PIN);
    delay(500);

    Serial.println("\n=== XIAO ESP32-C3 STM32 OTA Client (M6) ===");
    if (!up_crc32_self_test()) {
        Serial.println("[FATAL] CRC-32 self-test failed!");
        while (true) {
            delay(1000);
        }
    }
    Serial.println("[OK] CRC-32 self-test passed (0xCBF43926)");
    Serial.printf("[CFG] Server: http://%s:%u  Device: %s\n",
                  OTA_SERVER_HOST, OTA_SERVER_PORT, OTA_DEVICE_ID);

    if (ensure_wifi()) {
        post_status("idle", -1, -1, -1, "booted IP=" + WiFi.localIP().toString());
        if (AUTO_UPDATE_ON_BOOT) {
            run_ota_update();
        }
    }

    print_help();
}

void loop()
{
    if (Serial.available() > 0) {
        char cmd = static_cast<char>(Serial.read());
        if (cmd == '\r' || cmd == '\n') {
            return;
        }
        if (cmd == 'u' || cmd == 'U') {
            run_ota_update();
        } else if (cmd == 'm' || cmd == 'M') {
            OtaManifest m{};
            String err;
            if (fetch_manifest(&m, &err)) {
                Serial.printf("[Manifest] v%lu slot=%s payload=%lu signed=%s url=%s\n",
                              static_cast<unsigned long>(m.fw_version),
                              m.slot.c_str(),
                              static_cast<unsigned long>(m.payload_size),
                              m.signed_flag ? "true" : "false",
                              m.url.c_str());
            } else {
                Serial.printf("[Manifest] error: %s\n", err.c_str());
            }
        } else if (cmd == 'w' || cmd == 'W') {
            Serial.printf("[WiFi] status=%d IP=%s RSSI=%d server=http://%s:%u\n",
                          WiFi.status(),
                          WiFi.localIP().toString().c_str(),
                          WiFi.RSSI(),
                          OTA_SERVER_HOST,
                          OTA_SERVER_PORT);
        } else {
            print_help();
        }
    }
    delay(10);
}
