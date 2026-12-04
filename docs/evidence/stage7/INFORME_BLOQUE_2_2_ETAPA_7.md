# Informe — Bloque 2.2 de Etapa 7 (A09–A15)

**Fecha:** 4 de diciembre de 2026
**Entorno:** stack desechable existente `stage7b1-20261204`; imágenes existentes, sin reconstrucción. No se modificó `main`, no hubo commits y no se repitieron B5.1–B5.3 ni A01–A08.

## Matriz de aceptación

| Caso | Estado | Resultado y límite |
|---|---|---|
| A09 | **PASS** | Se reutilizaron A07 para las respuestas idempotentes en estados existentes y las pruebas focalizadas existentes (95 de reconciliación/ownership y 327 de repositorio/worker). La comprobación runtime en Mongo/GridFS reales cubrió los diez escenarios adicionales de §24, asociación de carga completa, eliminación verificada de parcial y reserva sin archivo idempotente. Detalle sanitizado en `EVIDENCIA_SANITIZADA_BLOQUE_2_2.md`. |
| A10 | **PASS** | Con resultado real `completed`, un wrapper fail-once hizo fallar la primera eliminación GridFS. El original y el resultado quedaron conservados; el retry real confirmó la limpieza sin cambiar resultado, ciclo ni `attempt_count`, y sin invocar MS2. |
| A11 | **NO ACREDITADO AL CIERRE 2.2; RESUELTO EN 2.3: PASS** | B5.2 tuvo backup/restore real aprobado, archivo e informe validados, índices completos y cero anomalías; no se repitió. La comparación de equivalencia funcional y los checks focalizados de 2.3 acreditaron su reutilización para el candidato. Ver `INFORME_BLOQUE_2_3_ETAPA_7.md`. |
| A12 | **PASS** | Con dos réplicas worker, un trabajo sintético tuvo un único inicio y completado, un solo propietario observado y `attempt_count=1`. |
| A13 | **PASS — contrato runtime Mongo** | Se reclamó un trabajo `processing` con propietario/fencing nuevos; la escritura del propietario viejo fue rechazada y la del actual aceptada. El SHA-256 del original permaneció íntegro. Límite: se verificó el fencing real de repositorio/Mongo, no una pausa/reanudación de un proceso worker antiguo. |
| A14 | **PASS — reclaim runtime Mongo** | Un lease y heartbeat vencidos se reclamaron atómicamente directamente desde `processing`, sin estado intermedio `pending`; se conservó el ciclo y se mantuvo `attempt_count=1`. |
| A15 | **PASS — worker** | Cuatro PDFs sintéticos distintos de 2000 páginas se enviaron juntos con dos réplicas worker. Cada worker tuvo hasta dos trabajos activos simultáneos; los cuatro acabaron `completed` con 2000 páginas persistidas. Hubo tres retries transitorios; los logs del worker 1 muestran dos respuestas 503. El escalado de réplicas MS2 queda diferido para ejecutarse junto con A21. |

## A11 — correspondencia de evidencia

El manifiesto aprobado de B5.2 registra backup SHA-256 `c889e993…`, validación `8287f7c7…`, restore completo, todos los índices requeridos y cero anomalías. Sus SHAs de MS1 (`4e2adf70…`), MS3 (`d551ef4d…`) e Infra (`6ce9097a…`) difieren del candidato de Etapa 7 (`3e1d73ca…`, `adf690f2…`, `c22b04fe…`, respectivamente); solo MS2 (`801c20c3…`) coincide. Por tanto A11 no se declara aprobado para este candidato. No se repitió una operación aprobada ni se usaron volúmenes históricos.

## Restauración y alcance

- Se eliminaron únicamente los fixtures sintéticos propios de A09, A10 y A12–A15. La verificación posterior encontró cero documentos y cero archivos GridFS para los 17 checksums privados de A12/A15; los chunks correspondientes se eliminaron con sus archivos.
- Stack saludable al cierre; CRUD readiness `200`; una sola réplica worker restaurada. No quedó MS2 pausado ni fallo inyectado activo.
- No se ejecutaron Vegeta, reconstrucciones, regresión completa, B5.1–B5.3 ni pruebas A01–A08. No se confirmó defecto que requiriera TDD o commit.
- **Cierre al emitir este informe:** A09–A10, A12–A14 y el procesamiento multi-worker de A15 quedan aceptados. A11 se resolvió después mediante equivalencia funcional (Bloque 2.3); el escalado de réplicas MS2 de A15 queda pendiente junto con A21.

La evidencia operacional sanitizada está en `EVIDENCIA_SANITIZADA_BLOQUE_2_2.md`. Los identificadores, checksums completos, PDFs y logs crudos permanecen fuera de ese documento.
