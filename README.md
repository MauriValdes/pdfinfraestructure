# pdfinfraestructure

Repositorio de infraestructura y despliegue integrado de la plataforma
MS1 + MS2 + MS3 + MongoDB (gestion y extraccion de documentos PDF).

## Propósito

Orquestacion conjunta de:
- **MS1** (`pdfapigateway`): API Gateway, punto de entrada único.
- **MS3** (`pdfcrudservice`): CRUD de documentos y persistencia en MongoDB.
- **MS2** (`pdfextractext`): extraccion de texto de PDF.
- **MongoDB**: persistencia de documentos.

Flujo síncrono: usuario → Traefik público → MS1 → MS3 → Traefik interno → MS2.
MS3 conserva la comunicación con MongoDB; MS2 no utiliza persistencia.

## Arquitectura y redes integradas

```text
Usuario/k6 -- localhost:8080 --> traefik-public -- proxy_public --> MS1:8000
                                                               |
                                                             app_net
                                                               |
                                                              MS3:8000 -- db_net --> MongoDB:27017
                                                               |
                                                        proxy_internal
                                                               |
                                         traefik-internal:8080 --+--> MS2:8000 × N
```

- `traefik-public` publica únicamente `127.0.0.1:8080` y enruta a MS1.
- `traefik-internal` no publica puertos y solo comparte `proxy_internal` con MS3/MS2.
- `proxy_public`: Traefik público y MS1.
- `app_net`: MS1 y MS3.
- `proxy_internal`: Traefik interno, MS3 y réplicas MS2; es una red interna de Docker.
- `db_net`: MS3 y MongoDB; continúa marcada `internal: true`.
- MongoDB conserva el volumen `pdfinfraestructure_mongo_data`; no publica `27017`.
- Los servicios de aplicación escuchan internamente en `8000`; MongoDB en `27017`.

Ambas instancias fijan Traefik en `v3.7.13`, tienen Docker provider habilitado,
`exposedByDefault=false`, restricciones de descubrimiento separadas, dashboard/API
deshabilitados y socket Docker montado de solo lectura. `:ro` no es una garantía
de aislamiento de la API Docker; el acceso al daemon sigue siendo un riesgo.

Cada microservicio es un repositorio Git independiente con su propio ciclo de
vida. Este repositorio contiene únicamente la configuración de despliegue
conjunto y los recursos de infraestructura compartidos (pruebas de
rendimiento, PDFs de prueba, resultados y herramientas).

## Relación entre los cuatro repositorios

Las cuatro carpetas son hermanas bajo el mismo directorio padre
(`Integracion/`):

```text
Integracion/
├── pdfinfraestructure/    # este repositorio: infraestructura compartida
├── pdfapigateway/         # MS1
├── pdfextractext/         # MS2
└── pdfcrudservice/        # MS3
```

## Estructura de carpetas

```text
pdfinfraestructure/
├── docker-compose.integration.yml   # Orquestacion integrada (MS1 + MS3 + worker + MS2 + MongoDB)
├── .env.example                     # Variables de ejemplo (sin credenciales reales)
├── .gitignore
├── README.md
├── performance/
│   ├── k6/
│   │   ├── ms2/                     # Scripts k6 de escenario MS2 directo
│   │   └── integration/             # Scripts k6 de escenario integrado (via MS1)
│   ├── vegeta/
│   │   ├── ms2/                     # Tooling Vegeta de benchmarks MS2
│   │   └── integration/             # Pendiente: implementacion de Vegeta para integracion
│   ├── shared/
│   │   └── pdfs/
│   │       ├── valid/               # PDFs validos (<= 5 MB) para pruebas positivas
│   │       └── invalid/             # PDF de prueba negativa (HTTP 413)
│   └── results/
│       ├── ms2/                     # Resultados de benchmarks de MS2
│       └── integration/             # Resultados de pruebas integradas
├── informes_rendimiento/            # Informes de rendimiento del proyecto
└── tools/                           # Herramientas de infraestructura
```

## Variables de entorno

