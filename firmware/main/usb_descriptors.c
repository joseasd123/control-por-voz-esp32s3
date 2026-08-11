// Descriptores del dispositivo compuesto CDC + HID.
//
// El orden importa: Windows asocia el driver serie a la primera función, así que
// CDC va en las interfaces 0-1 y HID en la 2. La clase del dispositivo es
// Miscellaneous/IAD, sin eso Windows solo ve la primera función del compuesto.
#include "class/hid/hid_device.h"
#include "tinyusb.h"
#include "usb_descriptors.h"

#define ITF_NUM_CDC 0
#define ITF_NUM_CDC_DATA 1
#define ITF_NUM_HID 2
#define ITF_NUM_TOTAL 3

#define EPNUM_CDC_NOTIF 0x81
#define EPNUM_CDC_OUT 0x02
#define EPNUM_CDC_IN 0x82
#define EPNUM_HID_IN 0x83

#define DESC_TOTAL_LEN (TUD_CONFIG_DESC_LEN + TUD_CDC_DESC_LEN + TUD_HID_DESC_LEN)

const uint8_t g_hid_report_desc[] = {
    TUD_HID_REPORT_DESC_KEYBOARD(HID_REPORT_ID(REPORT_ID_TECLADO)),
    TUD_HID_REPORT_DESC_CONSUMER(HID_REPORT_ID(REPORT_ID_MULTIMEDIA)),
};

const tusb_desc_device_t g_desc_device = {
    .bLength = sizeof(tusb_desc_device_t),
    .bDescriptorType = TUSB_DESC_DEVICE,
    .bcdUSB = 0x0200,
    // Miscellaneous + Common Class + IAD: obligatorio en dispositivos compuestos.
    .bDeviceClass = TUSB_CLASS_MISC,
    .bDeviceSubClass = MISC_SUBCLASS_COMMON,
    .bDeviceProtocol = MISC_PROTOCOL_IAD,
    .bMaxPacketSize0 = CFG_TUD_ENDPOINT0_SIZE,
    .idVendor = 0x303A,  // Espressif
    .idProduct = 0x4020,
    .bcdDevice = 0x0100,
    .iManufacturer = 0x01,
    .iProduct = 0x02,
    .iSerialNumber = 0x03,
    .bNumConfigurations = 0x01,
};

const uint8_t g_desc_configuration[] = {
    TUD_CONFIG_DESCRIPTOR(1, ITF_NUM_TOTAL, 0, DESC_TOTAL_LEN, 0x00, 100),
    TUD_CDC_DESCRIPTOR(ITF_NUM_CDC, 4, EPNUM_CDC_NOTIF, 8, EPNUM_CDC_OUT, EPNUM_CDC_IN, 64),
    TUD_HID_DESCRIPTOR(ITF_NUM_HID, 5, HID_ITF_PROTOCOL_KEYBOARD, sizeof(g_hid_report_desc),
                       EPNUM_HID_IN, CFG_TUD_HID_EP_BUFSIZE, 10),
};

// El agente Python busca el puerto por este product string, así que si lo
// cambias hay que cambiarlo también en agente/config.yaml.
const char *g_desc_string[] = {
    (const char[]){0x09, 0x04},  // 0: inglés (US)
    "DIY",                       // 1: fabricante
    "Control por voz ESP32S3",   // 2: producto
    "CPV0001",                   // 3: serie
    "CPV datos",                 // 4: interfaz CDC
    "CPV teclado",               // 5: interfaz HID
};

const int g_desc_string_count = sizeof(g_desc_string) / sizeof(g_desc_string[0]);

// TinyUSB pide el report descriptor por esta callback.
uint8_t const *tud_hid_descriptor_report_cb(uint8_t instance) {
    (void)instance;
    return g_hid_report_desc;
}

// El host nunca nos pide reports por control, pero las callbacks son
// obligatorias: sin ellas no linkea.
uint16_t tud_hid_get_report_cb(uint8_t instance, uint8_t report_id, hid_report_type_t report_type,
                               uint8_t *buffer, uint16_t reqlen) {
    (void)instance;
    (void)report_id;
    (void)report_type;
    (void)buffer;
    (void)reqlen;
    return 0;
}

void tud_hid_set_report_cb(uint8_t instance, uint8_t report_id, hid_report_type_t report_type,
                           uint8_t const *buffer, uint16_t bufsize) {
    // Acá llegarían los LEDs de bloq mayús/num del host. No los usamos.
    (void)instance;
    (void)report_id;
    (void)report_type;
    (void)buffer;
    (void)bufsize;
}
