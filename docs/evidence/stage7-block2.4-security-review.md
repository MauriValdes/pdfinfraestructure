# Etapa 7 · Bloque 2.4 — revisión de seguridad y evidencia A26

Fecha de ejecución: 2026-12-04. Alcance: ramas locales `integration/stage6-final`
de MS1, MS2, MS3 e Infra. No se hizo push, merge, cambio a `main` ni prueba
Vegeta. Los reportes detallados de escáneres están en el directorio temporal
local de la ejecución; no se versionan bases de datos de vulnerabilidades ni
hallazgos que puedan contener material sensible.

## A26 y runtime

- El criterio `A26` del catálogo de arquitectura (`docs/ARQUITECTURA_TECNICA.md`,
  fila 1618) queda verificado con eventos JSON, correlación hash-only y ausencia
  de datos sensibles. Las pruebas/runtime se limitan a contratos afectados por
  logging, dependencias, imágenes y permisos; no se repiten los criterios
  B5.1–B5.3 ni las pruebas de rendimiento.
- MS2 registra `extraction.completed` y `extraction.failed`; llamadas reales
  devolvieron 200 y 422. Ambos eventos contenían el mismo hash SHA-256 de
  correlación y un código de error estable. No emitieron filename, contenido
  subido, detalle del parser ni correlación en claro.
- MS3 emite eventos JSON para lease y cambios/rechazos del circuit breaker.
  `worker.lease.renewed` se observó en ejecución con `correlation_id_hash`.
  Se añadieron aserciones de evento `worker.circuit_breaker.rejected`, razón
  acotada y correlación hash-only; prueba focalizada: 4 casos aprobados.
- La allowlist del socket proxy se comprobó contra el daemon: `GET
  /containers/json` → 200; `GET /images/json` y `POST /containers/create` →
  403. Traefik no monta el socket.
- `docker top`: Gateway, CRUD, worker y extracción UID/GID 10001; Traefik
  65532; socket proxy 99; Mongo 999. Consul `2.1.1-ubi` saludable; agente UID
  100 luego de la inicialización normal de su entrypoint.
- El runtime de extracción y lease se verificó; el evento de rechazo del
  breaker se verifica mediante test, no mediante una llamada runtime dedicada.

## Dependencias Python

`pip-audit` sobre los lockfiles/exportaciones de runtime:

| Servicio | Hallazgo | Disposición |
|---|---|---|
| MS1 | Ninguno | Sin advisories reportados. |
| MS2 | `CVE-2026-58203`, pydantic-settings 2.14.0 (fix 2.14.2) | No aplicable a la configuración presente. El advisory requiere `NestedSecretsSettingsSource` y `secrets_nested_subdir=True`; MS2 no configura `secrets_dir` ni lee secretos con esa fuente. Los secretos del runtime llegan por el mecanismo de entorno. No se actualizó. |
| MS3 | PyMongo 4.17.0: `PYSEC-2026-4294`, `-4295`, `-4296`, `-4297`, `CVE-2026-106435`; pydantic-settings `CVE-2026-58203` | Sin ruta bloqueante confirmada: IDs GridFS son `ObjectId` exactos; no hay CSFLE/Queryable Encryption; la URI Mongo es configuración del operador y no incorpora datos de requests; `bson.decode`/`decode_all` sobre `mmap`/buffers no se usan. `4296` requiere un documento individual superior a 2 GiB; entradas PDF están limitadas a 5 MiB y los contenedores API/worker tienen límite de memoria inferior a ese umbral, por lo que el overflow no es alcanzable antes del límite de recursos. La variante pydantic-settings tampoco usa la fuente de secretos afectada. No se cambió el driver ni el código. |
| MS3 antes de actualización | dnspython `CVE-2026-114605`, `CVE-2026-128089`; AnyIO `CVE-2026-63374`; IDNA | Corregidos con dnspython 2.9.2, AnyIO 4.16.0 e IDNA 3.21. |

PyMuPDF se restringió a `<2` para evitar el salto incompatible al resolver
PyMuPDF 2.0. Los cuatro lockfiles se verificaron con `uv lock --check`.

Se contrastaron además los hallazgos Trivy de PyMongo: `CVE-2026-88029` comparte
el patrón de identificador GridFS no literal de `PYSEC-2026-4294`;
`CVE-2026-96747` corresponde a endpoint KMS de CSFLE; `CVE-2026-96748` al
delimiter codificado en host de URI; y `CVE-2026-96749` al overflow de
codificación BSON. Aplican las restricciones de uso anteriores. La
`CVE-2026-106435` afecta decodificación explícita de buffers BSON malformados,
no el transporte Mongo normal utilizado por Motor.

