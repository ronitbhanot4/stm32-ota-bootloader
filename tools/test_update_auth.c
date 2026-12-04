#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "update_image.h"
#include "crc32.h"

static void read_header(const char *path, uint8_t header[128])
{
    FILE *file = fopen(path, "rb");
    assert(file != NULL);
    assert(fread(header, 1, 128, file) == 128);
    assert(fgetc(file) == EOF);
    fclose(file);
}

static void refresh_crc(uint8_t header[128])
{
    uint32_t crc = crc32_ieee(header, 28);
    for (unsigned i = 0; i < 4; i++) {
        header[28 + i] = (uint8_t)(crc >> (8 * i));
    }
}

int main(int argc, char **argv)
{
    assert(argc == 3);
    uint8_t valid[128], changed[128], wrong_key[128];
    UpdateImageInfo info;

    read_header(argv[1], valid);
    read_header(argv[2], wrong_key);

    assert(update_image_validate_header(valid, 128, &info)
           == UPDATE_IMAGE_OK);
    assert(info.fw_version == 6);
    assert(memcmp(info.payload_sha256, valid + 32, 32) == 0);
    puts("PASS: Python-signed header accepted and digest preserved");

    memcpy(changed, valid, 128);
    changed[24] = 0;
    refresh_crc(changed);
    assert(update_image_validate_header(changed, 128, &info)
           == UPDATE_IMAGE_BAD_SIGNATURE);
    puts("PASS: unsigned header rejected");

    memcpy(changed, valid, 128);
    changed[8] ^= 1;
    refresh_crc(changed);
    assert(update_image_validate_header(changed, 128, &info)
           == UPDATE_IMAGE_BAD_SIGNATURE);
    puts("PASS: changed version rejected despite repaired CRC");

    memcpy(changed, valid, 128);
    changed[32] ^= 1;
    assert(update_image_validate_header(changed, 128, &info)
           == UPDATE_IMAGE_BAD_SIGNATURE);
    puts("PASS: changed payload digest rejected");

    memcpy(changed, valid, 128);
    changed[64] ^= 1;
    assert(update_image_validate_header(changed, 128, &info)
           == UPDATE_IMAGE_BAD_SIGNATURE);
    puts("PASS: changed signature rejected");

    assert(update_image_validate_header(wrong_key, 128, &info)
           == UPDATE_IMAGE_BAD_SIGNATURE);
    puts("PASS: header signed by another key rejected");

    return 0;
}
