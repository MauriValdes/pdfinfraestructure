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

Requisitos: Git, Docker Engine + Compose v2, Python 3.12+ y `uv`, OpenSSL. En Windows use Ubuntu/WSL2 para ejecutar Docker, OpenSSL y el setup, porque los permisos POSIX de claves TLS deben preservarse. Clone los cuatro repositorios como hermanos:

```sh
git clone -b integration/stage6-final https://github.com/MauriValdes/pdfapigateway.git
git clone -b integration/stage6-final https://github.com/MauriValdes/pdfextractext.git
git clone -b integration/stage6-final https://github.com/MauriValdes/pdfcrudservice.git
git clone -b integration/stage6-final https://github.com/MauriValdes/pdfinfraestructure.git
```

Desde `pdfinfraestructure/`, genere una configuración local privada y credenciales aleatorias nuevas:

```sh
uv sync --locked
uv run --locked python -m scripts.local_setup init
```

El comando falla si ya existe `.env` y no lo sobrescribe; tampoco reutiliza credenciales de otro entorno. Crea TLS de Consul en `.secrets/consul/tls/`, incluyendo una CA privada. No copie ni publique `.env` o `.secrets/`, ni imprima sus valores. Si ya existe configuración local, consérvela y siga el procedimiento de su propietario; no la regenere.

MongoDB inicializa roles al crearse un volumen nuevo vacío. La inicialización no reconcilia usuarios en un volumen existente. MS3/worker usan identidad de aplicación least-privilege; pruebas, backup, restore, inspector y bootstrap tienen identidades separadas. No usar root en runtime.

En un volumen Mongo vacío, el Compose ejecuta el provisioner versionado de roles con la matriz aprobada y secretos nuevos del `.env`. No lo use para inicializar un volumen con datos preexistentes.

Consul usa HTTPS con validación de CA y ACL deny-by-default. Después de inicializar las identidades Mongo y Consul, ejecute desde `pdfinfraestructure/`:

```sh
docker compose --env-file .env -f docker-compose.integration.yml up -d --wait db consul
docker compose --env-file .env -f docker-compose.integration.yml run --rm --build consul-setup
docker compose --env-file .env -f docker-compose.integration.yml up -d --build --wait
docker compose --env-file .env -f docker-compose.integration.yml ps
```

El primer arranque espera que Mongo y Consul estén sanos; Consul no publica puertos. Un contenedor de una sola ejecución, conectado a la red privada de Consul, usa los helpers existentes y policies para bootstrap/ACL, guarda tokens localmente y escribe solo los tokens runtime de MS2/Traefik en `.env`; el token admin queda en `.secrets/`. La clave servidor tiene permisos `0640` y el GID del usuario WSL se agrega solo a Consul; la CA privada queda `0600`. No use el setup sobre un Consul con ACL bootstrap previo o sobre volúmenes existentes: requiere un proyecto nuevo con volúmenes vacíos. Nunca use el token admin en runtime.

## Despliegue y operación

Para un arranque nuevo, siga la secuencia de provisioning de la sección anterior. Para operar una instancia ya provisionada, desde `pdfinfraestructure/`:

```sh
docker compose --env-file .env -f docker-compose.integration.yml config --quiet
docker compose --env-file .env -f docker-compose.integration.yml build
docker compose --env-file .env -f docker-compose.integration.yml up -d
docker compose --env-file .env -f docker-compose.integration.yml ps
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

### Alternativa si Docker agotó sus pools de subredes

Si `compose up` falla con `all predefined address pools have been fully subnetted`, no borre redes ni volúmenes para liberar espacio. Desde WSL, inspeccione `docker network ls` y las subredes existentes (`docker network inspect <red>`), y `ip route`; elija una subred privada por cada red Compose que no se solape con rutas del host ni con redes Docker existentes. Como ejemplo **solo si están libres**, cree el siguiente override local dentro de `.secrets/`:

```sh
cat > .secrets/docker-compose.subnets.yml <<'YAML'
networks:
  docker_api:
    ipam:
      config: [{subnet: 10.253.0.0/24}]
  proxy_public:
    ipam:
      config: [{subnet: 10.253.1.0/24}]
  app_net:
    ipam:
      config: [{subnet: 10.253.2.0/24}]
  proxy_internal:
    ipam:
      config: [{subnet: 10.253.3.0/24}]
  integration_ms2:
    ipam:
      config: [{subnet: 10.253.4.0/24}]
  db_net:
    ipam:
      config: [{subnet: 10.253.5.0/24}]
  mongo_control:
    ipam:
      config: [{subnet: 10.253.6.0/24}]
  mongo_offline:
    ipam:
      config: [{subnet: 10.253.7.0/24}]
  mongo_external:
    ipam:
      config: [{subnet: 10.253.8.0/24}]
