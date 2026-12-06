#pragma once

// Copy this file to secrets.h (gitignored) and fill in your local network values.
#define WIFI_SSID        "YOUR_WIFI_SSID"
#define WIFI_PASSWORD    "YOUR_WIFI_PASSWORD"

// IP address printed by: python server/ota_server.py <image.ota>
#define OTA_SERVER_HOST  "192.168.1.100"
#define OTA_SERVER_PORT  8080

// Identifier reported to POST /status
#define OTA_DEVICE_ID    "xiao-esp32c3-01"
