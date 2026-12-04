# Índice de evidencia — Etapas 6 y 7

## Etapa 6

- [`STAGE6_FINAL_CLOSURE.md`](STAGE6_FINAL_CLOSURE.md): integración final, B5.1–B5.3, regresiones y límites.
- [`evidence/stage6-final/evidence.json`](evidence/stage6-final/evidence.json): manifiesto sanitizado; omite secretos, rutas privadas, logs crudos e información PDF.
- [`PLAN_DESARROLLO_PARALELO.md`](PLAN_DESARROLLO_PARALELO.md): dependencias y plan de unidades.
- Se reutiliza evidencia previa donde así lo dicen los informes; no se atribuye reejecución al cierre documental.

## Etapa 7

- [`STAGE7_ACCEPTANCE_MATRIX.md`](STAGE7_ACCEPTANCE_MATRIX.md): resultado, evidencia y limitaciones de A01–A28.
- Informes y evidencias sanitizadas de los Bloques 2.1–2.4: [`evidence/stage7/`](evidence/stage7/).
- A27: [`../performance/async-e2e/A27_RESULTS.md`](../performance/async-e2e/A27_RESULTS.md), instrucciones, harness, seis tests y resúmenes JSON sanitizados en `../performance/async-e2e/evidence/2026-12-04/`.
- A26/security: [`evidence/stage7-block2.4-security-review.md`](evidence/stage7-block2.4-security-review.md); suplementa el informe inicial de Bloque 2.4.
- Twelve-Factor: [`TWELVE_FACTOR_STATUS.md`](TWELVE_FACTOR_STATUS.md).
- Credenciales: [`SECURITY_CREDENTIAL_ROTATION.md`](SECURITY_CREDENTIAL_ROTATION.md).
- Reproducibilidad desde cero y smoke mínimo: [`evidence/stage7/REPRODUCIBILIDAD_DESDE_CERO.md`](evidence/stage7/REPRODUCIBILIDAD_DESDE_CERO.md). La entrega arranca desde cuatro clones limpios; el gate de credenciales históricas sigue abierto por falta de confirmación del propietario.

## Datos excluidos

No se publican `.env`, `.secrets/`, claves privadas, tokens, datos Mongo, PDFs privados, logs crudos, targets/corpus con datos de perfil ni `results.bin`. Los 10 fallos del V0 diagnóstico permanecen separados de los perfiles válidos. No se repitieron aceptación completa, Vegeta o auditorías en el cierre documental. No se fusionó ninguna PR a `main`.
