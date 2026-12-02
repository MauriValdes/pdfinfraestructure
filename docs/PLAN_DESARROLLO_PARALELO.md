# Plan de desarrollo paralelo — Etapas 5 y 6

## Propósito y fuente de referencia

Este documento organiza las responsabilidades, límites, dependencias y metodología de trabajo de A y B. La sección final define la planificación vigente para el trabajo posterior a la integración de las etapas 2–4.

La fuente oficial de arquitectura es [`docs/ARQUITECTURA_TECNICA.md`](ARQUITECTURA_TECNICA.md). Los detalles no especificados aquí se rigen por ese documento.

Las secciones 1–11 conservan el registro histórico de planificación de etapas 2 y 3; su estado inicial, ramas y seguimiento ya no describen el estado actual. La sección 12 y siguientes prevalecen para el trabajo futuro. Las etapas 2, 3 y 4 están cerradas según la base común y evidencia histórica que se registra en la arquitectura oficial.

## 1. Estado inicial histórico

- La Etapa 1 está finalizada y publicada.
- La base común de procesamiento está implementada.
- Estado de pruebas: **355 exitosas, 2 omitidas y ninguna fallida**.
- Commit base de `pdfcrudservice`: `b2725b8`.
- Commit de arquitectura en `pdfinfraestructure`: `a2bddd6`.
- Ambos desarrolladores tienen incorporados estos commits.

## 2. Organización de ramas

En `pdfcrudservice`:

| Rama | Uso |
|---|---|
| `main` | Código estable |
| `feature/async-api` | Trabajo del compañero B |
| `feature/pdf-worker` | Trabajo del compañero A |

Ambas ramas de trabajo están publicadas y parten del mismo commit. Las ramas de los demás repositorios se crearán cuando sean necesarias.

## 3. Responsabilidades del compañero B — Etapa 2

El compañero B es responsable de:

1. Orquestar la recepción de PDFs.
2. Adquirir y renovar la propiedad de carga.
3. Almacenar los PDFs de forma durable en GridFS.
4. Finalizar la carga atómicamente.
5. Gestionar la deduplicación y las solicitudes concurrentes.
6. Sustituir el flujo síncrono anterior.
7. Implementar las respuestas HTTP según la arquitectura.
8. Implementar la consulta de documentos y estados.
9. Aplicar las restricciones de `PATCH` y `DELETE`.
10. Integrar MS1 con MS3.
11. Añadir las pruebas unitarias y de integración correspondientes.

Áreas y archivos bajo su responsabilidad:

- `src/api/docs_api.py`
- `src/services/document_service.py`
- `src/repository/document_repository.py`
- Schemas públicos de la API.
- Configuración específica de recepción.
- `pdfapigateway`.
- Pruebas de las funcionalidades anteriores.

B no modifica la lógica de procesamiento del worker.

## 4. Responsabilidades del compañero A — Etapa 3

El compañero A es responsable de:

1. Crear el repositorio específico de procesamiento.
2. Añadir los índices MongoDB necesarios para procesamiento, según la arquitectura.
3. Implementar el reclamo atómico de trabajos.
4. Implementar el lease de procesamiento.
5. Implementar el heartbeat.
6. Gestionar el fencing token.
7. Gestionar `processing_cycle_id`.
8. Leer PDFs desde GridFS.
9. Implementar el cliente HTTP hacia MS2.
10. Persistir resultados de forma segura.
11. Implementar el worker como proceso independiente.
12. Añadir las pruebas unitarias y de integración correspondientes.

Ubicaciones acordadas:

- `pdfcrudservice/src/worker/`
- `pdfcrudservice/src/repository/processing_repository.py`

El worker tendrá su propio punto de entrada y configuración específica. No se creará un quinto repositorio.

A no modifica `document_repository.py`, `document_service.py` ni los endpoints públicos sin coordinación previa con B. Los reintentos avanzados, el circuit breaker y las demás funcionalidades de etapas posteriores se abordarán cuando corresponda.

## 5. Contrato compartido

- El punto de integración es un documento correctamente finalizado en estado `pending`, con `file_id` de tipo `ObjectId` asociado a un PDF persistido en GridFS.
- El worker solo reclama documentos `pending` cuyo `file_id` sea válido y cuyo `next_retry_at` esté ausente, sea nulo o haya vencido.
- La propiedad de carga es independiente de la propiedad de procesamiento.
- Un lease de carga vigente no impide procesar un documento correctamente finalizado.
- Los campos de procesamiento compartidos ya implementados son:
  - `worker_id`
  - `lease_until`
  - `heartbeat_at`
  - `fencing_token`
  - `processing_cycle_id`
  - `attempt_count`
  - `next_retry_at`
- `fencing_token` cambia por cada reclamación.
- `processing_cycle_id` y `attempt_count` se conservan durante los reintentos automáticos y la recuperación del mismo ciclo.
- Las escrituras del worker se realizan mediante operaciones atómicas protegidas por propiedad vigente y fencing token.
- La recuperación de documentos `processing` con lease vencido es una operación independiente.

Los demás detalles se rigen por la arquitectura técnica oficial.

## 6. Archivos compartidos

Los cambios en los siguientes componentes requieren coordinación previa:

- `src/models/document.py`
- `src/database/mongodb.py`
- `src/repository/gridfs_repository.py`
- Configuración compartida.
- Dependencias y archivos de lock.
- Configuración común de pytest.
- Dockerfile.
- Docker Compose.
- `.env.example`.
- Arquitectura técnica.

