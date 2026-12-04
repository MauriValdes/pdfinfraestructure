# Evidencia sanitizada — Bloque 2.2, Etapa 7

**Stack:** `stage7b1-20261204` · **Fecha:** 4 de diciembre de 2026

No se incluyen IDs, checksums completos, contenido PDF, tokens, credenciales ni logs crudos.

## A09 — cargas y reconciliación

Pruebas focalizadas: **95 passed** en ownership, renovación, recuperación y reconciliación; **327 passed** en repositorio de procesamiento y worker.

Verificaciones runtime en Mongo/GridFS reales:

| Escenario contractual adicional (§24) | Resultado |
|---|---|
| Dos adquisiciones concurrentes de la misma reserva: un único ganador | PASS |
| Lease vigente: no sustituir al propietario | PASS |
| Propietario vigente: renovar lease | PASS |
| Propietario obsoleto: renovación rechazada | PASS |
| Propietario/fencing anterior: asociación rechazada tras takeover | PASS |
| Carga activa: scanner no muta estado ni asociación | PASS |
| Lease vencido: takeover atómico permitido | PASS |
| Archivo de carga activa: preservado frente a limpieza | PASS |
| Lease vencido con fencing sin cambiar: finalización rechazada | PASS |
| Writer GridFS abierto: diferir limpieza; abortar sin residuo | PASS |

Brechas runtime completadas: archivo íntegro verificado y asociado atómicamente (`uploading→pending`); archivo parcial identificable eliminado con ausencia verificada de metadata y chunks, sin cambiar el estado `uploading`; reserva sin archivo reintentada por checksum sin sustituir ni alterar la reserva existente. Los casos de duplicado en `completed`, `pending`, `processing` y `failed` se reutilizan de A07, no se repitieron.

## A10 — fallo de limpieza y recuperación

- El procesamiento integrado produjo un resultado persistido en `completed`.
- El primer intento de limpieza falló de forma controlada y devolvió resultado ambiguo; original GridFS y documento completado permanecieron disponibles.
- Un nuevo inventario/retry borró y verificó la ausencia física del original y confirmó el marcador de limpieza.
- `attempt_count`, ciclo de procesamiento y hash del resultado persistido no cambiaron; la limpieza no llamó a MS2.

## A12–A14 — competencia, fencing y lease

- **A12:** dos workers activos; para el trabajo aislado hubo un evento de inicio, uno de completado, un solo worker propietario y un intento.
- **A13–A14:** Mongo aceptó el reclaim directo desde `processing` con lease/heartbeat vencidos y fencing nuevo. Rechazó la escritura del propietario anterior; aceptó la del propietario nuevo. El ciclo se conservó, no hubo transición intermedia a `pending`, `attempt_count` permaneció en uno y el SHA-256 del original se conservó.
- Límite A13: validación runtime de repositorio y Mongo con identidades de worker distintas; no se suspendió/reanudó un proceso worker antiguo.

## A15 — dos réplicas

Se enviaron simultáneamente cuatro documentos sintéticos únicos de 2000 páginas mientras ambas réplicas worker estaban detenidas; después se reanudaron juntas. Los logs JSON por réplica muestran dos trabajos activos simultáneos en cada worker. Totales observados: worker 1, cinco inicios, dos retries y tres completados; worker 2, dos inicios, un retry y un completado. Los logs del worker 1 registran dos respuestas 503 asociadas a retries. Las cuatro identidades terminaron `completed`, cada una con 2000 páginas persistidas. Los cuatro `attempt_count` finales fueron 1, 3, 1 y 2. No hubo pérdida ni doble resultado final. El escalado de réplicas MS2 queda pendiente para ejecutarse junto con A21.

## Limpieza y estado final

Se retiraron los 17 documentos y archivos GridFS sintéticos propios de A12/A15; verificación posterior: **0 documentos y 0 archivos** asociados a sus checksums privados. También se retiraron los fixtures A09/A10/A13/A14 y los PDFs sintéticos generados. Readiness CRUD `200`; servicios saludables; worker restaurado a **una réplica**; sin fallos inyectados activos.

## Limitación A11

B5.2 acredita una restauración aislada aprobada, con backup SHA-256 `c889e993…`, validación `8287f7c7…`, índices presentes y cero anomalías. Al cierre inicial no estaba acreditada la correspondencia SHA; se resolvió después con comparación funcional y pruebas focalizadas, documentadas en `INFORME_BLOQUE_2_3_ETAPA_7.md`. No se repitieron backup/restore.

Las pruebas se ejecutaron sin modificar código; no hubo defecto confirmado, TDD ni commits. No se ejecutaron Vegeta, B5.1–B5.3, regresiones completas ni A01–A08.