Copiar `.env.example` a `.env` y ajustar los valores antes de ejecutar el
despliegue. Ese archivo solo lo lee Docker Compose para interpolar e inyectar
variables; no se monta ni se copia dentro de los contenedores. Las aplicaciones
leen exclusivamente variables del entorno. Para ejecutar un servicio localmente
fuera de Docker, desde la carpeta de ese microservicio usar
`uv run --env-file ../pdfinfraestructure/.env ...`.
El archivo `.env` con credenciales reales no se versiona (ver `.gitignore`).

La plantilla central documenta las variables y ejemplos. La selección depende
del modo de ejecución:

| Variable(s) | Uso |
|---|---|
| `MONGO_INITDB_ROOT_USERNAME`, `MONGO_INITDB_ROOT_PASSWORD`, `MONGO_DB_DEV`, `MONGO_COLLECTION` | Compose configura MongoDB y los parámetros de MS3. `MONGO_URL` se usa al ejecutar MS3 localmente; Docker recibe una URI interna autenticada hacia `db`. |
| `MS3_URL`, `EXTRACT_SERVICE_URL` | Direcciones locales usadas al ejecutar MS1/MS3 fuera de Docker. |
| `MS3_URL_DOCKER`, `EXTRACT_SERVICE_URL_DOCKER` | Direcciones internas inyectadas por el Compose integrado. |
| `EXTRACT_SERVICE_URL_SINGLE_DOCKER`, `MONGO_URL_DOCKER` | Overrides opcionales para el Compose individual de MS3 y la URI interna de MongoDB, respectivamente. |
| `MAX_FILE_SIZE_MB`, `EXTRACT_SERVICE_TIMEOUT`, `MS3_TIMEOUT`, `LOG_LEVEL` | Ajustes de aplicación inyectados en los servicios correspondientes. |
| `UPLOAD_LEASE_SECONDS`, `UPLOAD_LEASE_RENEW_INTERVAL_SECONDS` | Lease de propiedad de carga de MS3 y su intervalo de renovación; opcionales en el Compose integrado. |
| `TRAEFIK_PUBLIC_HOST_PORT` | Puerto host de Traefik público en el Compose integrado; default `8080`. |
| `APP_PORT`, `MS2_HOST_PORT` | Solo publican MS3/MS2, respectivamente, al combinar el Compose individual con su override `docker-compose.single.yml`; no cambian el puerto interno `8000`. |

El lease de carga de MS3 usa `UPLOAD_LEASE_SECONDS` (duración, default
`120`) y `UPLOAD_LEASE_RENEW_INTERVAL_SECONDS` (intervalo de renovación,
default `30`). Ambos valores se expresan en segundos, deben ser enteros
positivos y el intervalo debe ser estrictamente menor que la duración. Son
opcionales: si no se definen, MS3 utiliza los defaults de Settings. El Compose
integrado transmite los valores definidos en el `.env` central; no establece
defaults propios. Estas variables configuran exclusivamente la propiedad de
carga de MS3 y son independientes del lease de procesamiento y heartbeat del
worker.

Para Compose individual, indicar explícitamente el archivo central con
`--env-file ../pdfinfraestructure/.env` al ejecutar desde el repositorio del
servicio. El Compose integrado debe ejecutarse desde `pdfinfraestructure/`.

## Validación runtime HTTP TEST

La validación de identidad de `docker-compose.http-test.yml` es de solo lectura.
Por defecto ejecuta Docker como el usuario actual. En WSL, si el operador ya
autorizó el uso de `sudo`, la modalidad se selecciona explícitamente con
`HTTP_TEST_DOCKER_MODE=sudo`; el runner invoca `sudo -n docker` y nunca solicita
una contraseña ni cambia automáticamente de modalidad. Antes de la ejecución,
el operador puede autorizar/cachear sudo desde su terminal con `sudo -v`.
No ejecute pytest como root.

## Ejecutar el despliegue integrado

Desde la carpeta `pdfinfraestructure/`:

