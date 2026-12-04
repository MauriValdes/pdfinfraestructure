# Evidencia sanitizada — Bloque 2.4, Etapa 7

**Fecha:** 4 de diciembre de 2026 · **Stack:** `stage7b1-20261204`
Se omiten IDs de documentos, valores raw de correlación, credenciales, cuerpos PDF y contenido de errores upstream. Las correlaciones de las pruebas se conservan solo como SHA-256.

## Runtime A15/A21–A24

| Comprobación | Resultado |
|---|---|
| Catalog MS2 escalado | 2 IDs únicos, 2 direcciones, todos los checks `passing` |
| Solicitudes públicas con dos réplicas | 10 aceptadas y completadas; 5 solicitudes/logs atribuibles a cada instancia |
| Baja ordenada | Consul deregistration HTTP 200 y retiro de la instancia |
| Caída abrupta | Instancia muerta marcada `critical`; excluida de Catalog `passing`; réplica restaurada |
| Endpoints/rutas | `/admin` público y rutas no contractuales: 404 |
| Fallback sin backends | POST interno `/extract`: 503 |
| Consul indisponible | Mongo permaneció saludable; POST obtuvo 202 y el trabajo terminó `completed`; después se recuperaron 2 registros `passing` |

## A25 y trazabilidad de A28

Se verificaron 15 fixtures sintéticos: 10 del balanceo, 1 con Consul detenido y 4 de reinicio serial. Para todos:

- Estado durable final `completed`, intento único y texto sintético persistido.
- `processing_cycle_id` validado como UUID.
- Hash de `correlation_id` durable coincidente con el hash de la solicitud.
- Hash observado en logs de MS1, MS3 y worker; presencia repartida en las dos instancias MS2.
- No se encontró campo raw `correlation_id` ni el prefijo raw de correlación en los logs revisados.

Los reinicios de MS1, MS2, MS3 y worker se serializaron. En cada escenario el documento estaba durable `pending` antes del reinicio, terminó después de recuperar el componente y el POST duplicado devolvió la identidad previa.

**Limpieza:** todos los 15 documentos, archivos GridFS y chunks propios se retiraron después de verificar hashes, estados y contenido. Conteo residual para los prefijos de fixture: cero.

## A26 — límite de redacción/eventos

- Las líneas JSON revisadas en MS1/MS3/worker/MS2 conservaron formato JSON y no incluyeron el ID de correlación raw.
- En MS2, el mensaje de éxito registra el nombre de archivo (`extraction_service.py`, líneas 51–53); el error de parseo también interpola filename y texto de excepción (líneas 45–47). Los registros de esta prueba confirmaron la exposición con nombres sintéticos. No se considera A26 aprobado hasta redactar esos datos y volver a comprobar éxito/error.
- B2.2 acredita operaciones de lease/fencing; B2.3 acredita retries y transiciones de breaker. En los logs runtime recogidos ahora no aparecieron eventos explícitos de transición para lease/breaker ni eventos retry ligados a los hashes de esta traza. Brecha de observabilidad; no invalida por sí sola la evidencia funcional previa.

## Seguridad — inventario reproducible y hallazgos abiertos

### Dependencias y contenedores

`pip-audit` 2.10.1 se ejecutó sobre `uv export --locked --no-dev`:

| Repo | Advisories | Paquetes afectados |
|---|---:|---:|
| MS1 | 10 | Starlette |
| MS2 | 23 | 5 |
| MS3 | 32 | 8 |
| Infra | 0 | 0 |

Priorizar applicability/runtime y versiones corregidas de `python-multipart` 0.0.26 (CVE-2026-42561 y CVE-2026-53539), AnyIO 4.13.0 (CVE-2026-63374) y certifi 2026.2.25 (CVE-2026-144304); además, triagear Starlette, PyMongo, dnspython y demás entradas en los JSON. Las severidades citadas vienen de feeds de advisories y no sustituyen análisis de explotabilidad. No se actualizaron dependencias.

Trivy 0.77.0, por imagen:

| Imagen | Digest candidato | Hallazgos totales | High | Critical |
|---|---|---:|---:|---:|
| MS1 | `a8549f80…e502c8` | 246 | 56 | 0 |
| MS2 | `724e836b…90cb7d0` | 256 | 58 | 2 |
| MS3 | `0cf670b0…bf5578` | 263 | 63 | 2 |
| Mongo | `bdc216e9…de63c361` | 269 | 36 | 1 |
| Traefik | `traefik:v3.7.13` (`24841fe2…20e344a0`) | 68 | 18 | 0 |
| Consul | `hashicorp/consul:2.1.0` | **sin resultado** | — | — |

Los reportes incluyen principalmente dependencias OS además de paquetes Python; hay que priorizar paquetes alcanzables, exposición y versiones fijadas. Consul falló repetidamente en análisis de una capa (`file blobs/... not found in tar`), incluso usando `docker save`; queda pendiente obtener un escaneo válido.

### Configuración, código y secretos

- Compose efectivo: 8 servicios declarados; solo `traefik-public` publica `127.0.0.1:8080`. No `privileged`, no `cap_add`; DB y Consul sin puertos de host publicados.
- UID observado: 0 para Traefik público/interno, Consul, Mongo, MS1, MS2, MS3 y worker. Requiere evaluación y plan de usuario no-root.
- Traefik público tiene el socket Docker default/compartido montado read-only. `ro` protege escritura al archivo bind, no restringe la API del daemon; riesgo de alto impacto, bloqueante hasta eliminarlo o aprobar arquitectura alternativa con control efectivo.
- Bandit: MS1/MS2/MS3 sin High; Infra 2 Medium B310 en `scripts/mongo_network_probe.py`, llamadas HTTP al listener loopback de control. El control no publica puerto de host; documentar mitigación/aceptación tras revisión.
- Gitleaks no estaba disponible. SEC-01 no se repitió y no se afirma resultado nuevo.

### Reportes fuente

Los reportes detallados de scanner se conservaron fuera del repositorio y no se incluyen en la entrega:

- `pip-audit-ms1.json`, `pip-audit-ms2.json`, `pip-audit-ms3.json`, `pip-audit-infra.json`
- `bandit-ms1.json`, `bandit-ms2.json`, `bandit-ms3.json`, `bandit-infra.json`
- `trivy-reports/ms1.json`, `ms2.json`, `ms3.json`, `mongo.json`, `traefik.json`
- Consul no tuvo JSON válido en esa ejecución; el fallo está descrito en el informe histórico.

## Reutilización y límites

- B5.3 reutilizado para smoke E2E previo y correlación entre servicios; candidate image digests de B5.3 no cambiaron.
- Bloque 2.2 reutilizado para lease/fencing; Bloque 2.3 reutilizado para retries/breaker.
- No se repitieron SEC-01, laboratorios B5.1–B5.3, suites generales ni carga. No se ejecutó Vegeta.
- No hubo modificaciones de código ni commits. El estado `?? .secrets/` preexistente en clones MS3/Infra se dejó intacto.
