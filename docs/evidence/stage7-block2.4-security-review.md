# Etapa 7 · Bloque 2.4 — revisión de seguridad y evidencia A26

Fecha de ejecución: 2026-12-04. Alcance: ramas locales `integration/stage6-final`
de MS1, MS2, MS3 e Infra. No se hizo push, merge, cambio a `main` ni prueba
Vegeta. Los reportes detallados de escáneres están en el directorio temporal
local de la ejecución; no se versionan bases de datos de vulnerabilidades ni
hallazgos que puedan contener material sensible.

## A26 y runtime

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
| MS2 | `CVE-2026-58203`, pydantic-settings 2.14.0 (fix 2.14.2) | No se actualizó: el advisory afecta el origen `NestedSecretsSettingsSource`; el servicio no configura `secrets_dir` ni usa ese origen. Excepción de aplicabilidad pendiente de confirmación por política. |
| MS3 | Mismos advisories de PyMongo 4.17.0: `PYSEC-2026-4294`, `PYSEC-2026-4295`, `PYSEC-2026-4296`, `PYSEC-2026-4297`, `CVE-2026-106435`; pydantic-settings `CVE-2026-58203` | Revisión del código: uso estándar de Motor/PyMongo y GridFS; no se encontraron CSFLE/Queryable Encryption, descodificación de BSON arbitrariamente grande, ni identificadores GridFS ambiguos/no exactos requeridos por los avisos revisados. No equivale a remediación del driver; excepción pendiente de aprobación. |
| MS3 antes de actualización | dnspython `CVE-2026-114605`, `CVE-2026-128089`; AnyIO `CVE-2026-63374`; IDNA | Corregidos con dnspython 2.9.2, AnyIO 4.16.0 e IDNA 3.21. |

PyMuPDF se restringió a `<2` para evitar el salto incompatible al resolver
PyMuPDF 2.0. Los tres lockfiles se verificaron con `uv lock --check`.

## Imágenes y componentes externos (Trivy)

Resultados para los artefactos escaneados el 2026-12-04. Las cantidades son
hallazgos del scanner, no vulnerabilidades necesariamente explotables desde
la aplicación.

| Imagen | Critical | High | Revisión / disposición |
|---|---:|---:|---|
| MS1 | 0 | 54 | Paquetes Debian base (OpenSSL, SQLite, util-linux, systemd, Perl, ncurses, zstd, ACL). Sin hallazgos Python en pip-audit. Inventariar y actualizar la imagen base en ciclo separado; no se infiere inaplicabilidad solo por ser dependencias del SO. |
| MS2 | 0 | 54 | Mismo conjunto principal de paquetes Debian base; sin advisories Python salvo la excepción pydantic-settings ya indicada. |
| MS3 | 0 | 57 | Base Debian más PyMongo (`CVE-2026-106435`, `CVE-2026-96748`, `CVE-2026-96749`); PyMongo tiene además los cinco avisos pip-audit indicados arriba. Excepción de uso requiere aprobación. |
| Mongo `mongo:8.0` | 1 | 36 | No se declara falso positivo ni se acepta como corregido: incluye advisories Go en `stdlib`, incluido Critical `CVE-2025-68121`, y High adicionales. Imagen de tercero fuera del alcance de reconstrucción de servicios propios; requiere revisar tag/parches del proveedor antes del siguiente release. |
| Traefik `v3.7.16` | 0 | 9 | Versión actualizada por advisories de Traefik. Aún reporta 5 CVE High (OpenSSL, go-jose, BusyBox y `golang.org/x/net`); no considerados corregidos por la actualización. Endpoints solo en redes previstas y sin socket directo. |
| Socket proxy `0.3.0` | 0 | 2 | `CVE-2025-26519` (musl), High; revisión del advisory: explota conversión iconv EUC-KR→UTF-8, no usada por la configuración HAProxy. Riesgo de imagen de tercero permanece. |
| Consul `2.1.0` Alpine | 1 | 16 | Rechazada: además de advisories de Consul/Go y OpenSSL, incluye Critical Brotli `CVE-2026-111497` transitivo. |
| Consul `2.1.1-ubi` | 0 | 5 | Seleccionada: actualización de Consul aborda advisories de ACL/JWK/Go y evita la dependencia Brotli del artefacto Alpine. Altos restantes: `CVE-2026-119373`, `-119379`, `-119586` (sqlite-libs), `CVE-2026-120194` (json-glib), `CVE-2026-124851` (libzstd, sin versión corregida reportada). Sin Critical. |

Los hallazgos de imagen permanecen como deuda explícita; el cambio de imagen
Consul no representa una declaración de stack libre de vulnerabilidades.

## Bandit y Gitleaks

- Bandit: MS1 un `B105` Low en el middleware de correlación (constante de
  cabecera, no secreto); MS2 un `B311` Low en generación no criptográfica de
  valor auxiliar; MS3 solo Low: `B105` sobre cadenas/configuración y `B404` /
  `B603` en subprocess de backup con argumentos construidos y entradas
  validadas, más `B112` en ciclos de reintento controlados. No se hallaron
  issues de severidad Medium/High/Critical. Infra: cero hallazgos.
- Gitleaks: MS1 y MS3 cero. MS2 dos `generic-api-key` en tests de redacción:
  cadenas deliberadas para comprobar detección/redacción, no credenciales.
  Infra tres: evidencia saneada de etapa anterior y fixtures de pruebas de
  aprovisionamiento Mongo con valores de prueba. No se incluyeron valores en
  este informe ni se añadió una allowlist global. Confirmar que fixtures y
  evidencia sigan siendo sintéticos antes de publicar artefactos.

## Pruebas y límites de cierre

- MS1: 256 tests; MS2: 193 tests; MS3: 230 tests focalizados del worker;
  Infra: 17 tests de hardening/Consul. Los tres lockfiles pasan `uv lock
  --check`; Compose valida con `docker compose config --quiet`.
- La ejecución completa de MS3 en Windows terminó con 1791 aprobados, 11
  omitidos y fallos/errores en la parte de integración Mongo, porque el
  entorno no tenía `MONGO_TEST_URL` aislada configurada (no se usó el Mongo
  del stack como sustituto). La suite completa de Infra no pudo recopilarse
  en Windows: un test importa `fcntl`, disponible en POSIX pero no Windows.
  No se atribuyen estos resultados a cambios A26.
- Los tests de Infra para HTTP TEST destructivo no se ejecutaron: el stack de
  integración activo no es el proyecto aislado `pdf-http-test`.
- El stack de integración quedó saludable tras recrear servicios y Consul.
  No se ejecutaron Vegeta, push ni merge.
- **No se certifica cierre sin excepciones**: siguen abiertos los hallazgos de
  imágenes de terceros (especialmente Mongo Critical/High), y las excepciones
  PyMongo/pydantic-settings requieren aprobación del responsable de seguridad.
  La evidencia de A26 y los controles runtime sí quedan verificados.