Antes de modificar un archivo compartido, comunicar el cambio al otro desarrollador y acordar quién será responsable de realizarlo e integrarlo. No versionar archivos `.env` ni credenciales.

## 7. Metodología de desarrollo

Ambos desarrolladores deberán respetar:

- Twelve-Factor App.
- TDD: RED, GREEN y REFACTOR cuando corresponda.
- Análisis acotado antes de implementar.
- Revisión del código y de los diffs.
- Pruebas unitarias.
- Pruebas de integración con MongoDB real cuando corresponda.
- Bases y credenciales de testing aisladas.
- Regresión completa antes de integrar.
- Commits pequeños y descriptivos.

No utilizar credenciales root para la ejecución normal de los servicios. No adelantar funcionalidades fuera del alcance asignado.

## 8. Metodología Git

- Cada integrante trabaja en su propia rama.
- Verificar la rama activa antes de modificar archivos.
- No realizar pushes directos a `main` durante el desarrollo de funcionalidades.
- Publicar avances mediante `git push` sobre la rama correspondiente.
- No utilizar force push.
- No agregar archivos indiscriminadamente con `git add .`.
- Integrar unidades funcionales validadas mediante Pull Requests.
- El otro integrante revisa los cambios antes de aprobar la integración.
- Resolver conflictos de forma coordinada.
- Sincronizar `main` y las ramas de trabajo después de las integraciones.

## 9. Validación independiente

- A no necesita esperar a que B termine la API asíncrona. Puede preparar documentos válidos mediante las primitivas de persistencia de la Etapa 1, almacenando PDFs reales en GridFS y finalizando la carga en una base de testing aislada.
- B puede validar el flujo de recepción sin que exista todavía un worker activo.

## 10. Integración conjunta

El worker no se activará en el entorno integrado hasta que se cumplan todas estas condiciones:

- La recepción asíncrona esté implementada y validada.
- El flujo síncrono anterior haya sido sustituido.
- El worker esté validado individualmente.
- Se hayan revisado los contratos compartidos.
- Se realicen las pruebas conjuntas correspondientes en un entorno aislado.

La decisión de integración debe evitar que dos mecanismos procesen simultáneamente el mismo documento.

## 11. Seguimiento

Las tareas comienzan pendientes de implementación. Actualizar esta tabla conforme se completen funcionalidades y se alcancen puntos de integración.

| Responsable | Tarea o entregable | Estado |
|---|---|---|
| B | Orquestación de recepción de PDFs | Pendiente |
| B | Propiedad de carga, lease y renovación | Pendiente |
| B | Almacenamiento durable en GridFS y finalización atómica | Pendiente |
| B | Deduplicación y solicitudes concurrentes | Pendiente |
| B | Sustitución del flujo síncrono y respuestas HTTP | Pendiente |
| B | Consulta de documentos y estados; restricciones de `PATCH` y `DELETE` | Pendiente |
| B | Integración MS1–MS3 | Pendiente |
| B | Pruebas de Etapa 2 y validación del flujo sin worker | Pendiente |
| A | Repositorio de procesamiento e índices necesarios | Pendiente |
| A | Reclamo atómico, lease, heartbeat y fencing | Pendiente |
| A | Gestión de `processing_cycle_id` y recuperación independiente | Pendiente |
| A | Lectura desde GridFS y cliente HTTP hacia MS2 | Pendiente |
| A | Persistencia protegida de resultados y proceso worker independiente | Pendiente |
| A | Pruebas de Etapa 3 y validación individual | Pendiente |
| A y B | Revisión de contratos y archivos compartidos | Pendiente |
| A y B | Pruebas conjuntas aisladas y decisión de integración | Pendiente |

---

## 12. Estado y base común vigente

Las etapas 2, 3 y 4 están cerradas e integradas en `main`; se verificó igualdad de los árboles Git respecto de la base revisada y hubo smoke test funcional posterior a los merges.

| Repositorio | Commit base |
|---|---|
| `pdfinfraestructure` | `d09ed0126eec2025b6bfeab7ecb52580cf0e0148` |
| `pdfapigateway` (MS1) | `8b1b0747863e717b6ccf7073abe2f302ad9ae411` |
| `pdfextractext` (MS2) | `f36f1ee6260189c6f17f2d74406901114b1ceae0` |
| `pdfcrudservice` (MS3) | `fbcddc1170e3d82b967cbde80c7707f389a59a98` |

La evidencia de Etapas 2–4 está en `docs/VALIDACION_INTEGRACION_ETAPAS_2_3_4.md`. El total histórico informado es 2.318 pruebas; no se afirma que se haya vuelto a ejecutar después de los merges. El smoke test posterior a merge validó aceptación asíncrona, consulta, checksum/idempotencia y procesamiento completo; conserva las limitaciones de enrutamiento y limpieza descritas en ese registro. A21–A28 y la aceptación global de Etapa 7 siguen sin considerarse aprobadas por ello.

## 13. Plan de Etapa 5 — B

Las unidades 5.1–5.9 están implementadas y validadas según la evidencia consolidada debajo. La Unidad 5.10 queda cerrada documentalmente. No quedan bloqueos obligatorios de Etapa 5; la aceptación global de Etapa 7 permanece separada.

