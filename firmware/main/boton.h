// Botón de pulsar-para-hablar.
//
// Es la red de seguridad del proyecto: la wake word va a fallar alguna vez, y
// cuando falla el botón siempre funciona. Conviene tenerlo aunque el wake word
// ya ande.
#pragma once

#include <stdbool.h>

#include "esp_err.h"

esp_err_t boton_init(void);

// Estado actual ya con antirrebote aplicado.
bool boton_presionado(void);

// Flancos: consumen el evento, o sea devuelven true una sola vez por pulsación.
bool boton_tomar_flanco_bajada(void);
bool boton_tomar_flanco_subida(void);
