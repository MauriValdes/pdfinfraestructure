# Etapa 7 — matriz consolidada A01–A28

**Base medida A27:** MS1 `4eebc7e65e2205b023fae3ad91abb7ee116f0038`; MS2 `25f11c0bba4f6c3210fe7780e2d1f035505b30ee`; MS3 `790e564f7cb98007954a984d5cb7c13abcb2308e`; Infra `10c3f44c872a4eeb60235b700cf51616ebb3baff`. Esta matriz registra escenarios observados, no garantías de producción.

| ID | Resultado | Evidencia | Límite / interpretación |
|---|---|---|---|
| A01 | PASS | Informe Bloque 2.1: POST 202, Location, GET pending y metadata/GridFS durable. | PDFs sintéticos y stack aislado. |
| A02 | PASS | Bloque 2.1: activación fallida, HTTP 500 sin 202/Location falso; reserva uploading verificada. | Validador Mongo temporal retirado tras la prueba. |
| A03 | PASS | Bloque 2.1: extracción, completed y resultado consultable. | Fixture sintético. |
| A04 | PASS | Bloque 2.1: fallo de persistencia completed; original conservado y reclaim completa mismo ciclo. | Fallo Mongo controlado. |
| A05 | PASS | Bloque 2.1 y 79 pruebas focalizadas de transiciones. | Runtime combinado con tests focalizados. |
| A06 | PASS | Bloque 2.1: PATCH a campos internos rechazado 405. | Rutas públicas observadas. |
| A07 | PASS | Bloque 2.1: duplicados reutilizan identidad. | Cobertura por estados según informe. |
| A08 | PASS | Bloque 2.1: 5 POST iguales (1×202/4×200); PDFs distintos con identidades distintas. | Lote concurrente acotado. |
| A09 | PASS | Bloque 2.2 y evidencia sanitizada: ownership, leases, fencing, reconciliación, limpieza GridFS. | Diez casos adicionales en Mongo/GridFS real y suites focalizadas. |
| A10 | PASS | Bloque 2.2: cleanup fail-once y retry sin reextraer ni alterar resultado. | Fallo controlado. |
| A11 | PASS, reutilizado | Bloque 2.3: equivalencia con B5.2; restore aislado e índices validados, anomalías cero. | No se repitió; correspondencia por diff/evidencia. |
| A12 | PASS | Bloque 2.2: dos workers, un solo claim/resultado. | Trabajo sintético. |
| A13 | PASS | Bloque 2.2: Mongo rechaza propietario/fencing anterior. | No se suspendió/reanudó el proceso worker viejo; se verificó contrato repositorio/Mongo. |
| A14 | PASS | Bloque 2.2: reclaim atómico desde processing con lease vencido, sin pending intermedio. | Runtime Mongo. |
| A15 | PASS | Bloques 2.2/2.4; dos workers y dos réplicas MS2; comparación A27 V2/V3. | Ensayos limitados; no capacidad máxima. |
| A16 | PASS | Bloque 2.3: 429/500/503/timeout/conexión/DNS y retry durable. | Errores inyectados en transporte HTTPX, no caída real MS2 para cada caso. |
| A17 | PASS | Bloque 2.3: 413 permanente sin retry, cinco llamadas máximo/ventana 10 min. | Reloj/harness controlado. |
| A18 | PASS | Bloque 2.3: OPEN no llama ni consume intento. | Circuit breaker local por worker. |
| A19 | PASS | Bloque 2.3: CLOSED→OPEN→HALF-OPEN→CLOSED. | Transporte y reloj controlados; sin coordinación distribuida. |
| A20 | PASS | Bloque 2.3: falla half-open reabre el breaker. | MockTransport. |
| A21 | PASS | Bloque 2.4: dos instancias/IDs/address y checks Consul passing. | Consul single-node en laboratorio. |
| A22 | PASS | Bloque 2.4: baja ordenada, caída abrupta critical excluida y réplica restaurada. | Una instancia y ventana controlada. |
| A23 | PASS, alcance probado | Bloque 2.4: entrada pública, rutas fuera de contrato 404 y sin backend 503. | No prueba toda combinación posible. |
| A24 | PASS | Bloque 2.4: POST durable/completado con Consul caído y catálogo recuperado. | Mongo permaneció sano; no demuestra HA de Consul. |
| A25 | PASS | Bloque 2.4: 15 flujos, hash de correlación consistente y sin IDs raw en logs. | Datos sintéticos, dos MS2. |
| A26 | PASS, evidencia actualizada | `docs/evidence/stage7-block2.4-security-review.md`: logs JSON, redacción, eventos lease/breaker y test focalizado. | Rechazo breaker cubierto por test, no por inyección runtime dedicada; revisión posterior suple dictamen inicial parcial. |
| A27 | PASS experimental V0–V5 | `performance/async-e2e/A27_RESULTS.md` y JSON sanitizados en `evidence/2026-12-04/`. | No se observó backpressure hasta 5/s; no es capacidad máxima ni SLO. V0 diagnóstico separado del V0 corregido. |
| A28 | PASS | Bloque 2.4: reinicios seriales MS1/MS2/MS3/worker y recuperación durable. | Fixtures sintéticos y reinicios seriales. |

## Dictamen y límites

En A27 válido, V0 corregido–V5 dejaron 396/396 documentos `completed`; los 10 `failed` pertenecen al V0 diagnóstico y se cuentan aparte. V3 llegó a 5 solicitudes/s sin 429/503 ni error de transporte; no apareció backpressure en ese rango. No se certifica un umbral superior, capacidad máxima ni SLO. No se repitieron aceptación completa, Vegeta ni auditorías durante el cierre documental. La matriz funcional no resuelve el pendiente de rotación de credenciales de `SECURITY_CREDENTIAL_ROTATION.md`.
