# Informe — Bloque 2.1 de Etapa 7 (A01–A08)

**Actualización de A02 y A04:** 4 de diciembre de 2026
**Entorno:** stack desechable existente `stage7b1-20261204`, con los cuatro SHAs candidatos del informe de preparación operativa. No se reconstruyeron imágenes ni se modificó `main`.

## Resultados

| Caso | Estado | Resultado y evidencia |
|---|---|---|
| A01 | PASS | POST `202`, `Location` igual a `status_url`, GET `pending`; duplicado `200` con la misma identidad. Mongo confirmó metadatos durables, original GridFS y chunk. |
| A02 | PASS | Se rechazó determinísticamente la activación `uploading→pending` mediante un validador Mongo temporal. La respuesta HTTP real fue `500` (sin `Location`), no `202`. Tras retirar la condición, Mongo confirmó la reserva durable en `uploading`, sin `file_id`; GridFS conservó el original de 630 bytes en un chunk como carga no activada. Fixture y archivo propios limpiados. |
| A03 | PASS | MS2 extrajo el PDF sintético; GET mostró `completed`, una página y el marcador sintético extraído. |
| A04 | PASS | El rechazo temporal de escrituras `completed` produjo `WriteError`; el documento permaneció en `processing`. Retirada la condición, el reclaim contractual del lease vencido completó el documento en el mismo ciclo, sin editar manualmente el estado. Logs: fallo y posterior completado por worker distinto; un único `processing_cycle_id`. La descarga del original GridFS coincidió byte a byte por SHA-256 (616 bytes, un chunk). |
| A05 | PASS | Ciclo real completado; pruebas focalizadas previas de transiciones/modelo/restricciones: 79 passed. |
| A06 | PASS | Dos PATCH públicos para alterar estado/campos internos respondieron `405`; GET confirmó que el documento no cambió. |
| A07 | PASS | Duplicados en `pending`, `processing`, `failed` y `completed`: `200`, misma identidad y estado contractual esperado. |
| A08 | PASS | Cinco POST concurrentes idénticos: un `202`, cuatro `200`, una identidad. Dos PDFs distintos produjeron dos identidades; los tres documentos completaron. |

## Evidencia focalizada y restauración

- A02: POST de activación rechazado con HTTP `500`; lectura durable posterior `uploading`, sin asociación de archivo. GridFS contenía el archivo y chunk antes de limpiar el fixture. Se retiró el validador temporal.
- A04: el worker registró `document.processing.failed` (`WriteError`) y, tras el reclaim, `document.processing.completed`. Se observan dos workers y un único ciclo de procesamiento. El SHA-256 de la descarga real de GridFS coincidió con el del PDF sintético.
- Readiness directo de CRUD: `200`. Contenedores Gateway, MS2, MS3, Mongo y Consul saludables; worker reiniciado y conectado a Mongo. Sin validador temporal activo; se borraron únicamente los documentos y archivos sintéticos de A02/A04.
- Pruebas focalizadas previas: worker + repositorio, 445 passed; la ejecución de integración separada tuvo siete errores de setup por ausencia de `MONGO_TEST_URL` y no se repitió.
- No se ejecutaron Vegeta, B5.1–B5.3 ni la regresión general. No se identificó defecto ni se requirió TDD/commit.

La evidencia operacional sanitizada y de mayor detalle queda en `pdfinfraestructure/.secrets/EVIDENCIA_SANITIZADA_BLOQUE_2_1.md`; los PDFs, checksums completos e identidades permanecen fuera de este informe.
