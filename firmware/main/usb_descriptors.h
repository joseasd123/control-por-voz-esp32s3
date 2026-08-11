#pragma once

#include <stdint.h>

#include "tinyusb.h"

#define REPORT_ID_TECLADO 1
#define REPORT_ID_MULTIMEDIA 2

extern const tusb_desc_device_t g_desc_device;
extern const uint8_t g_desc_configuration[];
extern const char *g_desc_string[];
extern const int g_desc_string_count;
extern const uint8_t g_hid_report_desc[];