| Unidad | Trabajo y dependencia principal | Responsable |
|---|---|---|
| 5.1 | Prueba aislada de compatibilidad Consul–Traefik, ACL, HTTPS y comportamiento de providers. Versiones validadas: `hashicorp/consul:2.1.0` y Traefik `v3.7.13`. | B — validada |
| 5.2 | Readiness local MS2: `/health` liveness, `/ready` 200/503 según inicialización, independiente de Consul y saturación; reutilizar lifespan. | B — validada |
| 5.3 | Configuración y cliente Consul MS2: IP individual resoluble, override `MS2_ADVERTISE_ADDRESS`, `httpx.AsyncClient` reutilizado, timeouts y backoff. Registro standalone deshabilitado. | B — validada |
| 5.4 | Consul persistente y seguro: servidor único modo normal, `bootstrap_expect=1`, nodo/datacenter estables, volumen independiente, HTTPS con CA, ACL deny-by-default y tokens de runtime mínimos. | B — validada |
| 5.5 | Registro/desregistro de cada réplica MS2, asíncrono y no bloqueante, identidad estable, shutdown best-effort. | B — validada |
| 5.6 | Reconciliación de registro por proceso y recuperación ante reinicio de Consul, sin registrar de nuevo instancias sanas innecesariamente. | B — validada |
| 5.7 | Traefik interno Consul Catalog, sin Docker discovery de MS2 ni backends duplicados. Traefik público conserva Docker provider para MS1. | B — validada |
| 5.8 | Router fallback File, regla contractual, health checks activos `/ready`, `strictChecks` y verificación de respuestas 503/404. | B — validada |
| 5.9 | Escalamiento independiente, balanceo real, resiliencia y aceptación A21–A24; sin límites globales o autoscaling sin medidas. | A y B — validada según evidencia comunicada |
| 5.10 | Documentación y cierre de Etapa 5 con evidencia y pendientes explícitos. | B — cerrada |

La configuración de routers usa misma regla `Host(\`traefik-internal\`) && Method(\`POST\`) && Path(\`/extract\`)`, mismo entrypoint, prioridad 1000 para catálogo y 1 para fallback File con load balancer vacío. No catch-all, retry middleware ni garantía de activación del fallback ante cualquier error. La topología Consul `integration_ms2`, TLS/ACL y parámetros iniciales de checks (10 s/2 s, initial critical y deregistro tras 5 min) se reportan validados para el entorno oficial y los escenarios aislados descritos en §13.1.

**Unidad transversal coordinada de B (correlación MS2):** implementar el contrato normativo de correlación en MS2, vinculada con 6.3; es una unidad independiente y no renumera 5.1–5.10.

**Corrección de aislamiento Compose:** ambos archivos Compose derivan nombres de redes de `COMPOSE_PROJECT_NAME`; las etiquetas Docker usan la misma variable y el nombre lógico correspondiente. El proyecto por defecto conserva `pdf-async-processing` o `pdfinfraestructure`, según el Compose. Los volúmenes Mongo/Consul de `docker-compose.integration.yml` conservan exactamente sus nombres legacy con el proyecto oficial y reciben nombres independientes bajo proyectos alternativos; el volumen implícito del Compose async conserva el nombre legacy por su project name predeterminado. Se eliminó el `container_name` global de Mongo. No cambió la topología, la segmentación ni el provider Consul Catalog.

**Aislamiento del descubrimiento Docker:** el provider Docker seleccionaba contenedores de todos los proyectos que compartían `proxy.scope`; con dos proyectos activos esto produjo alternancia comunicada de 5 respuestas HTTP 502 y 5 HTTP 200. La causa se confirmó revisando los tres providers Docker afectados: sus restricciones no incluían `com.docker.compose.project`. Se añadieron restricciones conjuntivas que conservan `proxy.scope` y requieren la identidad del proyecto Compose efectivo. El provider interno Consul Catalog de `docker-compose.integration.yml` no se modifica.

La prueba RED detectó la ausencia del filtro; GREEN y la regresión completa pasan. La validación real posterior confirmó aislamiento y enrutamiento simultáneo entre dos proyectos async-processing. Las restricciones de los proxies públicos también se comprobaron mediante configuración efectiva para dos proyectos.

### 13.1 Evidencia y cierre documental de Etapa 5

Resultados comunicados para esta consolidación (no se repitieron Docker ni pruebas):

| Alcance | Resultado informado |
|---|---|
| Laboratorio aislado `stage5-compatibility` | 20 passed en 1062.51 s: 17 pruebas reales de integración y 3 unitarias. |
| MS2 | 167 passed. Repositorio `pdfextractext`, rama `feature/stage5-ms2-consul`, HEAD `061e571` (referencia comunicada; no inspeccionado ni modificado en esta tarea). |
| Infraestructura | 176 passed, 8 skipped, 5 deselected. |
| Contratos de aislamiento | Siete pruebas estáticas aprobadas; ambos Compose renderizaron correctamente para dos proyectos alternativos, con redes y nombres de volúmenes independientes. |
| Descubrimiento y enrutamiento Docker | Dos proyectos async-processing simultáneos con redes independientes; restricciones por `proxy.scope` y `com.docker.compose.project`. Resultado: 10/10 HTTP 200 por proyecto. Proyecto A sin MS2: 5/5 HTTP 500; proyecto B operativo: 5/5 HTTP 200. Restricciones de ambos proxies públicos comprobadas en la configuración efectiva de dos proyectos. |
| Compatibilidad | Consul 2.1.0 y Traefik 3.7.13 validados conjuntamente. |
| Escenarios | TLS, ACL, registro/reconciliación, descubrimiento dinámico, balanceo, fallback, escalado 0→3, recuperación y tolerancia a fallos; identidad estable por contenedor, actualización de IP, rechazo de identidades obsoletas y eliminación automática de registros críticos confirmados; disponibilidad con Consul detenido y una réplica saludable; ausencia de reintentos de Traefik. |