```powershell
docker compose -f docker-compose.integration.yml config --quiet   # validar sintaxis
docker compose -f docker-compose.integration.yml build            # construir imagenes
docker compose -f docker-compose.integration.yml up -d            # levantar servicios
```

Puerto publicado: Traefik público en `127.0.0.1:8080` (`TRAEFIK_PUBLIC_HOST_PORT`). El proveedor Docker de Traefik usa `DOCKER_SOCKET_HOST` (por defecto `/var/run/docker.sock`); en un daemon aislado, definirlo al socket de ese daemon para evitar descubrir otros proyectos.
MS1, MS2, MS3, worker y MongoDB no publican puertos al host. La composición
integra el worker de forma explícita (`PDF_WORKER_ENABLED=true`) en el mismo
artefacto de imagen y namespace Mongo de MS3. Usa la identidad de aplicación
acotada por `pdfinfra_application_v1`; `MONGO_WORKER_URL_DOCKER` usa el mismo
principal/base con `appName=pdf-worker`, para distinguir la conexión en el censo
sin ampliar privilegios. El probe Mongo supervisado conserva el
control de conectividad/censo, pero `MONGO_INSPECTOR_URL_DOCKER` no se hereda
por el proceso worker. El probe y el worker comparten `db_net` y `proxy_internal`;
el worker no se conecta directamente a MS2.

En una base desechable nueva, el servicio Mongo inicializa los roles de mínimo
privilegio con el provisionador versionado. El archivo privado de entorno debe
definir las tres variables `PROVISION_MONGO_*` requeridas, además de credenciales
root, aplicación e inspector coherentes. Los scripts de inicialización solo se
ejecutan al inicializar un volumen vacío; no reconcilian un volumen existente.

Para escalar MS2 manualmente, ejecutar desde `pdfinfraestructure/`:

```bash
docker compose -f docker-compose.integration.yml up -d --scale extract-service=1
docker compose -f docker-compose.integration.yml up -d --scale extract-service=2
docker compose -f docker-compose.integration.yml up -d --scale extract-service=3
docker compose -f docker-compose.integration.yml up -d --scale extract-service=5
```

Traefik interno descubre MS2 mediante Consul Catalog, exige checks passing y
balancea entre réplicas registradas y saludables. El worker usa únicamente el
endpoint estable `http://traefik-internal:8080`; no se registra como backend
HTTP ni se conecta directamente al catálogo. No se configura autoscaling ni
Swarm.

## Entorno HTTP aislado (MS1 + MS3 + MongoDB)

`docker-compose.http-test.yml` crea el proyecto Compose `pdf-http-test`,
independiente del entorno integrado. Solo publica MS1 en
`127.0.0.1:${HTTP_TEST_HOST_PORT:-18080}`; MongoDB y MS3 no publican puertos.
Usa una red de aplicación compartida por Gateway/MS3 y una red interna
compartida por MS3/MongoDB. El volumen MongoDB es propio del proyecto. No
incluye MS2, worker, Traefik, Redis ni Consul.

El Gateway apunta de forma fija a `http://crud-service:8000` en este proyecto.
MS3 usa `MONGO_TEST_URL_DOCKER` como `MONGO_URL`, fija `MONGO_DB_DEV` a
`pdf_database_test` y no recibe `MONGO_TEST_URL`. Las referencias de imagen
esperadas son `pdfinfraestructure-gateway-service:latest` y
`pdfinfraestructure-crud-service:latest`, que son los nombres locales
generados por el Compose integrado con el nombre de proyecto predeterminado.
Este entorno no construye ni publica imágenes; compruebe que esas etiquetas
existan localmente antes del arranque.

### Runner de pruebas HTTP TEST

El runner de `tests/` automatiza el contrato HTTP de recepción y consulta de
PDFs en un entorno aislado MS1 + MS3 + MongoDB. No incluye MS2 ni activa el
worker. El proyecto Compose, sus redes y su volumen son independientes del
entorno integrado; el único puerto publicado es
`127.0.0.1:18080` (o el valor explícito de `HTTP_TEST_HOST_PORT`). MongoDB y
MS3 no publican puertos. MS3 usa únicamente `pdf_database_test` y el usuario
de prueba `pdf_ms3_test`; no se debe usar DEV.

