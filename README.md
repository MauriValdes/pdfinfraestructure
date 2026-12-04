# PDF async processing — guía integrada

Infraestructura de despliegue conjunto de cuatro repositorios: Gateway MS1, CRUD/orquestación MS3, extractor MS2 y este repositorio. La rama candidata es `integration/stage6-final`. Consulte la [matriz A01–A28](docs/STAGE7_ACCEPTANCE_MATRIX.md), el [estado Twelve-Factor](docs/TWELVE_FACTOR_STATUS.md), el [índice de evidencias](docs/DELIVERY_EVIDENCE_INDEX.md) y el [registro de credenciales](docs/SECURITY_CREDENTIAL_ROTATION.md).

## Arquitectura y responsabilidades

```text
Cliente --HTTP--> Traefik público (127.0.0.1:8080) --> MS1 --> MS3
                                                        |       |
                                      MongoDB + GridFS <-+       +--> worker durable
                                                                      |
worker --> Traefik interno (red privada) --> Consul Catalog --> MS2 × N
```

- **MS1 (`pdfapigateway`)**: entrada pública y proxy HTTP a MS3; no accede a MongoDB ni llama a MS2.
- **MS3 (`pdfcrudservice`)**: valida PDFs, deduplica por SHA-256, persiste metadata/original en MongoDB/GridFS y expone consulta. Responde `202` cuando la recepción es durable.
- **Worker**: proceso independiente del artefacto MS3; reclama jobs de Mongo atómicamente, lee GridFS, invoca MS2 y persiste resultados. Leases, heartbeat y fencing previenen escrituras de propietarios vencidos. Retries durables, hasta cinco intentos y ventana de diez minutos; Circuit Breaker local por worker.
- **MS2 (`pdfextractext`)**: extracción en memoria, stateless y sin MongoDB.
- **Consul**: catálogo individual de réplicas MS2 con TLS/ACL. Traefik interno selecciona instancias `passing`; Consul no almacena jobs.
- **GridFS** conserva archivos/chunks. La metadata y los chunks no forman una transacción multi-documento; reservas `uploading` y reconciliación cubren operaciones incompletas.

## Clonar e instalar desde cero

Requisitos: Git, Docker Engine/Desktop + Compose v2, Python 3.12+ y `uv`; OpenSSL para TLS de Consul. Clone los cuatro repositorios como hermanos:

```sh
git clone -b integration/stage6-final https://github.com/MauriValdes/pdfapigateway.git
git clone -b integration/stage6-final https://github.com/MauriValdes/pdfextractext.git
git clone -b integration/stage6-final https://github.com/MauriValdes/pdfcrudservice.git
git clone -b integration/stage6-final https://github.com/MauriValdes/pdfinfraestructure.git
```

Desde `pdfinfraestructure/`, cree `.env` desde `.env.example` (`Copy-Item .env.example .env` en PowerShell). Sustituya todos los marcadores `CAMBIAR_*` con credenciales aleatorias distintas y configure las URI Mongo/JSON de provisioning para el entorno. Codifique contraseñas de URI con percent-encoding. Nunca copie secretos de otros entornos, publique `.env` o `.secrets/`, ni imprima sus valores.

MongoDB inicializa roles al crearse un volumen nuevo vacío. La inicialización no reconcilia usuarios en un volumen existente. MS3/worker usan identidad de aplicación least-privilege; pruebas, backup, restore, inspector y bootstrap tienen identidades separadas. No usar root en runtime.

**Pendiente de provisioning desde limpio:** `.env.example` no incluye los tres valores requeridos por Compose: `PROVISION_MONGO_ROLE_MATRIX_JSON`, `PROVISION_MONGO_CONFIG_JSON` y `PROVISION_MONGO_PASSWORDS_JSON`. Deben prepararse a partir de `tests/mongo_privileges/roles.json`, del contrato de bases/usuarios y de passwords nuevos locales; no introducirlos en archivos versionados. Los módulos Python de bootstrap/provisioning Consul son librerías, no comandos CLI. Todavía no hay un flujo probado de una sola pasada que configure Mongo y emita los tokens ACL para un checkout limpio. Por eso `config --quiet` no se considera reproducible usando solo `.env.example`; este es un requisito pendiente de la entrega.

Para TLS local, genere CA y certificado servidor con `python scripts/generate_consul_certs.py`. Los archivos se guardan bajo `CONSUL_TLS_HOST_DIR` (por defecto `.secrets/consul/tls`); mantenga `ca-key.pem` y claves privadas fuera de Git. Consul usa API HTTPS con validación de CA y ACL deny-by-default. Las policies están en `consul/policies/`; scripts administrativos de bootstrap/provisioning en `scripts/consul_admin_bootstrap.py` y `scripts/consul_acl_provisioning.py`. Conserve tokens en almacén privado, use tokens distintos de mínimo privilegio para agente, MS2 y Traefik, y nunca use el token admin en runtime. No se implementa rotación automatizada. Los módulos existentes aún no tienen CLI de provisioning desde cero; ver el pendiente anterior.