Se consideran aprobadas las unidades 5.1–5.9 y A21–A24, y cerrada la Unidad 5.10, según la evidencia registrada. No queda un bloqueo obligatorio para el cierre de Etapa 5. Esto no representa aceptación global A01–A28. El enrutamiento público end-to-end completo y la verificación de almacenamiento aislado concurrente se comprobarán durante la aceptación global de Etapa 7; no se presentan como ejecutados aquí.

## 14. Contrato transversal de correlación — aprobado; implementación pendiente

La Unidad 6.1 está aprobada contractualmente por A y B; esto no significa que la implementación esté hecha.

- Header canónico `X-Correlation-ID`; 1–128 caracteres ASCII `[A-Za-z0-9._:-]`. Eliminar solo OWS exterior (`SP`, `HTAB`) y preservar el valor resultante válido.
- Ausente, inválido o múltiple: generar UUIDv4 canónico; no registrar valores descartados. Una sola instancia en forwarding y respuesta.
- Contexto aislado por request/task y limpiado ante error/cancelación.
- MS1 establece el efectivo del borde y lo conserva aunque upstream responda otro. MS3/MS2 revalidan solicitudes directas. Respuestas y errores de aplicación incluyen el efectivo; no se garantiza en errores de Traefik ni sin aplicación. Middleware MS2 incluye rechazos de admisión.
- Identidades durables distintas: `correlation_id` original e inmutable; `processing_correlation_id` del ciclo; `processing_cycle_id`; `document_id`; `worker_id`; fencing tokens.
- Primer ciclo usa la correlación original. Retries automáticos/reclaims conservan correlación efectiva y ciclo. Retry manual autorizado crea ciclo nuevo y persiste atómicamente como `processing_correlation_id` la correlación efectiva administrativa, sin sobrescribir el original.
- Histórico sin correlación durable: derivación exclusivamente operativa UUIDv5(NAMESPACE_URL, `pdf-processing:{document_id}:{processing_cycle_id}`), con representaciones canónicas. Si falta ciclo, asignarlo mediante claim existente antes de derivar. No persistir correlación de recepción ficticia. Retry manual histórico sigue el contrato general.
- POST duplicado y GET devuelven correlación efectiva de la solicitud actual sin modificar correlaciones persistidas; upload recovery conserva correlación original.
- Logs usan `correlation_id_hash`: SHA-256 de correlación efectiva UTF-8, hex minúsculo. No registrar IDs en claro indirectamente en headers, excepciones, debug o campos estructurados. El hash no garantiza confidencialidad ante valores predecibles; no HMAC ni gestión adicional de claves.
- Maintenance no fabrica correlaciones HTTP: utiliza identidades separadas `maintenance_run_id` y `operation_id`.

La implementación transversal se coordina entre B (MS2) y A (MS1, MS3/worker y Maintenance). No modificar unilateralmente componentes o archivos propiedad del otro.

### Vectores compartidos de conformidad

Los tres bordes HTTP (MS1, MS3 y MS2) aplican los mismos casos. El UUID generado debe ser UUIDv4 canónico; “regenerar” implica no propagar ni registrar el dato descartado.

| Entrada / condición | Resultado normativo |
|---|---|
| Header ausente | Generar UUIDv4; propagar/devolver una instancia efectiva. |
| `A` | Aceptar y preservar exactamente `A`. |
| `aZ09._:-` | Aceptar y preservar exactamente el valor. |
| `0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef` (128 ASCII válidos) | Aceptar; 128 es inclusivo. |
| 129 caracteres `a` | Inválido; generar UUIDv4; no registrar el valor recibido. |
| Cadena vacía o solo SP/HTAB | Inválido/efectivamente ausente; generar UUIDv4. |
| `  id-7<TAB>` | Quitar solo OWS exterior; aceptar y preservar `id-7`. |
| `id 7` | Inválido por espacio interior; regenerar. |
| `id,other` | Inválido; regenerar, incluso si un proxy concatenó headers repetidos. |
| Unicode, CR, LF, NUL, controles o tab interior | Inválido; regenerar sin registrar los bytes/valor descartado. |
| Dos instancias, incluso con casing distinto | Descartar ambas; generar UUIDv4; nunca first/last wins ni concatenación. |
| Nombre `x-correlation-id` y valor válido | Aceptar (nombre HTTP case-insensitive); emitir canónicamente `X-Correlation-ID`. |
| Valor con apariencia de secreto | La gramática no puede detectar semánticamente secretos; no es credencial ni autorización. Los logs nunca muestran el valor: solo su hash. |

**Vectores de flujo comunes:**

1. MS1 ante ausente/válido/inválido/repetido resuelve un valor y MS3 recibe exactamente una instancia efectiva.
2. MS1 devuelve el valor efectivo de entrada en éxito/error aunque upstream omita o responda otro; discrepancia es evento de protocolo sin IDs en claro.
3. MS3 y MS2 directos validan y generan localmente cuando aplique; request normal preserva el válido recibido.
4. Requests concurrentes no comparten contexto. Excepciones y cancelaciones también limpian el contexto.
5. POST duplicado responde/loggea la correlación de la solicitud actual y no cambia `correlation_id` ni `processing_correlation_id` durable.
6. GET devuelve correlación efectiva de la consulta actual y no modifica correlaciones persistidas.
7. Recuperación de upload usa el original durable; retries automáticos/reclaims conservan correlación efectiva y ciclo.
8. Retry manual autorizado conserva `correlation_id` original, crea ciclo nuevo y persiste atómicamente la correlación efectiva administrativa como `processing_correlation_id` del nuevo ciclo.
9. Histórico sin correlación de recepción permanece sin `correlation_id`; después de asignar/fijar el ciclo se deriva solo operativamente UUIDv5 con NAMESPACE_URL y `pdf-processing:{document_id}:{processing_cycle_id}`.
10. Logs no contienen valores inválidos/repetidos, IDs de correlación en claro, secretos ni PDF; evento identifica fuente reception/legacy_processing sin atribuir el UUIDv5 a una recepción.

