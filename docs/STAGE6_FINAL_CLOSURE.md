# Cierre de Etapa 6 — integración final

**Fecha:** 4 de diciembre de 2026
**Alcance:** consolidación de la evidencia aprobada, regresión de las ramas integradas y publicación de `integration/stage6-final` en los cuatro repositorios. No constituye aceptación de Etapa 7 ni autorización para fusionar a `main`.

## Resultado

Las ramas finales parten de los candidatos aprobados y contienen por ancestría todos los heads publicados pertinentes enumerados abajo. No hubo conflictos de integración funcional ni merges artificiales. Las únicas modificaciones nuevas de código son dos correcciones en pruebas: el import faltante de `Optional` en MS1 y el mock constructor-compatible de `MaintenanceSettings` en MS3. No se añadieron funcionalidades. Los commits y SHA publicados se registran al final de esta tabla una vez completado el push:

| Repositorio | Rama | SHA final publicado |
|---|---|---|
| `pdfapigateway` | `integration/stage6-final` | `3e1d73c` (commit de cierre) |
| `pdfextractext` | `integration/stage6-final` | `801c20c3915c03a89904b4468a4e952e032a88f8` |
| `pdfcrudservice` | `integration/stage6-final` | `adf690f` (commit de cierre) |
| `pdfinfraestructure` | `integration/stage6-final` | Incluye este informe; SHA exacto verificado en el registro final de publicación |

## Ramas y commits integrados

Los heads enumerados son los heads remotos observados después de `fetch`. Todos son ancestros de la rama final indicada; por tanto su contenido está preservado sin reescribir sus ramas.

| Repositorio | Ramas/head(s) integrados |
|---|---|
| `pdfapigateway` | `feature/async-api` `ef0f5f3f9a67c1990c3e5de9150f3ccc9a40977b`; `feature/stage6-integration` `4e2adf70365f9f33efbd36cf41f711c302315265`; `feature/stage6-observability` `4e2adf70365f9f33efbd36cf41f711c302315265`; `main` `8b1b0747863e717b6ccf7073abe2f302ad9ae411`. Las dos ramas Stage 6 apuntan al mismo commit.
| `pdfextractext` | `feature/stage5-ms2-consul` `801c20c3915c03a89904b4468a4e952e032a88f8`; `main` `f36f1ee6260189c6f17f2d74406901114b1ceae0`. |
| `pdfcrudservice` | `feature/async-api` `aaa2dc115e41274bd14b1b19ca5877ba707f9bf5`; `integration/async-processing` `34f3c088953868ecd64659c06e6cb6ed0644a1c9`; `feature/pdf-worker` `aa4a961b44339e4d24e5cf654e5e41a81f79817f`; `feature/stage6-maintenance` `841faa8f33abca1d4942a20d639bb1311e217fe2`; `feature/stage6-integration` `d551ef4dabc453927243e450c09cd636e2a9dcb4`; `main` `fbcddc1170e3d82b967cbde80c7707f389a59a98`. |
| `pdfinfraestructure` | `feature/async-api` `6325c3d155872f737616624b28e814cece5c0b10`; `feature/stage5-consul-traefik` `3b0222848d4c4fe14413929b0de3c8cf3cd1405b`; `feature/stage6-b52-execution` `6313fbdc0440b927d743d98b1966327712191755`; `feature/stage6-integration` `d9488b2046592bd8ce231873c000217882254f37`; `feature/stage6-maintenance-tools` `9e154a6333da0d57e6e68e2b206d2cb0e7044747`; `handoff/stage6-b52` `e2c645a993ea8f95f601023b0b8ea4205551f98a`; `integration/async-processing` `4b21809093c12a12d81092e9e11da7000d076b87`; `main` `d09ed0126eec2025b6bfeab7ecb52580cf0e0148`. |

## Evidencia y regresiones

La evidencia pública sanitizada está en [`docs/evidence/stage6-final/evidence.json`](evidence/stage6-final/evidence.json). No incluye credenciales, rutas privadas, logs brutos, IDs de correlación, bytes/texto de PDF ni direcciones privadas. Los manifiestos privados y sus hashes quedan solo como soporte verificable local.

- **B5.1:** aprobado mediante collector live equivalente, `DockerRestorePreflightObserver.collect`; la evidencia original histórica del handoff no se localizó. Inventario de escritores, identidad de origen/destino, aislamiento, destino vacío, credenciales y privilegios mínimos se verificaron; el origen quedó bloqueado por aislamiento. Los dos laboratorios descartables se limpiaron.
- **B5.2/A4:** previamente aprobado; no repetido. Restauración en base aislada completada con procesamiento deshabilitado; SHA-256 del archivo restaurado coincide con el informe de validación, las colecciones e índices requeridos están presentes y el conteo de anomalías es cero. No se reutilizó ese conjunto para B5.3.
- **B5.3:** aprobado tras aprobación humana conjunta y en una ventana. Nueve POST sin reintentos; cuatro documentos completados; duplicado idempotente; errores controlados; correlación y bytes originales verificados; limpieza sintética posterior dejó cero documentos/archivos/chunks. No se ejecutó Vegeta.
- **Regresión completa:** MS1 **256 passed**; MS2 **191 passed, 1 warning deprecado de `fitz`**; MS3 **2308 passed, 6 skipped, 43 warnings** contra MongoDB 8.0.38 desechable con identidades y privilegios esperados; Infra focalizada **238 passed**; harness E2E **6 passed**. Compose validado.
- El laboratorio Mongo de regresión MS3 fue independiente de B5.2/B5.3 y se retiró después de la suite.

## Limitaciones y alcance excluido

- El artefacto histórico original de B5.1 no apareció; se aprobó y registró el collector live equivalente, sin presentar el handoff histórico como existente.
- Las advertencias de MS2/MS3 se conservaron en el registro; no bloquean el cierre.
- No se ejecutó Vegeta, no se inició Etapa 7 y no se fusionó ninguna rama a `main`.
- B5.2 y B5.3 no se repitieron durante esta integración. Las dos correcciones de pruebas no cambian la implementación ni invalidan sus observaciones.
