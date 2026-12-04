# Evidencia sanitizada — Bloque 2.3, Etapa 7

**Stack:** `stage7b1-20261204` · **Fecha:** 4 de diciembre de 2026
Sin identificadores de documentos, checksums completos, credenciales ni cuerpos de error upstream.

## A11 — equivalencia funcional

| Comparación | Alcance observado | Impacto en B5.2 |
|---|---|---|
| MS1 `4e2adf7..3e1d73c` | Import de typing faltante en un test | Ninguno |
| MS3 `d551ef4..adf690f` | Ajuste del mock constructor en un test | Ninguno |
| Infra `6ce9097..c22b04f` | Evidencia de cierre/manifiesto | Ninguno |
| Infra `6313fbd..6ce9097` | Compose integrado, worker y clasificación de currentOp | No altera el restore aislado B5.2; worker no pertenece a su Compose y el manifiesto indica procesamiento deshabilitado. El censo sigue contando al worker como writer. |

B5.2 se reutiliza sin repetición: restore completado/aprobado, validación completa, índices presentes, cero anomalías y processing disabled. Backup SHA-256 `c889e993…`; validación `8287f7c7…`. Diferencias SHA candidatas no funcionales en MS1/MS3/Infra; MS2 coincide.

Checks focalizados: MS1 gateway **68 passed**, MS3 entrypoint **1 passed**, Infra collector/Compose **6 passed**. En la ejecución Infra más amplia hubo 53 pasados y tres fallos de setup exclusivos de Windows por `yaml`, `grp` y `fcntl`; se aislaron y pasaron los seis casos de correspondencia pertinentes.

## A16 — errores transitorios y retry durable

Se ejecutaron seis casos independientes con el cliente MS2 de producción y transporte controlado:

| Fallo inyectado | Código durable | Estado durable | Intentos | Llamadas |
|---|---|---|---:|---:|
| HTTP 429 | `ms2_http_429` | `pending`, retry futuro | 1 | 1 |
| HTTP 500 | `ms2_http_500` | `pending`, retry futuro | 1 | 1 |
| HTTP 503 | `ms2_http_503` | `pending`, retry futuro | 1 | 1 |
| Timeout | `ms2_timeout` | `pending`, retry futuro | 1 | 1 |
| Conexión rechazada | `ms2_connection_error` | `pending`, retry futuro | 1 | 1 |
| Error DNS controlado | `ms2_connection_error` | `pending`, retry futuro | 1 | 1 |

En todos se conservó `processing_cycle_id`, el PDF original siguió disponible y no hubo retry inmediato.

## A17 — permanencia, límite de intentos y ventana

- HTTP 413 permanente: `failed`, un intento, una llamada y sin `next_retry_at`.
- 503 repetido: cinco llamadas/intentos persistidos, mismo ciclo, estado terminal `failed` con `attempts_exhausted`; ninguna sexta llamada.
- Ventana: un `Retry-After` de 600 s se limitó al deadline de 10 minutos. En el deadline, estado `failed`, razón `cycle_window_exhausted`, un solo intento HTTP total.

## A18–A20 — breaker

| Caso | Resultado comprobado |
|---|---|
| A18 OPEN | Cinco fallos elegibles abren el breaker. Trabajo nuevo: 0 llamadas, `attempt_count=0`, permanece `pending` y se libera el claim. |
| A19 recuperación | OPEN tras cinco fallos; al avanzar 30 s monotónicos se admite una prueba HALF-OPEN. HTTP 200 controlado: una invocación por MockTransport, un intento, documento `completed` y breaker CLOSED. |
| A20 reapertura | Falla la prueba HALF-OPEN con 503 controlado: una invocación por MockTransport, un intento y estado OPEN de nuevo. Siguiente trabajo OPEN: 0 llamadas y `attempt_count=0`. |

## Verificación de limpieza/restauración

El harness comprobó que los conteos de documentos, `fs.files` y `fs.chunks` al terminar eran idénticos a los iniciales; todos los fixtures propios se borraron. El worker fue reanudado y se dejó una sola réplica. Errores inyectados fueron respuestas/transporte mock; MS2 real no se detuvo ni reconfiguró.

No se probó escalado de réplicas MS2: A15 queda reservado para su ejecución conjunta con A21.

Pruebas focalizadas de MS3: **175 passed** en cliente MS2, breaker y política de reintentos; **38 passed** en los casos seleccionados del procesador. No se ejecutaron regresiones generales.