## Despliegue y operación

Desde `pdfinfraestructure/`:

```sh
docker compose -f docker-compose.integration.yml config --quiet
docker compose -f docker-compose.integration.yml build
docker compose -f docker-compose.integration.yml up -d
docker compose -f docker-compose.integration.yml ps
```

Solo Traefik público publica puerto, limitado a `127.0.0.1:${TRAEFIK_PUBLIC_HOST_PORT:-8080}`. Mongo, Consul, APIs internas, worker y Traefik interno no publican puertos. El socket Docker llega a un proxy con API allowlist; sigue siendo un riesgo dependiente del host.

Escale MS2 y workers por separado:

```sh
docker compose -f docker-compose.integration.yml up -d --scale extract-service=2
docker compose -f docker-compose.integration.yml up -d --scale worker=2
```

El escalado es manual, sin autoscaling ni garantía de capacidad global. Para detener y conservar datos:

```sh
docker compose -f docker-compose.integration.yml down
```

No añada `--volumes` en el apagado normal: elimina datos persistentes. No elimine volúmenes históricos. Use nombre de proyecto exclusivo para entornos desechables.

## Endpoints reproducibles

PowerShell, con un PDF sintético local:

```powershell
$base = 'http://127.0.0.1:8080'
Invoke-RestMethod "$base/health"
$ticket = Invoke-RestMethod "$base/documents/" -Method Post -Form @{ file = Get-Item '.\sample.pdf' }
$ticket | ConvertTo-Json -Depth 8
Invoke-RestMethod "$base$($ticket.status_url)"
Invoke-RestMethod "$base/documents"
```

POST nuevo devuelve `202`, `Location` y `status_url`; mismo checksum devuelve `200` y reutiliza identidad. GET permite consultar `uploading`, `pending`, `processing`, `completed` y `failed`. `PATCH`/`DELETE` se rechazan. No hay ruta pública a `/extract`: solo está disponible en la red interna. Ejecute las demostraciones en un entorno desechable para no dejar fixtures.

## Pruebas y rendimiento

En cada repo, de forma independiente:

```sh
uv sync --locked
uv run --locked pytest -q
```

Infra: los mismos comandos desde esta carpeta. Pruebas runtime destructivas requieren el proyecto/base aislados y opt-in documentado; no usar el entorno habitual.

El harness A27 está en [`performance/async-e2e/`](performance/async-e2e/); instrucciones en su README e informe V0–V5 en `A27_RESULTS.md`. Seis tests locales pasan. Las mediciones históricas no se ejecutan al desplegar; requieren WSL/Linux, Docker, Vegeta 12.12.0 y corpus/proyecto/base nuevos. V0–V5 completaron 396/396 documentos válidos. En V3 no se observó backpressure hasta 5 solicitudes/s; 5/s es solo la tasa máxima probada, no capacidad máxima ni SLO. Diez `failed` del V0 diagnóstico se excluyen de los perfiles válidos.

## Limitaciones, seguridad y entrega

- Matrix, evidencia y límites criterio por criterio: [`docs/STAGE7_ACCEPTANCE_MATRIX.md`](docs/STAGE7_ACCEPTANCE_MATRIX.md).
- Informes y evidencias sanitizadas de ejecución: [`docs/evidence/stage7/`](docs/evidence/stage7/).
- Doce factores: [`docs/TWELVE_FACTOR_STATUS.md`](docs/TWELVE_FACTOR_STATUS.md).
- Etapas 6–7: [`docs/DELIVERY_EVIDENCE_INDEX.md`](docs/DELIVERY_EVIDENCE_INDEX.md).
- A26 y revisión técnica: [`docs/evidence/stage7-block2.4-security-review.md`](docs/evidence/stage7-block2.4-security-review.md).
- Credenciales históricas expuestas: estado de rotación no acreditado; véase [`docs/SECURITY_CREDENTIAL_ROTATION.md`](docs/SECURITY_CREDENTIAL_ROTATION.md). Deben ser rotadas/verificadas por sus responsables antes de aprobar el merge.
- MongoDB y Consul son nodos únicos en la topología académica. El Circuit Breaker es local; no se certificaron SLOs ni capacidad máxima.

README específicos de servicio: `pdfapigateway/README.md`, `pdfextractext/README.md`, `pdfcrudservice/README.md`. No fusionar PRs a `main` hasta resolver gates de seguridad y revisión.
