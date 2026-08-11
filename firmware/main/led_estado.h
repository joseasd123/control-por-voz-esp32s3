// LED de estado. Sin feedback visual no sabes si te escuchó y terminas
// repitiendo el comando encima del anterior — es lo que más arruina la
// experiencia en estos proyectos.
#pragma once

#include "esp_err.h"
#include "link_proto.h"

esp_err_t led_estado_init(void);

// Cambia el patrón. Thread-safe. ESTADO_OK y ESTADO_ERROR son momentáneos:
// después de su animación el LED vuelve solo a ESTADO_IDLE.
void led_estado_set(estado_t estado);

estado_t led_estado_get(void);
