#pragma once

#include <Arduino.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>

// UART update protocol v1 (shared/uart_protocol.md)
static constexpr uint8_t  UP_SOF_TX          = 0xA5u; // ESP32 -> STM32
static constexpr uint8_t  UP_SOF_RX          = 0x5Au; // STM32 -> ESP32

static constexpr uint8_t  UP_TYPE_START      = 0x01u;
static constexpr uint8_t  UP_TYPE_DATA       = 0x02u;
static constexpr uint8_t  UP_TYPE_END        = 0x03u;
static constexpr uint8_t  UP_TYPE_ACK        = 0x80u;
static constexpr uint8_t  UP_TYPE_NAK        = 0x81u;

static constexpr uint8_t  UP_REASON_OK            = 0u;
static constexpr uint8_t  UP_REASON_FRAME_CRC     = 1u;
static constexpr uint8_t  UP_REASON_BAD_SEQ       = 2u;
static constexpr uint8_t  UP_REASON_BAD_HEADER    = 3u;
static constexpr uint8_t  UP_REASON_WRONG_SLOT    = 4u;
static constexpr uint8_t  UP_REASON_TOO_BIG       = 5u;
static constexpr uint8_t  UP_REASON_FLASH_ERROR   = 6u;
static constexpr uint8_t  UP_REASON_IMAGE_CRC     = 7u;
static constexpr uint8_t  UP_REASON_NOT_STARTED   = 8u;
static constexpr uint8_t  UP_REASON_BAD_SIGNATURE = 9u;

static constexpr size_t   UP_MAX_CHUNK       = 256u;
static constexpr size_t   UP_FRAME_OVERHEAD  = 10u; // 1 SOF + 1 type + 2 seq + 2 len + 4 crc
static constexpr size_t   UP_MAX_FRAME_SIZE  = UP_FRAME_OVERHEAD + UP_MAX_CHUNK;

static constexpr uint32_t UP_TIMEOUT_START_MS = 15000u;
static constexpr uint32_t UP_TIMEOUT_DATA_MS  = 1000u;
static constexpr uint32_t UP_TIMEOUT_END_MS   = 3000u;
static constexpr uint32_t UP_INTERBYTE_MS     = 100u;
static constexpr uint8_t  UP_MAX_RETRIES      = 5u;

enum class UartTxResult : uint8_t {
    OK = 0,
    TIMEOUT,
    NAK_FATAL,
};

struct UartReply {
    uint8_t  type;
    uint16_t seq;
    uint8_t  echo_type;
    uint8_t  reason;
};

static inline uint32_t up_crc32_ieee(const uint8_t *data, size_t len)
{
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (unsigned bit = 0; bit < 8u; bit++) {
            if (crc & 1u) {
                crc = (crc >> 1) ^ 0xEDB88320u;
            } else {
                crc >>= 1;
            }
        }
    }
    return crc ^ 0xFFFFFFFFu;
}

static inline bool up_crc32_self_test()
{
    const uint8_t check[] = "123456789";
    return up_crc32_ieee(check, 9u) == 0xCBF43926u;
}

static inline const char *up_type_name(uint8_t ftype)
{
    switch (ftype) {
        case UP_TYPE_START: return "START";
        case UP_TYPE_DATA:  return "DATA";
        case UP_TYPE_END:   return "END";
        case UP_TYPE_ACK:   return "ACK";
        case UP_TYPE_NAK:   return "NAK";
        default:            return "UNKNOWN";
    }
}

static inline const char *up_reason_name(uint8_t reason)
{
    switch (reason) {
        case UP_REASON_FRAME_CRC:     return "FRAME_CRC";
        case UP_REASON_BAD_SEQ:       return "BAD_SEQ";
        case UP_REASON_BAD_HEADER:    return "BAD_HEADER";
        case UP_REASON_WRONG_SLOT:    return "WRONG_SLOT";
        case UP_REASON_TOO_BIG:       return "TOO_BIG";
        case UP_REASON_FLASH_ERROR:   return "FLASH_ERROR";
        case UP_REASON_IMAGE_CRC:     return "IMAGE_CRC";
        case UP_REASON_NOT_STARTED:   return "NOT_STARTED";
        case UP_REASON_BAD_SIGNATURE: return "BAD_SIGNATURE";
        default:                      return "UNKNOWN";
    }
}

static inline size_t up_encode_frame(uint8_t *out,
                                     uint8_t ftype,
                                     uint16_t seq,
                                     const uint8_t *payload,
                                     uint16_t len)
{
    out[0] = UP_SOF_TX;
    out[1] = ftype;
    out[2] = static_cast<uint8_t>(seq & 0xFFu);
    out[3] = static_cast<uint8_t>((seq >> 8) & 0xFFu);
    out[4] = static_cast<uint8_t>(len & 0xFFu);
    out[5] = static_cast<uint8_t>((len >> 8) & 0xFFu);
    if (len > 0u && payload != nullptr) {
        memcpy(out + 6u, payload, len);
    }
    uint32_t crc = up_crc32_ieee(out + 1u, 5u + len);
    size_t crc_off = 6u + len;
    out[crc_off + 0u] = static_cast<uint8_t>(crc & 0xFFu);
    out[crc_off + 1u] = static_cast<uint8_t>((crc >> 8) & 0xFFu);
    out[crc_off + 2u] = static_cast<uint8_t>((crc >> 16) & 0xFFu);
    out[crc_off + 3u] = static_cast<uint8_t>((crc >> 24) & 0xFFu);
    return UP_FRAME_OVERHEAD + len;
}

