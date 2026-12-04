# Estado de Twelve-Factor App

Evaluación de la implementación integrada final. `PLAN_CORRECCION_12_FACTORES.md` documenta el diagnóstico inicial, no el estado actual. Las referencias principales son Compose integrado, `.env.example`, los cuatro repositorios, `docs/ARQUITECTURA_TECNICA.md` y la evidencia Stage 6/7.

| # | Factor | Estado | Evidencia y límite |
|---|---|---|---|
| 1 | Codebase | Cumple | Cuatro repositorios Git separados; cada servicio mantiene responsabilidad y README propio. No se extrae librería compartida. |
| 2 | Dependencies | Cumple con excepciones evaluadas | Manifiestos y lockfiles `uv.lock`; revisión de advisories en `docs/evidence/stage7-block2.4-security-review.md`. No se afirma cero vulnerabilidades. |
| 3 | Config | Cumple con secretos manuales | Variables externas y `.env.example`; `.env`/`.secrets` privados, TLS y ACL. No hay rotación automatizada; exposición histórica sin rotación acreditada se registra aparte. |
| 4 | Backing Services | Cumple con límites | Mongo, Consul y MS2 por redes/interfaces; Mongo/GridFS es fuente de verdad y Consul solo discovery. Mongo y Consul son nodos únicos. |
| 5 | Build, Release, Run | Cumple en Compose | Construcción desde contextos hermanos, config separada y comandos explícitos. Sin pipeline de release/registry descrito como parte de esta entrega. |
| 6 | Processes | Cumple | MS2 stateless; trabajos/archivos/resultados durables en Mongo/GridFS; worker separado. |
| 7 | Port Binding | Cumple | Servicios escuchan en 8000; solo Traefik público se expone al host, en loopback. |
| 8 | Concurrency | Cumple, capacidad no certificada | Escala manual independiente de worker/MS2; claims/leases/fencing y admisión por réplica. Sin autoscaling, capacidad global o SLO. |
| 9 | Disposability | Cumple con límites operativos | Reinicio/recuperación A22/A28, healthchecks, restart y deregistration best-effort. No garantiza drenaje exacto ante kill abrupto. |
| 10 | Dev/Prod Parity | Parcial | Compose integrado refleja la arquitectura objetivo; Compose aislados de pruebas son deliberados. No existe ambiente productivo ni paridad externa certificada. |
| 11 | Logs | Cumple en escenarios observados | JSON, correlation hash-only, redacción y eventos retry/lease/breaker (A25/A26). El rechazo breaker está cubierto por test. |
| 12 | Admin Processes | Cumple con guardas | Scripts separados para TLS, ACL, provisioning, maintenance y backup/restore; operaciones Stage 6 deshabilitadas por defecto y fail-closed. |

## Conclusión

Los doce factores tienen implementación o excepción explícita; esto no certifica operación productiva. Límites principales: rotación manual de secretos, nodos únicos, excepciones de advisories basadas en rutas/configuración, y ausencia de objetivos de rendimiento. Ver matriz A01–A28 para evidencia funcional.
