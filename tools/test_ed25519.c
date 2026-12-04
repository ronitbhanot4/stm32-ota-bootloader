#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "monocypher-ed25519.h"

static void from_hex(uint8_t *out, const char *hex, size_t length)
{
    for (size_t i = 0; i < length; i++) {
        unsigned value;
        assert(sscanf(hex + 2 * i, "%2x", &value) == 1);
        out[i] = (uint8_t)value;
    }
}

int main(void)
{
    uint8_t public_key[32];
    uint8_t signature[64];
    const uint8_t message[] = "";

    from_hex(public_key,
        "d75a980182b10ab7d54bfed3c964073a0"
        "ee172f3daa62325af021a68f707511a", 32);

    from_hex(signature,
        "e5564300c360ac729086e2cc806e828a848"
        "77f1eb8e5d974d873e065224901555fb"
        "8821590a33bacc61e39701cf9b46bd25"
        "bf5f0595bbe24655141438e7a100b", 64);

    assert(crypto_ed25519_check(
        signature, public_key, message, 0) == 0);
    puts("PASS: RFC 8032 valid signature accepted");

    signature[0] ^= 1u;
    assert(crypto_ed25519_check(
        signature, public_key, message, 0) != 0);
    puts("PASS: damaged signature rejected");
    signature[0] ^= 1u;

    const uint8_t changed_message[] = "X";
    assert(crypto_ed25519_check(
        signature, public_key, changed_message, 1) != 0);
    puts("PASS: changed message rejected");

    uint8_t other_key[32];
    memcpy(other_key, public_key, sizeof other_key);
    other_key[0] ^= 1u;
    assert(crypto_ed25519_check(
        signature, other_key, message, 0) != 0);
    puts("PASS: different public key rejected");

    return 0;
}