static inline bool up_read_byte(HardwareSerial &uart, uint8_t *out, uint32_t deadline_ms)
{
    while (static_cast<int32_t>(deadline_ms - millis()) > 0) {
        if (uart.available() > 0) {
            *out = static_cast<uint8_t>(uart.read());
            return true;
        }
        delay(1);
    }
    return false;
}

static inline bool up_wait_reply(HardwareSerial &uart,
                                 uint8_t expect_type,
                                 uint16_t expect_seq,
                                 uint32_t timeout_ms,
                                 UartReply *out_reply)
{
    const uint32_t overall_deadline = millis() + timeout_ms;
    uint8_t buf[UP_MAX_FRAME_SIZE];

    while (static_cast<int32_t>(overall_deadline - millis()) > 0) {
        uint8_t b = 0;
        if (!up_read_byte(uart, &b, overall_deadline)) {
            return false;
        }
        if (b != UP_SOF_RX) {
            continue;
        }

        buf[0] = b;
        bool ok = true;
        for (size_t i = 1u; i < 6u; i++) {
            uint32_t ib_deadline = millis() + UP_INTERBYTE_MS;
            if (static_cast<int32_t>(overall_deadline - ib_deadline) < 0) {
                ib_deadline = overall_deadline;
            }
            if (!up_read_byte(uart, &buf[i], ib_deadline)) {
                ok = false;
                break;
            }
        }
        if (!ok) {
            continue;
        }

        uint16_t len = static_cast<uint16_t>(buf[4]) | (static_cast<uint16_t>(buf[5]) << 8);
        if (len > UP_MAX_CHUNK) {
            continue;
        }

        size_t total = UP_FRAME_OVERHEAD + len;
        for (size_t i = 6u; i < total; i++) {
            uint32_t ib_deadline = millis() + UP_INTERBYTE_MS;
            if (static_cast<int32_t>(overall_deadline - ib_deadline) < 0) {
                ib_deadline = overall_deadline;
            }
            if (!up_read_byte(uart, &buf[i], ib_deadline)) {
                ok = false;
                break;
            }
        }
        if (!ok) {
            continue;
        }

        uint32_t expected_crc = up_crc32_ieee(buf + 1u, 5u + len);
        size_t crc_off = 6u + len;
        uint32_t got_crc = static_cast<uint32_t>(buf[crc_off + 0u])
                         | (static_cast<uint32_t>(buf[crc_off + 1u]) << 8)
                         | (static_cast<uint32_t>(buf[crc_off + 2u]) << 16)
                         | (static_cast<uint32_t>(buf[crc_off + 3u]) << 24);
        if (got_crc != expected_crc) {
            continue;
        }

        uint8_t rtype = buf[1];
        uint16_t rseq = static_cast<uint16_t>(buf[2]) | (static_cast<uint16_t>(buf[3]) << 8);
        if ((rtype != UP_TYPE_ACK && rtype != UP_TYPE_NAK) || len < 1u) {
            continue;
        }
        if (rseq != expect_seq || buf[6] != expect_type) {
            continue;
        }

        out_reply->type = rtype;
        out_reply->seq = rseq;
        out_reply->echo_type = buf[6];
        out_reply->reason = (rtype == UP_TYPE_NAK && len >= 2u) ? buf[7] : UP_REASON_OK;
        return true;
    }

    return false;
}

static inline UartTxResult up_transact(HardwareSerial &uart,
                                       uint8_t ftype,
                                       uint16_t seq,
                                       const uint8_t *payload,
                                       uint16_t len,
                                       uint32_t timeout_ms,
                                       uint8_t *out_nak_reason,
                                       uint32_t *out_retries)
{
    uint8_t frame[UP_MAX_FRAME_SIZE];
    size_t frame_len = up_encode_frame(frame, ftype, seq, payload, len);
    *out_nak_reason = UP_REASON_OK;

    for (uint8_t attempt = 1u; attempt <= UP_MAX_RETRIES; attempt++) {
        uart.write(frame, frame_len);
        uart.flush();

        UartReply reply{};
        if (!up_wait_reply(uart, ftype, seq, timeout_ms, &reply)) {
            Serial.printf("[UART] no reply to %s %u, retry %u/%u\n",
                          up_type_name(ftype), seq, attempt, UP_MAX_RETRIES);
            if (attempt < UP_MAX_RETRIES) {
                (*out_retries)++;
            }
            continue;
        }

        if (reply.type == UP_TYPE_ACK) {
            return UartTxResult::OK;
        }

        if (reply.reason == UP_REASON_FRAME_CRC) {
            Serial.printf("[UART] %s %u FRAME_CRC, retry %u/%u\n",
                          up_type_name(ftype), seq, attempt, UP_MAX_RETRIES);
            if (attempt < UP_MAX_RETRIES) {
                (*out_retries)++;
            }
            continue;
        }

        *out_nak_reason = reply.reason;
        return UartTxResult::NAK_FATAL;
    }

    return UartTxResult::TIMEOUT;
}