El runner espera que el operador haya preparado y arrancado previamente el
proyecto `pdf-http-test` siguiendo los pasos anteriores, que las imágenes
locales estén disponibles y que MS3 y Gateway estén listos. No inicia,
reinicia, recrea ni detiene contenedores. La validación runtime comprueba de
forma fail-closed la identidad observada antes de abrir el cliente HTTP real.
Este cliente solo usa `http://127.0.0.1:18080`, no hereda proxies del entorno,
no sigue redirecciones y no reintenta solicitudes.

#### Entorno y pruebas locales

Se requiere Python 3.12 o posterior y `uv`. Desde `pdfinfraestructure/`,
preparar el entorno bloqueado:

```powershell
uv sync --locked
uv run --locked pytest -q
```

En WSL, se puede mantener el entorno fuera del repositorio:

```bash
export UV_PROJECT_ENVIRONMENT="$HOME/.venvs/pdfinfraestructure"
uv sync --locked
uv run --locked pytest -q
```

La ejecución predeterminada excluye `integration_http` y `resilience`; las
pruebas locales no requieren Docker, MongoDB ni servicios HTTP.

#### Pruebas HTTP reales autorizadas

El marcador por sí solo no autoriza operaciones reales. La suite requiere
`PDF_HTTP_TESTS=1`, valida el runtime y espera readiness efectiva de MS3 y
Gateway antes de ejecutar escenarios. Use solamente la modalidad Docker
correspondiente al operador:

Windows/PowerShell, Docker accesible directamente:

```powershell
$env:PDF_HTTP_TESTS = "1"
Remove-Item Env:HTTP_TEST_DOCKER_MODE -ErrorAction SilentlyContinue
uv run --locked pytest -m integration_http -q
Remove-Item Env:PDF_HTTP_TESTS
```

WSL, Docker accesible directamente:

```bash
PDF_HTTP_TESTS=1 \
UV_PROJECT_ENVIRONMENT="$HOME/.venvs/pdfinfraestructure" \
uv run --locked pytest -m integration_http -q
```

WSL, modalidad `sudo` autorizada por el operador (no ejecutar pytest como
root):

```bash
sudo -v
PDF_HTTP_TESTS=1 \
HTTP_TEST_DOCKER_MODE=sudo \
UV_PROJECT_ENVIRONMENT="$HOME/.venvs/pdfinfraestructure" \
uv run --locked pytest -m integration_http -q
```

Los cinco casos cubren recepción/ticket y Location, lectura `pending`,
idempotencia, persistencia y recuperación GridFS, entradas inválidas,
listado, IDs y métodos públicos restringidos. Cada escenario genera un PDF e
ID propios, registra su checksum antes del POST y comprueba que no existan
datos previos con ese checksum. La limpieza se limita a IDs aceptados con
`202` y documentos/archivos cuyo checksum, nombre, estado y metadatos
confirman propiedad. No realiza borrados globales. Si la carga o la propiedad
son inciertas, conserva el recurso y advierte para revisión; la eliminación de
fixtures no es atómica entre MongoDB y GridFS.

La modalidad de resiliencia tiene opt-in separado (`PDF_HTTP_RESILIENCE=1`)
y no forma parte del comando de la suite funcional. Las nueve comprobaciones
de resiliencia ya aprobadas se mantienen como validación manual; no se amplían
en este cierre.

#### Resultado y limitaciones conocidas

Resultados confirmados por el operador para el cierre de Etapa 2: 114 pruebas
locales de infraestructura aprobadas; 5/5 pruebas HTTP reales aprobadas en
37.85 s; validación runtime correcta y limpieza sin advertencias. Se
preservaron los dos documentos manuales existentes y sus archivos GridFS.

Pendiente como backlog no bloqueante (sin implementar en esta etapa):

