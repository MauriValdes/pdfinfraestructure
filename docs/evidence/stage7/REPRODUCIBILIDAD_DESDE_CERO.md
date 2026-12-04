# Verificación sanitizada de reproducibilidad desde cero

**Fecha:** 2026-12-04
**Alcance:** preparación local, bootstrap/provisioning y smoke mínimo. No sustituye ni repite la aceptación A01–A28, A27/Vegeta ni las auditorías.

## Checkout y herramientas

Se usaron cuatro clones limpios de `integration/stage6-final`, como repositorios hermanos:

| Repositorio | HEAD del clon base |
|---|---|
| Gateway MS1 | `94d71bb` |
| Extractor MS2 | `3e65cbd` |
| CRUD MS3 | `f8ccd4e` |
| Infraestructura | `a813966` |

Los cambios locales de Infra para esta verificación se copiaron al clon aislado; no se copió `.env` ni `.secrets/` desde otros checkouts.

Docker se comprobó desde Ubuntu/WSL2: Engine `29.8.0`, Compose `v5.5.1`, Linux/amd64. OpenSSL `3.5.5`. La generación TLS requiere permisos POSIX y debe ejecutarse desde WSL/Linux, no sobre un checkout cuyo `.secrets/` resida en NTFS.

## Resultado

- Pruebas focalizadas finales de setup y Compose: **18 passed**. La tanda focalizada previa de setup, certificados y Compose: **24 passed**.
- `uv run --locked python -m scripts.local_setup init`: creó `.env` con proyecto aleatorio/aislado, credenciales Mongo nuevas y TLS privado; el comando rechaza sobrescribir un `.env` existente.
- `docker compose ... config --quiet`: correcto.
- `docker compose ... up -d --wait db consul`: ambos servicios sanos; el volumen Mongo nuevo ejecutó el provisioning inicial least-privilege.
- `docker compose ... run --rm consul-setup`: bootstrap ACL y creación/verificación de policies y tokens runtime completados. Consul no publica puerto al host; el helper se ejecuta en la red privada.
- `docker compose ... up -d --build --wait`: los nueve servicios runtime declarados quedaron `healthy` o `running` según su healthcheck.
- Smoke acotado: MS1 `GET /health` respondió; el healthcheck de MS3 `/ready` quedó sano; un PDF sintético recibió ticket durable, llegó a `completed`, el resultado se consultó por ID y el POST duplicado reutilizó la misma identidad. Evidencia del comando PowerShell: `status=completed`, `result_available=true`, `idempotent=true`.

## Límite del host y preservación

El daemon ya tenía agotados sus pools predeterminados de subred Docker. El primer intento de crear todas las redes del nuevo Compose falló por falta de subred, tras crear parcialmente redes/volúmenes desechables. Para completar la verificación se usó un override **temporal y no versionado** que asignó `10.253.0.0/24` y `10.253.1.0/24` a las dos redes que faltaban; las redes ya creadas conservaron sus subredes. El procedimiento general para asignar CIDR locales no solapados está en el README. No se borraron volúmenes ni redes preservadas.

El Compose activo `stage7b1-20261204` permaneció sin cambios. La validación aislada usa otro proyecto, puerto público loopback `18081` y volúmenes propios. Los recursos creados durante intentos anteriores siguen preservados y no se consideran evidencia del proyecto final.

## Credenciales históricas

No se acreditó propietario, exclusividad ni todos los consumidores de las credenciales históricas; no se rotaron ni probaron. Sigue pendiente la confirmación del propietario y la verificación de revocación documentadas en [`SECURITY_CREDENTIAL_ROTATION.md`](../../SECURITY_CREDENTIAL_ROTATION.md). Ningún valor secreto forma parte de esta evidencia.