## 15. Plan de Etapa 6 — mantenimiento y operación

Etapa 6 corresponde principalmente a A, con MS2/infraestructura compartida coordinada por B. Las unidades de abajo son planificación; no indican implementación. Mantienen numeración, contratos, dependencias, validaciones y responsables del plan detallado fuente, subordinados a los acuerdos definitivos de correlación de §14 y al orden de este plan.

### 15.1 Bloques y orden definitivo de ejecución

| Orden | Bloque | Unidades | Salida |
|---|---|---|---|
| I | Contratos y observabilidad | 6.1–6.3 | Contrato, correlación MS3/worker y borde MS1/MS2. |
| II | Retry manual | 6.4–6.5 | Historial compatible con BSON, transición y endpoint interno protegido. |
| III | Privilegios Mongo | 6.11–6.12 | Inventario y provisión no destructiva, antes de integrar/probar los procesos que usan estos roles. |
| IV | Maintenance y reconciliación | 6.6–6.10 | Entry point, reconciliación online, cleanup completed y modo offline. Solo 6.6 se habilita después de 6.12. |
| V | Backup/restore | 6.13–6.15 | Dump, retención/scheduling y restore aislado; dependen de 6.9 y roles 6.11–6.12. |
| VI | Integración y cierre | 6.16 | Regresiones, hardening, documentación y evidencia, sin declarar aceptación Etapa 7. |

Dependencias ordenadas:

1. Ejecutar **6.1 y 6.11 en paralelo**: 6.11 inventaría operaciones y namespaces previstos desde el código/contratos; no depende de implementar maintenance, backup o restore.
2. Completar **6.12** después de 6.11: crear/probar roles en Mongo desechable y provisionamiento para volúmenes nuevos y preexistentes. Runtime normal sin root.
3. Completar **6.2.1→6.2.2 y 6.3**; B implementa MS2 coordinadamente.
4. **6.4.1→6.4.2→6.5**: decidir historial BSON, transición atómica y luego endpoint/transporte.
5. **6.6.1→6.6.2** con identidades de 6.12; B integra servicio/perfil Compose disabled-by-default.
6. **6.7.1→6.7.2**; no asociar ni limpiar hasta demostrar identidad, integridad y estabilidad. **6.8** además requiere auditar referencias e inmutabilidad.
7. **6.9.1→6.9.2→6.10**. Si aislamiento de red o recovery no se demuestra, solo modo read-only; no declarar satisfechos los requisitos destructivos.
8. **6.13.1→6.13.2→6.14→6.15.1→6.15.2**, con 6.9/6.11/6.12 previas.
9. **6.16** integra unidades y evidencia.

La réplica inicial de maintenance no demuestra exclusión. No duplicar claims/recovery/retries/heartbeat del worker; no introducir broker, Saga, transacciones multidocumento, colección de coordinación ni mecanismos nuevos unilateralmente.

### 15.2 Unidades 6.1–6.5 — contrato, observabilidad y retry

| Unidad | Objetivo, dependencias y alcance | Aceptación y validación | Responsable |
|---|---|---|---|
| **6.1 — Contrato común de correlation ID** | Aprobar contrato transversal y vectores §14. Sin dependencias; bloquea 6.2 y las partes de correlación de 6.3/6.5/6.7. Reutilizar logging/redaction y `processing_cycle_id`; excluye tracing/metrics como plataforma, autorización por correlation y cambios fuera de alcance. | A/B aprueban un contrato único sin ambigüedad de persistencia, duplicados, ciclos ni vectores. Revisión documental; no requiere suites por ser documental. | A propone; B aprueba MS2/infra. **Contractualmente aprobada; no implementada.** |
| **6.2 — Correlación MS3 y worker** | Depende de 6.1 y base MS3 común. Persistencia de correlation de recepción en reserva, contexto async, respuesta MS3 si aplica, propagación worker→MS2 y logs hash-only; duplicate no sobrescribe. Legacy backward-compatible. Retry manual usa la correlación administrativa durable del nuevo ciclo según §14. | Pruebas missing/invalid, persistencia y lectura tras restart lógico, interleaving de tareas, duplicate, worker header y redaction; integración Mongo aislada; write ambiguo no duplica ni pierde correlación. | A. |
| **6.3 — Correlación/observabilidad MS1 y MS2** | Depende de 6.1 y de interfaz acordada de 6.2. MS1 normaliza/reenvía/responde; MS2 valida, registra y responde según §14; señales locales mínimas, sin vendor/collector/SLO nuevos. | Proxy transparente, missing/invalid/valid, errores/redaction, concurrencia y pruebas interservicios aisladas; A25 verificable y sin secretos/URI/PDF. | A: MS1; B: MS2; revisión conjunta. |
| **6.4 — Política y persistencia de retry manual** | Depende de 6.1 y decisión de historial/modelo. Define elegibilidad, transición y registro de ciclos; conservar historia completa y no inventar la legacy. Bloquea el endpoint hasta resolver el límite BSON. | Estado/error elegible, original, cleanup, ciclo/fence, historial y legacy; concurrencia worker/admin y update ambiguo/readback. Si no cabe historia, rechazar antes de mutar, sin truncar/purgar. | A; cambios compartidos requieren coordinación B. |
| **6.5 — Endpoint administrativo de retry** | Depende de 6.4, 6.1 y transporte/red segura acordada con B. Ruta candidata `POST /admin/documents/{document_id}/retry`; status 401 ausente/inválida, 403 autenticado sin permiso, 404 inexistente, 409 no elegible/condición concurrente, 202 al programar. No Gateway/Traefik público. | Principal válido sin `documents:retry` prueba 403 real; 401/403 no mutan; retry único, auditoría redactada, original íntegro, update condicional y readback ante ambigüedad. Verificar que Gateway no lo proxy. | A; B revisa transporte/rutas e integra infraestructura. |