- Automatizar resiliencia avanzada, conservando las nueve comprobaciones
  manuales aprobadas.
- Simplificar y mantener posteriormente el validador runtime.
- Evaluar timeouts de MongoDB.
- Revisar las cabeceras `Date` y `Server` duplicadas observadas manualmente.
- Corregir en el futuro el mensaje de PDF corrupto que menciona extracción
  durante la validación.
- Hacer atómica o reconciliable la limpieza de fixtures entre MongoDB y
  GridFS.
- Implementar la reconciliación y limpieza automática de la aplicación en la
  Etapa 6.

### Inicialización y arranque manual

No use `docker-compose.integration.yml` para este procedimiento. Desde
`pdfinfraestructure/`, valide el Compose sin mostrar la configuración
interpolada:

```powershell
docker compose --env-file .env -p pdf-http-test -f docker-compose.http-test.yml config --quiet
```

Inicie únicamente la instancia nueva de MongoDB y espere a que su healthcheck
indique `healthy`:

```powershell
docker compose --env-file .env -p pdf-http-test -f docker-compose.http-test.yml up -d db
docker compose --env-file .env -p pdf-http-test -f docker-compose.http-test.yml ps db
```

El script existente `scripts/provision_mongo_users.js` se monta solo como
archivo de lectura en el contenedor `db`; no se monta el directorio de datos ni
ningún recurso del MongoDB integrado. Ejecútelo dentro de este contenedor,
autenticándose como root en `admin`. Sustituya el marcador de usuario por el
valor local de `MONGO_INITDB_ROOT_USERNAME`; `mongosh` solicita la contraseña
sin incluirla en el comando. El propio script solicita de forma oculta las
contraseñas de las cuentas nuevas:

```powershell
docker compose --env-file .env -p pdf-http-test -f docker-compose.http-test.yml exec db mongosh --host 127.0.0.1 --username "<MONGO_INITDB_ROOT_USERNAME>" --password --authenticationDatabase admin /opt/provision_mongo_users.js
```

El script es idempotente y administra identidades separadas para aplicación,
testing, backup, restore, validación read-only, inspección operativa y
procesamiento asíncrono. Configure `PROVISION_MONGO_CONFIG_JSON.databases`
con `application`, `testing`, `restore` y `async_processing`; `restore` y
`restore_validation` apuntan al mismo namespace aislado, pero tienen usuarios
y roles distintos. El usuario `inspector` se crea en `admin` con únicamente
`inprog` sobre `{cluster: true}`. Las contraseñas nuevas se solicitan de forma
oculta; no se colocan en la matriz versionada. Root se utiliza solo en esta
sesión administrativa de provisioning y en el healthcheck local de Mongo, no
como credencial de los servicios runtime.

El script valida que `pdf_ms3_test` tenga exclusivamente el rol de testing
sobre `pdf_database_test` y que `pdf_ms3_app` siga limitado a
`pdf_database_dev`. **MS3 en el entorno HTTP usa exclusivamente
`pdf_ms3_test`** mediante `MONGO_TEST_URL_DOCKER`; no se inyectan la URI ni las
credenciales de `pdf_ms3_app`.

Verifique el rol autenticándose como `pdf_ms3_test`. El comando solicita la
contraseña interactivamente y muestra únicamente los roles. Compruebe además
el acceso positivo a la base de testing:

```powershell
docker compose --env-file .env -p pdf-http-test -f docker-compose.http-test.yml exec db mongosh --host 127.0.0.1 --username pdf_ms3_test --password --authenticationDatabase pdf_database_test --eval "db.runCommand({connectionStatus: 1, showPrivileges: true}).authInfo.authenticatedUserRoles"
docker compose --env-file .env -p pdf-http-test -f docker-compose.http-test.yml exec db mongosh --host 127.0.0.1 --username pdf_ms3_test --password --authenticationDatabase pdf_database_test --eval "const r = db.getSiblingDB('pdf_database_test').runCommand({listCollections: 1, nameOnly: true}); if (r.ok !== 1) quit(2); print('Acceso a pdf_database_test confirmado')"
```

