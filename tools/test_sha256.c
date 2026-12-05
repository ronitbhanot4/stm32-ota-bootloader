#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "bearssl_hash.h"

static void check(const char *message, const char *expected, int split)
{
    br_sha256_context context;
    unsigned char digest[32];
    char hex[65];
    size_t length = strlen(message);

    br_sha256_init(&context);

    if (split) {
        for (size_t i = 0; i < length; i++) {
            br_sha256_update(&context, message + i, 1);
        }
    } else {
        br_sha256_update(&context, message, length);
    }

    br_sha256_out(&context, digest);

    for (size_t i = 0; i < sizeof digest; i++) {
        snprintf(hex + 2 * i, 3, "%02x", (unsigned)digest[i]);
    }

    assert(strcmp(hex, expected) == 0);
}

int main(void)
{
    check("",
        "e3b0c44298fc1c149afbf4c8996fb92427"
        "ae41e4649b934ca495991b7852b855", 0);
    puts("PASS: empty-message SHA-256");

    check("abc",
        "ba7816bf8f01cfea414140de5dae2223"
        "b00361a396177a9cb410ff61f20015ad", 0);
    puts("PASS: abc SHA-256");

    check("abc",
        "ba7816bf8f01cfea414140de5dae2223"
        "b00361a396177a9cb410ff61f20015ad", 1);
    puts("PASS: incremental SHA-256 matches");

    check("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
        "248d6a61d20638b8e5c026930c3e6039"
        "a33ce45964ff2167f6ecedd419db06c1", 1);
    puts("PASS: SHA-256 padding-boundary vector");

    return 0;
}