**Subunidades:**
**6.2.1 — Persistencia/contexto MS3:** aceptar valor normalizado, persistir con reserva, contexto aislado, duplicados no sobrescriben. Depende de 6.1. Commit separado; unitarias más Mongo/legacy. Responsable A, con coordinación de modelo B.
**6.2.2 — Propagación worker→MS2:** recuperar correlation durable, conservar retries/reclaim, adjuntar header y registrar ciclo separado. Depende de 6.2.1/6.1. Probar restart lógico, concurrencia y redaction. Responsable A.
**6.4.1 — Contrato de historial BSON-safe:** formato append-only, campos auditables, margen/tamaño y política de rechazo previo sin truncar; si embebido no garantiza retención, detener y elevar decisión A/B sin crear colección. Depende de 6.1. A propone; B aprueba cambios de esquema.
**6.4.2 — Transición manual atómica:** `failed→pending`, nuevo UUID cycle, `attempt_count=0`, liberar/inutilizar ownership/fence anterior, conservar historia; update condicional como linealización. Depende de 6.4.1. Mongo aislado prueba dos admins, carrera worker y ambigüedad. Responsable A.

### 15.3 Unidades 6.6–6.10 — Maintenance y reconciliación

| Unidad | Objetivo, dependencias y alcance | Aceptación y validación | Responsable |
|---|---|---|---|
| **6.6 — Proceso maintenance/lifecycle** | Entry point separado en imagen MS3, perfil `maintenance`, `MAINTENANCE_ENABLED=false`, cliente/manager Mongo independiente. Depende de 6.11–6.12 para integración con roles; no HTTP/Consul/MS2/Traefik; inicialmente report-only. | Disabled-by-default, configuración inválida rechazada, conexión/reconexión y cierre/cancelación seguros, sin loops ni acciones destructivas por defecto. | A; B integra Compose y `.env.example`. |
| **6.7 — Reconciliación online de uploads** | Depende de 6.6 y 6.12 y de comprobar metadata/cesación. Descubrir `uploading`, clasificar activo/abandonado, identificar artefacto inequívocamente, verificar metadata/chunks/longitud/checksum y asociar solo con las cinco condiciones atómicas. Nunca borrar por edad/lease solamente. | Activos intactos; candidato ambiguo/parcial se conserva; concurrencia de POST/owner/lease/fence y Mongo ambiguo; asociación solo con integridad, estabilidad y ownership demostrados. Si no se demuestra cesación, association online queda bloqueada y se exige gate offline. | A; cambios de modelo/metadata con B. |
| **6.8 — Cleanup online de original completed** | Depende de 6.6 y auditoría de inmutabilidad de `file_id`/referencias. Solo `completed` con `original_cleanup_status=pending`; revalidar documento, file_id, ciclo y marcador; borrar ObjectId exacto y confirmar tras comprobar ausencia de `fs.files` y `fs.chunks`. Nunca `failed`. | Delete/verify/confirm idempotentes; fallos ambiguos no confirman; referencias compartidas o mutables bloquean; completed no revierte ni reextrae; failed conserva original. | A; invariantes compartidas con B. |
| **6.9 — Protocolo de exclusividad offline** | Depende de 6.6, 6.7, 6.12 y coordinación de red B. Lock serializa operadores, pero no es garantía. Drenar, bloquear conexiones nuevas/existentes writer mediante red efectiva, controlar restart, recuperar Mongo aislado, probar conexiones permitidas/denegadas y journalizar fases. | Gate `safe_to_mutate` solo con aislamiento/recovery/probes comprobados; cualquier fallo deja read-only. Interrupción exige repetir preflight; nunca reanuda delete automáticamente. | A diseña/prueba; B integra enforcement Compose/red/host. |
| **6.10 — Reconciliación offline e inventario** | Depende de 6.9 aceptada y 6.7/6.8. Inventario read-only primero; clasificar completos, parciales, ambiguos, huérfanos, shared refs e históricos; revalidar inmediatamente antes de acción. | Ningún delete en unknown/shared/active/ambiguous; conservar reservas sin archivo; identidad/checksum/referencias inequívocos; journal reanudable sin repetir acción ciegamente. | A; nuevas políticas de huérfanos requieren acuerdo A/B. |