### Stage 6 — configuración externa B2.3/B4.2

`.env.example` enumera las entradas de `OfflineRuntimeConfig` y `OfflineSettings`
de A2, límites de inventario/lease, los paths privados/persistentes/compartidos,
y el target `IsolationTarget` de la composición externa. También enumera las
entradas reales de `BackupRuntimeConfig`, `DumpRequest`, `RestoreTarget` y
`RestoredMongoValidator` consultadas en MS3 `feature/stage6-integration`
(`eec52d8`). Es una plantilla:
los paths deben existir con permisos restrictivos, las identidades deben
aprovisionarse por separado y los identificadores de instancia de restore deben
validarse contra el destino aislado. Maintenance, backup y restore permanecen
deshabilitados por defecto. El scheduler retiene siete backups válidos; esa
política no es un parámetro de `BackupRuntimeConfig`.

Para importar la implementación A2 en un proceso administrativo Linux/WSL sin
duplicar dependencias ni cambiar `pdfcrudservice`, desde el directorio de
infraestructura sincronice el entorno bloqueado de MS3 y añada ambos repos a
`PYTHONPATH`:

```bash
cd ../pdfcrudservice
uv sync --locked
export PDFINFRA_ROOT="$(realpath ../pdfinfraestructure)"
export PYTHONPATH="$PWD:$PDFINFRA_ROOT"
uv run --locked python -c \
  "from src.maintenance.offline_runtime import OfflineRuntimeConfig, build_offline_reconciliation_runtime; from src.maintenance.offline_maintenance import OfflineSettings; print('A2 runtime importable')"
```

La configuración se construye en ese mismo proceso con los valores explícitos
de `.env`; `MONGO_INSPECTOR_URL_DOCKER` se limita al probe. El supervisor elimina
esa variable del entorno del proceso writer. Ninguno de estos pasos activa
operaciones ni valida conectividad efectiva: la integración conjunta B5 sigue
siendo obligatoria.

La composición externa B4.2 está en `scripts/stage6_operations.py`:
`run_offline_backup_once(...)` y `run_offline_backup_scheduler(...)` delegan en
A3 y comparten los paths de lock/journal de A2; el scheduler sigue sujeto a
`STAGE6_BACKUP_ENABLED=false`. Para A4, construya
`EffectiveRestorePreflightProvider(observer=..., allowlist=...)`,
`EffectiveRestoreValidationPreflight(observer=...)` y
`build_backup_restore_workflow(...)`; el validador se crea con
`build_restored_mongo_validator_factory(...)` y una URI/identidad read-only
distinta de la identidad de restore.

B4.2 no incluye un observador live para asociar el UUID de restore a sus
contenedores/redes reales ni para observar escritores, estado vacío y bloqueo
del origen desde el contexto restore. Por ello no hay observer por defecto:
si B5 no inyecta un collector que produzca `RestorePreflightObservation` y
lecturas de validación completas, restore y validación fallan cerrados. No
construya esa evidencia desde `.env`. Los UUID allowlisted, URI read-only,
permisos mínimos, datos de red/Compose y paths compartidos se deben confirmar
en B5 antes de cualquier operación real; los dos puntos de entrada de backup
y las factories A4 no se ejecutan durante la preparación B4.2.

Compruebe también que la misma cuenta no puede listar colecciones de
`pdf_database_dev`. Se acepta únicamente el código MongoDB 13 (`Unauthorized`),
tanto si el comando devuelve ese resultado como si `mongosh` lanza una
excepción. El acceso permitido y cualquier otro error terminan con código
distinto de cero:

```powershell
docker compose --env-file .env -p pdf-http-test -f docker-compose.http-test.yml exec db mongosh --host 127.0.0.1 --username pdf_ms3_test --password --authenticationDatabase pdf_database_test --eval "let denied = false; try { const r = db.getSiblingDB('pdf_database_dev').runCommand({listCollections: 1, nameOnly: true}); denied = r.ok === 0 && r.code === 13; } catch (e) { denied = e.code === 13; } if (!denied) { print('ERROR: acceso permitido o error distinto de Unauthorized'); quit(2); } print('Acceso a pdf_database_dev denegado como se esperaba')"
```

