# Informe — Bloque 2.4 de Etapa 7 (A15, A21–A26 y A28)

**Fecha:** 4 de diciembre de 2026
**Entorno:** stack desechable `stage7b1-20261204`; candidato existente, sin rebuild ni cambios de código.
**Dictamen:** aceptación funcional de los escenarios ejecutados, con **A26 parcial**. La aceptación global de seguridad queda **bloqueada**, no aprobada, por hallazgos de dependencias/imágenes y exposición del socket Docker.

## Matriz de resultados

| Caso | Estado | Evidencia / límite |
|---|---|---|
| A15 — balanceo con N réplicas MS2 | **PASS** | Dos instancias con IDs únicos y checks `passing`; diez documentos terminaron, cinco solicitudes observadas por réplica. |
| A21 — registro de réplicas en Consul | **PASS** | Catalog informó dos IDs únicos, dos direcciones y checks saludables. |
| A22 — baja ordenada y caída abrupta | **PASS** | La baja ordenada retiró el registro vía deregistration. `SIGKILL` dejó la instancia `critical`, excluida de `passing`; la réplica se restauró. |
| A23 — entrada pública/interna y rutas | **PASS, alcance acotado** | Entrada pública operativa; `/admin`, ruta pública desconocida y combinaciones internas de path/método no contractuales devolvieron 404. Con ambas réplicas MS2 detenidas, POST interno a `/extract` devolvió 503. |
| A24 — Consul caído con Mongo sano | **PASS** | POST público aceptado con 202 mientras Consul estaba detenido; el documento alcanzó `completed`. Consul recuperó dos registros `passing`. |
| A25 — correlación durable entre servicios | **PASS** | Quince documentos runtime tuvieron hash de correlación coincidente, `processing_cycle_id` UUID y contenido sintético durable; los 15 hashes aparecieron en logs de MS1, MS3 y worker, y se repartieron 7/8 entre réplicas MS2. Sin ID raw en logs. |
| A26 — logs JSON, redacción y eventos retry/lease/breaker | **PARCIAL / NO PASS** | Logs del tráfico ejecutado fueron JSON y no expusieron el ID raw; B2.2/B2.3 acreditan retry, lease y breaker funcionales. No se encontraron eventos explícitos de transición lease/breaker para esta traza. MS2 registró nombres de archivo en claro; pendiente eliminar/redactar y repetir verificación. |
| A28 — reinicios seriales MS1/MS2/MS3/worker | **PASS** | Un trabajo por componente quedó durable `pending`, completó después de recuperación y el duplicado reutilizó la misma identidad. |

## Evidencia y método

- Reutilizada, sin repetir: evidencia E2E B5.3 para contrato HTTP, persistencia, redacción y limpieza; A16–A20 de Bloque 2.3 para retry/breaker; A12–A14 de Bloque 2.2 para lease/fencing.
- Las pruebas de escalado, outage y reinicio se hicieron con PDFs sintéticos y el stack desechable. No se ejecutaron Vegeta, carga, suites generales, cambios en `main` ni merges.
- Se verificó en Mongo el resultado durable de los quince fixtures y su ciclo UUID; se borraron documentos, archivos y chunks propios. Resultado de limpieza: 15 documentos/archivos retirados, cero documentos restantes para los prefijos de prueba.
- Sin cambios de código, commits o rebuilds. Los SHA del candidato son: MS1 `3e1d73c`, MS2 `801c20c`, MS3 `adf690f`, Infra `c22b04f`.

## Seguridad — gate pendiente

Los escaneos no permiten declarar aceptación global:

- `pip-audit` sobre exports `uv.lock` bloqueados: MS1 10 advisories en Starlette; MS2 23 en 5 paquetes; MS3 32 en 8 paquetes; Infra 0. Prioridad de triage: AnyIO/CVE-2026-63374 y certifi/CVE-2026-144304 (Critical según feed), `python-multipart` 0.0.26/CVE-2026-42561 y CVE-2026-53539 (High según feed), además de Starlette/PyMongo/dnspython. No se actualizaron dependencias; aplicabilidad y compatibilidad aún requieren resolución.
- Trivy 0.77.0: MS1 246 hallazgos (56 High); MS2 256 (58 High, 2 Critical); MS3 263 (63 High, 2 Critical); Mongo 269 (36 High, 1 Critical); Traefik escaneado. Son hallazgos combinados OS/runtime; los reportes completos no se publican. Consul no produjo reporte válido en esta ejecución por fallo del analizador de capas (“blob not found in tar”).
- Inspección Compose/runtime: solo Traefik público publica puerto y lo limita a `127.0.0.1:8080`; no se observaron `privileged` ni `cap_add`, ni puertos publicados de Mongo/Consul. Los nueve contenedores observados ejecutaban con UID 0/no configurado. Traefik público monta el socket Docker default/compartido con `:ro`; `ro` no limita las operaciones de la API del daemon. Requiere decisión/corrección antes de aceptar.
- Bandit: ningún hallazgo High. Infra conserva dos Medium B310 en `mongo_network_probe.py`, dirigidos al control HTTP loopback del probe; revisar su aislamiento y alcance antes de aceptar la excepción.
- Gitleaks no estaba instalado en el entorno; no se repitió SEC-01. El resultado histórico SEC-01 no se considera una comprobación nueva del estado actual.

## Actualización posterior del dictamen

Este documento conserva el resultado inicial del Bloque 2.4. La revisión posterior de A26/seguridad está en `../stage7-block2.4-security-review.md`; registra la corrección de redacción en MS2 y el triage runtime/dependencias. No use el dictamen inicial de este apartado como estado actual sin consultar esa revisión y `../../SECURITY_CREDENTIAL_ROTATION.md`.

## Estado final al cierre inicial

El stack quedó saludable, con `extract-service=2`, `worker=1`, Consul con dos servicios MS2 `passing` y health público 200. No iniciar Bloque 3 hasta resolver A26 y el gate de seguridad, o registrar aceptación formal con responsable/mitigación para los riesgos aplicables.
