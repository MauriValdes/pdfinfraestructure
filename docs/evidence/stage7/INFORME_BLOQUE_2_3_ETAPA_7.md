# Informe — Bloque 2.3 de Etapa 7 (A11, A16–A20)

**Fecha:** 4 de diciembre de 2026
**Entorno:** stack desechable existente `stage7b1-20261204`; imágenes existentes, sin reconstrucción ni cambio de topología permanente.

## Matriz

| Caso | Estado | Resultado |
|---|---|---|
| A11 | **PASS — evidencia B5.2 reutilizada** | Los diffs entre los SHAs se verificaron como no materiales para las garantías del backup/restore aislado. Evidencia aprobada, no repetida. |
| A16 | **PASS** | 429, 500, 503, timeout, fallo de conexión y fallo DNS produjeron un solo intento HTTP por invocación, retry durable, `attempt_count=1`, `last_error` clasificado, `next_retry_at` y ciclo conservado. |
| A17 | **PASS** | Error permanente 413 terminó en `failed` sin retry. Cinco 503 produjeron exactamente cinco llamadas y agotamiento sin sexta. Un `Retry-After: 600` quedó limitado a la ventana de 10 minutos; al límite el job terminó `cycle_window_exhausted` antes de otra llamada. |
| A18 | **PASS** | Cinco fallos elegibles abrieron el breaker. Un trabajo posterior en OPEN no llamó a MS2, no consumió intentos (`attempt_count=0`) y quedó liberado durablemente en `pending`. |
| A19 | **PASS** | Se observó CLOSED→OPEN tras cinco fallos; transcurridos 30 s monotónicos, una prueba exitosa por el transporte HTTP controlado pasó HALF-OPEN→CLOSED y completó el documento con un intento. |
| A20 | **PASS** | Una prueba HALF-OPEN fallida por el transporte controlado consumió un intento y reabrió el breaker; el siguiente trabajo en OPEN no llamó a MS2 ni incrementó su contador. |

## Resolución de A11

Comparación de diffs:

- **MS1 `4e2adf7..3e1d73c`:** único cambio `tests/test_gateway.py`, añade el import `Optional` faltante. Sin cambios funcionales.
- **MS3 `d551ef4..adf690f`:** único cambio `tests/test_maintenance_entrypoint.py`, sustituye un mock `lambda` por una clase patchable. Sin cambios funcionales.
- **Infra `6ce9097..c22b04f`:** solo añade el cierre y manifiesto sanitizado de evidencia. Sin cambios funcionales.
- **Infra `6313fbd..6ce9097`:** sí incluye cambios funcionales en Compose y en los clasificadores del censo. La evidencia B5.2 se ejecutó con `tests/mongo_restore_b5/compose.yml`, composición aislada que no cambió en ese diff; el collector confirma `processing_enabled=false`. El nuevo worker predeterminado pertenece a `docker-compose.integration.yml`, no al laboratorio aislado del restore. La parametrización del socket Docker, el bootstrap de roles y el healthcheck autenticado del stack integrado tampoco cambian el archivo de backup ni el proceso de restore de ese laboratorio.
- El cambio en `stage6_restore_collector.py` y `live_probe.py` reconoce `appName=pdf-worker` bajo la misma identidad least-privilege y lo etiqueta como worker. La operación sigue contándose como conexión writer y una operación activa sigue marcando `worker_active`; no reduce el censo ni relaja la condición de quiescencia.

La correspondencia funcional queda acreditada. Se reutiliza B5.2: restore completado y aprobado, validación completa, índices requeridos presentes, cero anomalías y procesamiento deshabilitado. Backup SHA-256 `c889e993…`; reporte de validación `8287f7c7…`. Solo MS2 coincide entre los SHAs de B5.2 y el candidato; las diferencias de MS1/MS3/Infra son correcciones de tests y documentación según el diff revisado.

Verificación focalizada de correspondencia: MS1 gateway **68 passed**; MS3 entrypoint **1 passed**; Infra collector/Compose **6 passed**. Una corrida más amplia de tres archivos Infra dio **53 passed y 3 fallos de setup/plataforma** por dependencias POSIX/YAML no disponibles en Windows (`yaml`, `grp`, `fcntl`); los seis casos relevantes se aislaron y pasaron. No se ejecutó el laboratorio B5.2.

## Método y evidencia de A16–A20

Se ejecutó el procesador de producción, `MS2Client`, breaker y repositorios reales contra MongoDB/GridFS del stack. Un `httpx.MockTransport` controlado inyectó respuestas y errores deterministas; el reloj UTC/monotónico fue controlado para retry, agotamiento y estados del breaker. El worker único se pausó solo durante la ventana del harness y se reanudó inmediatamente. La prueba verificó y retiró sus propios fixtures: conteos de documentos, archivos y chunks volvieron exactamente a la línea base.

Pruebas focalizadas: cliente MS2, breaker y política de retry **175 passed**; selección específica del procesador para transitorios, permanentes, agotamiento y circuit breaker **38 passed**. La matriz runtime y sus aserciones sanitizadas se detallan en `EVIDENCIA_SANITIZADA_BLOQUE_2_3.md`.

**Límite:** los errores de MS2 se inyectaron en el transporte del cliente de producción, no haciendo fallar el contenedor MS2. Se verificó persistencia real en MongoDB y GridFS. La verificación de escalado de múltiples réplicas MS2 correspondiente a A15 queda expresamente diferida para ejecutarse junto con A21; no se ejecutó en este bloque.

## Restauración

El worker se restauró a una réplica, quedó `Up`, y el stack mantuvo los servicios con healthchecks saludables. No quedaron fixtures, pausas ni fallos activos. No hubo defectos confirmados, cambios de código ni commits; no se modificó `main`, no se repitieron criterios aprobados, no se ejecutaron regresiones generales, laboratorios de Etapa 6 ni Vegeta.