## Imágenes y componentes externos (Trivy)

Resultados para los artefactos escaneados el 2026-12-04. Las cantidades son
hallazgos del scanner, no vulnerabilidades necesariamente explotables desde
la aplicación.

| Imagen | Critical | High | Revisión / disposición |
|---|---:|---:|---|
| MS1 | 0 | 54 | Debian base: OpenSSL/QUIC (`CVE-2026-107494`, `-124709`), SQLite (`-119373`, `-119374`, `-119379`), zstd (`-124851`), systemd/udev (`-16742`), ACL (`-54369`), ncurses (`CVE-2025-69720`), util-linux/login/mount (`-76642`, `-78408`, `-78409`, `-78410`) y Perl (`-9538`). Esos componentes/funciones no forman parte de la ruta de petición (QUIC no está habilitado; no se usa SQLite, systemd, ACL, terminal, mount ni Perl). Riesgo residual bajo; no se infiere que toda dependencia de SO sea falsa positiva. |
| MS2 | 0 | 54 | Mismo grupo Debian que MS1; sin avisos de librerías Python aparte de la excepción pydantic-settings no aplicable. Los CVE OpenSSL listados son QUIC y el servicio usa HTTP(S), no QUIC. |
| MS3 | 0 | 57 | Mismo grupo Debian, más PyMongo: `CVE-2026-106435`, `-96748`, `-96749`, `-88029`, `-96747` y los avisos pip-audit. Aplicabilidad PyMongo delimitada arriba; los componentes Debian restantes no se invocan en la ruta de aplicación. Riesgo residual bajo, sujeto a los límites de request y memoria del Compose publicado. |
| Mongo `mongo:8.0` | 1 | 36 | Digest escaneado corresponde a MongoDB `8.0.38`; Trivy atribuye Critical `CVE-2025-68121` y los High Go adicionales a `/usr/local/bin/gosu` (Go stdlib 1.24.6), no a `mongod`. Gosu 1.19 usa `os`, `os/exec`, `runtime`, `syscall` y cambio de identidad; no importa ni ejecuta `crypto/tls`, y hace `exec` del proceso objetivo. El advisory requiere reanudación TLS con mutación de `ClientCAs`/`RootCAs`, por tanto no aplica a ese helper. No requiere parche del proveedor. `CVE-2026-78661` aparece en herramientas auxiliares `mongo*` (HTML parser Go), no en el daemon ejecutado. `js-yaml` 3.13.1 (`CVE-2026-59869`, `-84375`, `GHSA-5p4m-2wfm-xmqj`) solo se carga por el entrypoint al parsear un archivo YAML pasado mediante `--config`; el servicio Compose no pasa ese argumento ni usa esa ruta. Sin CVE Critical/High aplicable al `mongod` observado; no se actualizó la imagen. |
| Traefik `v3.7.16` | 0 | 9 | `CVE-2026-107494`/`-124709` (OpenSSL QUIC, no habilitado); `CVE-2026-116587` (go-jose: JWK RSA sobredimensionado en JWT; no hay middleware JWT/JWS); `CVE-2026-140044` (BusyBox httpd/OpenRC, no se ejecuta); `CVE-2026-78661` (`x/net/html`, no hay flujo que parsee HTML no confiable). Riesgo residual bajo por componentes/funciones no usados; Docker API solo por proxy. |
| Socket proxy `0.3.0` | 0 | 2 | `CVE-2025-26519` (musl iconv EUC-KR→UTF-8): HAProxy no invoca iconv ni procesa texto EUC-KR. High de paquete sin ruta aplicable; proxy conserva UID 99 y allowlist GET. |
| Consul `2.1.0` Alpine | 1 | 16 | Rechazada: incluye Brotli Critical `CVE-2026-111497`, además de avisos Go/OpenSSL. |
| Consul `2.1.1-ubi` | 0 | 5 | Seleccionada: corrige advisories de Consul ACL/JWK/Go y evita Brotli vulnerable. Quedan sqlite (`CVE-2026-119373`, `-119379`, `-119586`), json-glib (`-120194`) y libzstd (`-124851`); el agente usa su binario Go y no configura SQLite/json-glib ni carga esas bibliotecas en su ruta de servicio comprobada. No hay Critical; riesgo residual bajo. |