Después del aprovisionamiento, arranque MS3 y Gateway:

```powershell
docker compose --env-file .env -p pdf-http-test -f docker-compose.http-test.yml up -d crud-service gateway-service
docker compose --env-file .env -p pdf-http-test -f docker-compose.http-test.yml ps
```

Verifique que la sesión de la cuenta de pruebas muestra únicamente el rol
`pdfinfra_testing_v1` en la base de pruebas y que una operación sobre
`pdf_database_dev` es denegada. La disponibilidad pública local queda en
`http://127.0.0.1:18080` por defecto; `HTTP_TEST_HOST_PORT` permite cambiar el
puerto. El worker continúa deshabilitado, por lo que este entorno verifica la
recepción y las consultas HTTP, no la extracción asíncrona.

### Detener o eliminar el entorno HTTP aislado

Para detener únicamente los servicios del proyecto HTTP y conservar los datos
de MongoDB:

```powershell
docker compose --env-file .env -p pdf-http-test -f docker-compose.http-test.yml stop
```

Para eliminar únicamente los contenedores, las redes del proyecto y su volumen
MongoDB:

```powershell
docker compose --env-file .env -p pdf-http-test -f docker-compose.http-test.yml down --volumes
```

**`down --volumes` elimina permanentemente el volumen de testing y todos sus
datos.** No afecta el volumen ni los contenedores del entorno integrado, cuyo
proyecto y archivo Compose son distintos.

## Compose individuales

Los Compose individuales de MS2 y MS3 son para desarrollo independiente y no
forman parte de este despliegue integrado. El Compose individual de MS3 conserva
su propia configuración de Traefik; no combinarlo con este stack centralizado.
El Compose individual de MS2 permanece sin proxy y no se modifica en esta etapa.
Para integración, usar únicamente `docker-compose.integration.yml`.

## Correcciones aplicadas (ETAPA 16.3)

1. **Docker Compose integrado:** los contextos de compilacion se corrigieron
   para apuntar a los repositorios hermanos desde `pdfinfraestructure/`:
   `../pdfextractext`, `../pdfcrudservice`, `../pdfapigateway`. El archivo se
   ejecuta desde `pdfinfraestructure/` (no desde la raiz de `Integracion/`).

2. **Script k6 de MS2 (`performance/k6/ms2/ms2_official_spike.js`):**
   las rutas de `open()` se corrigieron para leer los PDFs oficiales desde
   `../../shared/pdfs/valid/` (copia centralizada) en lugar de la ruta previa
   al arbol `pdfextractext/tests/stress/pdfs/`.

3. **Tooling Vegeta (`performance/vegeta/ms2/run_report.bat`):**
   las rutas absolutas al workspace anterior se remplazaron por rutas relativas
   (`%~dp0`) que funcionan desde la nueva ubicacion.

## PDFs oficiales y independencia de MS2

Los cuatro PDFs oficiales (3 validos en `valid/` y 1 de prueba negativa en
`invalid/`) estan centralizados en `performance/shared/pdfs/`. Adicionalmente,
**MS2 conserva copias locales de los 4 PDFs en `tests/stress/pdfs/`** para que
sus pruebas independientes (`spike_tests.js`, `targets.txt` de Vegeta) puedan
ejecutarse sin depender de otros repositorios, cumpliendo el requisito de que
cada repositorio sea usable de forma autonoma.

## Notas de migracion pendientes

- `docker-compose.ms2.yml` no existe en el sistema de archivos; su creacion
  queda pendiente de una etapa posterior.
- `performance/vegeta/integration/` esta vacia: no se inventan scripts de
  Vegeta para integracion; esa implementacion continua pendiente.
- No se configuraron remotos, no se hicieron commits ni se inicializo Git en
  este repositorio en esta etapa.