**Subunidades:**
**6.6.1 — Configuración y entrypoint inerte:** depende de 6.11–6.12 para pruebas con roles; default disabled, validación de parámetros, sin side effects. Responsable A.
**6.6.2 — Lifecycle Mongo/reconexión:** depende de 6.6.1 y 6.12; cliente por proceso, backoff, señales y cierre ordenado. Responsable A.
**6.7.1 — Selección/clasificación de uploads:** depende de 6.6.1–6.6.2 y 6.12; report-only, fairness por lotes, no robar lease vigente ni emparejar por edad/nombre. Responsable A.
**6.7.2 — Estabilidad/integridad/asociación:** depende de 6.7.1 y del gate probatorio 6.9; prueba sobre versión integrada de GridFS/driver que metadata final implica stream cerrado y ausencia de futuras escrituras; si no, requiere offline. Probar writer pausado pre/post close, chunks faltantes, takeover y operación ambigua. Responsable A; modelo coordinado con B.
**6.9.1 — Cuarentena efectiva de redes writer:** depende de 6.6/6.12 y cambios compartidos de red; allowlist permite solo controlador y luego cliente offline; prueba denied/allowed y sesiones existentes, restart policy y writer externo. Responsable de integración B, A aporta contrato/tests.
**6.9.2 — Drenaje, recuperación y journal:** depende de 6.9.1; cerrar/reiniciar/recuperar Mongo aislado y journal fail-closed. Interrupción en cada fase solo reanuda tras preflight completo. Responsable A; B revisa orquestación.

### 15.4 Unidades 6.11–6.16 — privilegios, backup/restore e integración

| Unidad | Objetivo, dependencias y alcance | Aceptación y validación | Responsable |
|---|---|---|---|
| **6.11 — Auditoría/matriz privilegios Mongo** | Puede correr en paralelo a 6.1 y no depende de implementación funcional. Inventariar operaciones/namespaces reales para API, worker, maintenance, backup, restore/testing; derivar roles mínimos; inspeccionar provision script sin modificar hasta definirlo. | Pruebas positivas/negativas en Mongo desechable para DB ajena, dropDatabase, userAdmin y operaciones innecesarias; matriz documentada antes de habilitar procesos nuevos. | A; revisión B. |
| **6.12 — Provisionamiento/retirada de root runtime** | Depende de 6.11 y coordinación B sobre Compose/env. Provisionamiento idempotente y no destructivo para Mongo nuevo y existente; separar admin, app (inicialmente compartida), backup, restore y testing. | Double-run, volumen inicializado, fallos parciales, permisos positivos/negativos; runtime app sin root; no borrar usuarios/datos automáticamente. Debe terminar antes de integrar/probar 6.6 y antes de credenciales de backup/restore. | A: script/roles; B: Compose/env/README. |
| **6.13 — CLI de backup: ventana, dump y artefacto válido** | Depende de 6.9, 6.11–6.12, destino/formato acordado. `mongodump --archive` bajo ventana sin writers, temp, exit code, SHA-256, manifiesto, validación y publicación atómica; incluir documents y GridFS. | Mongo efímero con documents/files/chunks; auth/tool/disk/signal/solape; solo marcar válido tras dump/validación/hash. Fallo conserva anteriores. | A herramienta; B destino/host/seguridad. |
| **6.14 — Scheduling, retención y recuperación** | Depende de 6.13, 6.9 y destino/horario aprobados. Un run, backup diario, siete últimos válidos fuera del volumen Mongo; scheduler desacoplado de maintenance online y no activo por defecto en Compose de desarrollo. | Nuevos válidos se publican antes de purgar; fallos/interrupción/symlink/ruta/espacio/solape no eliminan copias anteriores; mantener estado inspeccionable y alerta por fallo/antigüedad. | A lógica; B host/Compose/config. |
| **6.15 — Restore aislado y verificación** | Depende de 6.12, 6.13 y entorno aislado acordado. Worker/maintenance deshabilitados, target allowlisted, confirmación explícita; no restore destructivo in-place como camino normal. | Hash/versión, índices, estados, checksum/tamaño PDF, correspondencia documento↔metadata↔chunks, huérfanos/referencias; informe de anomalías y aprobación explícita antes de reanudar; sin repair/retry automático. | A; B topología/runbook. |
| **6.16 — Integración, hardening y cierre Etapa 6** | Depende de 6.1–6.15, composición Etapa 5 y revisión B. Integra runbooks, permisos, lifecycle, redaction, scripts y evidencia en entornos desechables. Maintenance no depende de Consul/MS2; outage Mongo implica backoff/cierre seguro. | Validaciones completas de repos afectados y escenarios interservicio/offline/backup-restore; cada garantía clasificada implementada-validada, implementada-disabled o bloqueada. Bloqueado no cuenta como cierre; A01–A28 quedan para Etapa 7. | A coordina; B integra MS2/Compose/docs compartidos y revisa. |

**Subunidades:**
**6.13.1 — Dump a temporal:** depende de 6.9 y 6.11–6.12; lock single-run, compatibilidad de tools, `mongodump --archive`, incluye documents/fs.files/fs.chunks; salida aún no es copia válida. A.
**6.13.2 — Verificación/publicación atómica:** depende de 6.13.1 y destino acordado; valida archivo, SHA-256, manifiesto e integridad legible/restore check; rename atómico solo tras aprobar. A; B destino/config.
**6.15.1 — Restore aislado:** depende de 6.12 y artefacto 6.13.2; valida hash/versión/target allowlist y restaura con identidad dedicada, servicios deshabilitados; nunca puede escribir al origen. A.
**6.15.2 — Verificación/reanudación controlada:** depende de 6.15.1; valida índices, estados, documentos, checksum/tamaño, referencias/chunks/legacy; informa anomalías y requiere aprobación antes de habilitar procesamiento. A; runbook con B.