Los conteos describen paquetes presentes, no son equivalentes a CVE explotables.
No se cambió Mongo, Traefik ni el socket proxy porque las rutas vulnerables
identificadas no se ejercitan por la configuración efectiva. No se persigue
cero findings ni se requiere aceptación humana para las excepciones documentadas;
si se habilita QUIC, JWT, `mongod --config`, herramientas Mongo en runtime o una
fuente no confiable para URI/identificadores, esta evaluación deja de aplicar.

## Bandit y Gitleaks

- Bandit: MS1 un `B105` Low en el middleware de correlación (constante de
  cabecera, no secreto); MS2 un `B311` Low en generación no criptográfica de
  valor auxiliar; MS3 solo Low: `B105` sobre cadenas/configuración y `B404` /
  `B603` en subprocess de backup con argumentos construidos y entradas
  validadas, más `B112` en ciclos de reintento controlados. No se hallaron
  issues de severidad Medium/High/Critical. Infra: cero hallazgos.
- Gitleaks: MS1 y MS3 cero. MS2 dos `generic-api-key` en tests de redacción:
  un valor `sk-…` explícitamente sintético para probar `redact_value`, y una
  URL de ejemplo `api.example.com` para comprobar redacción de parámetros.
  Infra tres: `evidence.json:126` es un SHA de commit de 40 hex, no una
  credencial; las dos coincidencias de `provision_mongo_users.test.mjs` son
  variables secret de fixtures generadas/inyectadas para los tests. Revisión
  realizada contra los blobs históricos señalados por Gitleaks. No son
  credenciales reales y no se añadió allowlist global.

## Pruebas y límites de cierre

- MS1: 256 tests; MS2: 193 tests. La regresión completa MS3 se ejecutó con
  MongoDB 8.0 desechable, credenciales aleatorias, `pdf_ms3_test` e inspector
  de privilegios acotados: 2310 passed, 6 skipped. Incluyó API, GridFS y un
  worker real contra MS2 simulado. Infra en WSL/Linux: 433 passed, 1 skipped,
  5 deselected; el skip es el laboratorio Docker opt-in y los deselected son
  pruebas HTTP/resilience explícitamente fuera del entorno aislado. No se
  ejecutaron escenarios B5.1–B5.3.
- El harness del Mongo temporal ahora verifica el digest observado
  `sha256:bdc216e9d5a6ec2cfdac789b5832fdab64cd32055f59885cae918a92de63c361`
  (MongoDB 8.0.38); identidad y datos se eliminan al terminar. La comprobación
  de imagen previa fallaba solo porque el test tenía un digest obsoleto.
- Los cuatro lockfiles pasan `uv lock --check`; Compose valida con
  `docker compose config --quiet`. Se añadieron PyYAML como dependencia de
  tests declarada y los dos servicios que faltaban al contrato del Compose de
  mantenimiento, detectados por la regresión WSL.
- Los tests de Infra para HTTP TEST destructivo no se ejecutaron: el stack de
  integración activo no es el proyecto aislado `pdf-http-test`.
- No se ejecutaron Vegeta ni B5.1–B5.3. Las pruebas completas usan un Mongo
  desechable separado; no leen ni borran los datos del stack integrado.
- El stack integrado se recuperó recreando únicamente `db`, `crud-service` y
  `worker` tras detectar referencias a una red Docker obsoleta; no se eliminaron
  volúmenes. Compose reporta saludables Mongo, CRUD, Gateway, Extract y Consul;
  Worker está en ejecución. CRUD y Worker corren como `10001:10001`, con
  memoria limitada a 512 MiB. El socket proxy mantiene `POST/EXEC/START/STOP`
  deshabilitados, `CONTAINERS/NETWORKS/EVENTS/INFO` habilitados y los demás
  grupos denegados según su allowlist efectiva.
- **Cierre técnico sin findings bloqueantes identificados.** El Critical de
  Mongo es no aplicable a `gosu`; los High residuales se limitan a componentes
  auxiliares/configuración no usada o dependencias de SO no alcanzables en la
  ruta efectiva. Las excepciones PyMongo/pydantic-settings están justificadas
  por advisories y usos concretos. No se identifica riesgo que requiera
  aprobación humana; cualquier política corporativa de aceptación formal
  prevalece sobre esta evaluación técnica.
