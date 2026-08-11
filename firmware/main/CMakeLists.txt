idf_component_register(
    SRCS
        "main.c"
        "audio_capture.c"
        "vad.c"
        "usb_link.c"
        "usb_descriptors.c"
        "led_estado.c"
        "boton.c"
        "wake_word.c"
    INCLUDE_DIRS "."
    REQUIRES driver esp_driver_i2s esp_driver_ledc esp_driver_gpio
)