### 15.5 Pruebas, coordinación y criterios de cierre

- Por unidad: RED/GREEN para garantías funcionales; no fabricar RED documental/config declarativa. Mongo/GridFS, auth efectiva, concurrencia, subprocess/señales/paths/ACL/lock y fallos ambiguos en entornos aislados.
- Regresión según repositorio y alcance; las instrucciones de pruebas del plan fuente pertenecen a la fase de implementación, no se ejecutan durante esta consolidación documental.
- Prohibido usar DB/volúmenes conservados para tests, dump/restore, scanners o scripts. Usar DB/volúmenes efímeros y credencial testing.
- Coordinar con B contratos, campos/modelo, retry status/DTO, transporte admin, Compose/perfil, networking fail-closed, backup destino/ACL/horario, restore target y documentación compartida. B es propietario de Compose, `.env.example`, `.gitignore`, README e integración de cambios comunes.
- Gates materiales del propio plan: preservar historia manual dentro del límite BSON; transporte admin protegido; roles mínimos; estabilidad GridFS probada; aislamiento efectivo de todos los writers; red/Compose integradas; destino/scheduler acordados. Fail-closed es mitigación, no aceptación de un requisito obligatorio no demostrado.
- El cierre documenta evidencia por unidad y distingue: implementado y validado; implementado pero disabled-by-default; bloqueado por garantía no demostrada. Etapa 6 no está completa con requisito obligatorio solo bloqueado. No sustituye la aceptación Etapa 7 A01–A28.

### 15.6 Checklist de unidades (todas pendientes de implementación)

- [ ] 6.1 contrato aprobado (contractualmente aprobado; implementación pendiente).
- [ ] 6.2.1 persistencia/contexto MS3; [ ] 6.2.2 propagación worker.
- [ ] 6.3 correlación/observabilidad MS1 y MS2.
- [ ] 6.4.1 historial BSON; [ ] 6.4.2 transición atómica; [ ] 6.5 endpoint admin seguro.
- [ ] 6.6.1 entrypoint/config; [ ] 6.6.2 lifecycle Mongo.
- [ ] 6.7.1 clasificación uploads; [ ] 6.7.2 estabilidad/integridad/asociación; [ ] 6.8 cleanup completed.
- [ ] 6.9.1 aislamiento de red; [ ] 6.9.2 drain/recovery/journal; [ ] 6.10 reconcile offline.
- [ ] 6.11 matriz roles; [ ] 6.12 provisión no destructiva.
- [ ] 6.13.1 dump temporal; [ ] 6.13.2 validar/publicar; [ ] 6.14 scheduling/retención.
- [ ] 6.15.1 restore aislado; [ ] 6.15.2 verificación/reanudación; [ ] 6.16 integración y evidencia.

## 16. Responsabilidades, propiedad y ramas

| Responsable | Alcance y archivos principales |
|---|---|
| A | MS3, worker y Maintenance en `pdfcrudservice`; observabilidad de MS1; retry administrativo; seguridad/provisionamiento MongoDB; herramientas independientes de Maintenance, backup y restore; pruebas/documentación de sus componentes. |
| B | MS2 completo; Etapa 5; Consul y Traefik; correlación de MS2; archivos compartidos de infraestructura: Compose, `.env.example`, `.gitignore`, README; integrar necesidades de infraestructura planteadas por A; consolidación documental común. |

A puede desarrollar herramientas independientes en infraestructura sin editar los archivos compartidos de propiedad de B. No hacer cambios unilaterales en los archivos del otro responsable.

Las siguientes ramas partirán de `main` después de aprobar e integrar esta documentación. No se crean con este plan:

| Repositorio | Responsable | Rama acordada |
|---|---|---|
| `pdfcrudservice` | A | `feature/stage6-maintenance` |
| `pdfapigateway` | A | `feature/stage6-observability` |
| `pdfinfraestructure` | A | `feature/stage6-maintenance-tools` |
| `pdfextractext` | B | `feature/stage5-ms2-consul` |
| `pdfinfraestructure` | B | `feature/stage5-consul-traefik` |

## 17. Protocolo autónomo y coordinación

Dentro del contrato aprobado, cada responsable puede avanzar sin aprobaciones por unidad: implementación interna, arquitectura de módulos, pruebas aisladas, refactorizaciones compatibles, correcciones y commits en su rama propia. Elegir detalles razonables compatibles y registrar decisiones; no inventar requisitos ni ampliar alcance.

Coordinar cambios de contratos, archivos del otro responsable, modelos/persistencia compartidos incompatibles, decisiones aprobadas, dependencias nuevas de infraestructura compartida, riesgos graves de seguridad/integridad, bloqueos reales e integración final. Agrupar consultas. No exigir aprobación conjunta por detalles internos.

Aplican las salvaguardas Git existentes: no pushes directos a main para desarrollo, no force push, revisar diffs, integrar mediante PR y ejecutar pruebas/regresión según alcance antes de integrar.

## 18. Estado del seguimiento

Las etapas 2–4 están cerradas. En Etapa 5, 5.1–5.9 y A21–A24 están validadas según §13.1 y 5.10 está cerrada; no queda bloqueo obligatorio para el cierre de Etapa 5. La aceptación global A01–A28, incluyendo enrutamiento público end-to-end completo y almacenamiento aislado concurrente, pertenece a Etapa 7 y no se declara ejecutada. Implementación del contrato 6.1/6.3 y Maintenance/Etapa 6 siguen pendientes; 6.1 está aprobada contractualmente, no implementada.