YAML
```

Añada `-f .secrets/docker-compose.subnets.yml` a **cada** comando Compose del procedimiento (también `config`, `up`, `run` y `ps`). Ejemplo:

```sh
docker compose --env-file .env -f docker-compose.integration.yml -f .secrets/docker-compose.subnets.yml config --quiet
docker compose --env-file .env -f docker-compose.integration.yml -f .secrets/docker-compose.subnets.yml up -d --wait db consul
```

El archivo de override es local y no se versiona. Cambie los CIDR de ejemplo si cualquiera ya está en uso; nunca suprima o modifique redes pertenecientes a otros proyectos.

## Endpoints reproducibles

Smoke mínimo en PowerShell sobre la instancia desechable (health/readiness, POST de PDF sintético, estado terminal, lectura del resultado e idempotencia):

```powershell
$base = 'http://127.0.0.1:18081'
Invoke-RestMethod "$base/health" | Out-Null
$pdf = [System.IO.Path]::GetTempFileName() + '.pdf'
$content = 'BT /F1 12 Tf 72 720 Td (stage7 smoke) Tj ET'
$objects = @(
  '1 0 obj' + "`n" + '<< /Type /Catalog /Pages 2 0 R >>' + "`n" + 'endobj' + "`n",
  '2 0 obj' + "`n" + '<< /Type /Pages /Kids [3 0 R] /Count 1 >>' + "`n" + 'endobj' + "`n",
  '3 0 obj' + "`n" + '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>' + "`n" + 'endobj' + "`n",
  "4 0 obj`n<< /Length $([Text.Encoding]::ASCII.GetByteCount($content)) >>`nstream`n$content`nendstream`nendobj`n",
  '5 0 obj' + "`n" + '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>' + "`n" + 'endobj' + "`n"
)
$pdfText = "%PDF-1.4`n"
$offsets = @()
foreach ($object in $objects) {
  $offsets += [Text.Encoding]::ASCII.GetByteCount($pdfText)
  $pdfText += $object
}
$xrefOffset = [Text.Encoding]::ASCII.GetByteCount($pdfText)
$pdfText += "xref`n0 6`n0000000000 65535 f `n"
foreach ($offset in $offsets) { $pdfText += "$($offset.ToString('D10')) 00000 n `n" }
$pdfText += "trailer`n<< /Root 1 0 R /Size 6 >>`nstartxref`n$xrefOffset`n%%EOF`n"
[System.IO.File]::WriteAllBytes($pdf, [Text.Encoding]::ASCII.GetBytes($pdfText))
$first = (& curl.exe --silent --show-error --form "file=@$pdf" "$base/documents/") | ConvertFrom-Json
$id = $first.document_id
$status = $null
do {
  Start-Sleep -Seconds 1
  $status = Invoke-RestMethod "$base$($first.status_url)"
} until ($status.status -in @('completed', 'failed'))
if ($status.status -ne 'completed') { throw "Processing did not complete" }
$result = Invoke-RestMethod "$base/documents/$id"
$again = (& curl.exe --silent --show-error --form "file=@$pdf" "$base/documents/") | ConvertFrom-Json
if ($again.document_id -ne $id) { throw "Idempotency check failed" }
Remove-Item $pdf
```

Compruebe readiness de MS3 desde WSL (la ruta `/ready` no se publica en el gateway):

```sh
docker compose --env-file .env -f docker-compose.integration.yml exec -T crud-service \
  python -c 'import urllib.request; urllib.request.urlopen("http://localhost:8000/ready")'
docker compose --env-file .env -f docker-compose.integration.yml ps
```

POST nuevo devuelve `202`, `Location` y `status_url`; mismo checksum devuelve `200` y reutiliza identidad. GET permite consultar `uploading`, `pending`, `processing`, `completed` y `failed`. `PATCH`/`DELETE` se rechazan. No hay ruta pública a `/extract`: solo está disponible en la red interna. Ejecute las demostraciones en un entorno desechable para no dejar fixtures.

## Pruebas y rendimiento

En cada repo, de forma independiente:

```sh
uv sync --locked
uv run --locked pytest -q
```

Infra: los mismos comandos desde esta carpeta. Pruebas runtime destructivas requieren el proyecto/base aislados y opt-in documentado; no usar el entorno habitual.

**k6** contiene escenarios HTTP de carga/lectura y CRUD en [`performance/k6/`](performance/k6/README.md); el informe k6 vigente documenta scripts y evidencia disponible. **Vegeta** se usó por separado para A27, un ensayo E2E asíncrono de aceptación (POST, drenado del worker, estado terminal, lecturas e idempotencia), no como sustituto de escenarios k6. El harness y resultados están en [`performance/async-e2e/`](performance/async-e2e/README.md) y [`A27_RESULTS.md`](performance/async-e2e/A27_RESULTS.md): V0–V5 completaron 396/396 documentos válidos. No se repiten aquí ni la carga completa, ni Vegeta, ni las auditorías. El máximo observado de V3 fue 5 solicitudes/s; no representa capacidad máxima ni SLO.

## Limitaciones, seguridad y entrega

- Matrix, evidencia y límites criterio por criterio: [`docs/STAGE7_ACCEPTANCE_MATRIX.md`](docs/STAGE7_ACCEPTANCE_MATRIX.md).
- Informes y evidencias sanitizadas de ejecución: [`docs/evidence/stage7/`](docs/evidence/stage7/).
- Doce factores: [`docs/TWELVE_FACTOR_STATUS.md`](docs/TWELVE_FACTOR_STATUS.md).
- Etapas 6–7: [`docs/DELIVERY_EVIDENCE_INDEX.md`](docs/DELIVERY_EVIDENCE_INDEX.md).
- A26 y revisión técnica: [`docs/evidence/stage7-block2.4-security-review.md`](docs/evidence/stage7-block2.4-security-review.md).
- Credenciales históricas expuestas: estado de rotación no acreditado; véase [`docs/SECURITY_CREDENTIAL_ROTATION.md`](docs/SECURITY_CREDENTIAL_ROTATION.md). Deben ser rotadas/verificadas por sus responsables antes de aprobar el merge.
- MongoDB y Consul son nodos únicos en la topología académica. El Circuit Breaker es local; no se certificaron SLOs ni capacidad máxima.

README específicos de servicio: `pdfapigateway/README.md`, `pdfextractext/README.md`, `pdfcrudservice/README.md`. No fusionar PRs a `main` hasta resolver gates de seguridad y revisión.
