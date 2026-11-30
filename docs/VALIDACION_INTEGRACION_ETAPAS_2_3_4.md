# Registro de validación de integración — Etapas 2, 3 y 4

## Propósito y alcance

Este documento registra las versiones, resultados automatizados y evidencias
funcionales de la integración de las etapas 2, 3 y 4. Es un registro histórico
de validaciones, no sustituye la arquitectura aprobada ni la matriz general de
aceptación de la Etapa 7.

Los resultados acumulados corresponden a suites ejecutadas
independientemente en sus respectivos repositorios. No representan una única
ejecución simultánea de los cuatro repositorios.

## Base validada

Los SHA completos siguientes se resolvieron con `git rev-parse` en el
repositorio correspondiente:

| Repositorio | Referencia proporcionada | SHA completo | Uso en esta validación |
|---|---|---|---|
| `pdfinfraestructure` | `e8a2694` | `e8a2694c5c48271b72e697a7512122fe1d13ae54` | Integración y corrección de configuración de Traefik. |
| `pdfapigateway` (MS1) | `41d26a90e3da86e6328a0127316ea825606756e8` | `41d26a90e3da86e6328a0127316ea825606756e8` | Versión utilizada en las pruebas funcionales de integración. |
| `pdfapigateway` (MS1) | `ef0f5f3f9a67c1990c3e5de9150f3ccc9a40977b` | `ef0f5f3f9a67c1990c3e5de9150f3ccc9a40977b` | Versión posterior que amplía únicamente la cobertura multipart en tests. |
| `pdfextractext` (MS2) | `f36f1ee` | `f36f1ee6260189c6f17f2d74406901114b1ceae0` | Versión validada de MS2. |
| `pdfcrudservice` (MS3) | `34f3c08` | `34f3c088953868ecd64659c06e6cb6ed0644a1c9` | Versión validada de MS3. |

La prueba multipart ampliada no modifica código de producción. Se distingue el
commit de MS1 empleado durante las pruebas funcionales del commit posterior
que agrega cobertura de una prueba existente.

## Resultados automatizados

| Repositorio / suite | Aprobadas | Observación |
|---|---:|---|
| MS3 — unitarias | 1.365 | Resultado histórico suministrado por el operador. |
| MS3 — integración real con MongoDB | 489 | Resultado histórico suministrado por el operador. |
| MS1 — regresión completa | 229 | Resultado de la suite completa, no suma de ejecuciones repetidas. |
| MS2 — regresión completa | 121 | Resultado histórico suministrado por el operador. |
| Infraestructura — pruebas automatizadas | 114 | Resultado histórico suministrado por el operador. |
| **Total acumulado** | **2.318** | Suites ejecutadas independientemente; 2 pruebas omitidas (`skipped`). |

El total es `1.365 + 489 + 229 + 121 + 114 = 2.318`. Las ejecuciones
multipart repetidas durante el diagnóstico y la ampliación de cobertura no se
añaden de nuevo a este total.

### Comandos y reproducibilidad

#### Comandos ejecutados con evidencia en esta sesión

Después de ampliar `tests/test_gateway.py::test_multipart_preserved` se
ejecutaron, en este orden, desde `pdfapigateway/`:

```powershell
uv run --locked pytest -q tests/test_gateway.py::test_multipart_preserved
uv run --locked pytest -q tests/test_gateway.py
uv run --locked pytest -q
```

Resultados respectivos: **1 passed**, **63 passed** y **229 passed**. Las dos
primeras ejecuciones son subconjuntos de la tercera y no se cuentan
separadamente en el total acumulado. Se observó una advertencia deprecada de
Starlette/AnyIO (`anyio.abc.BlockingPortal`); no hubo fallos.

La cobertura multipart también se ejecutó anteriormente en estas mismas tres
formas durante su revisión. Esas repeticiones tampoco se suman al resultado de
229 pruebas.

#### Resultados históricos suministrados por el operador

Los números de MS3, MS2 e infraestructura, así como los escenarios funcionales
descritos más adelante, se registran según la evidencia suministrada por el
operador. No se volvieron a ejecutar en la elaboración de este documento.
No se dispone aquí de una transcripción verificable de los comandos exactos
que produjeron esos resultados; por tanto, no se presentan como comandos
históricos comprobados.

#### Comandos recomendados para reproducir suites posteriormente

Los siguientes comandos son recomendaciones basadas en la documentación y
configuración presentes en los repositorios; no se afirma que fueran los
comandos históricos de los resultados indicados arriba:

```powershell
# pdfapigateway/
uv run pytest -q

# pdfextractext/
uv run pytest -q

# pdfcrudservice/: suite completa según README
uv run pytest

# pdfcrudservice/: selección de integración según el marcador del proyecto.
# Requiere MONGO_TEST_URL apuntando a MongoDB de pruebas aislado.
uv run pytest -m integration -q

# pdfinfraestructure/: suite local predeterminada según README.
uv run --locked pytest -q
```

La suite predeterminada de infraestructura excluye los marcadores
`integration_http` y `resilience`. Cualquier ejecución de pruebas de integración
real debe seguir las salvaguardas e instrucciones vigentes de cada proyecto y
usar servicios, bases y datos aislados. Estos comandos no se ejecutaron al
crear este registro.

## Evidencias funcionales informadas por el operador

### Recepción asíncrona

Se validó el flujo funcional siguiente:

- MS1 respondió **HTTP 202 Accepted**.
- Se devolvió un ticket de procesamiento.
- El estado pudo consultarse posteriormente.
- El checksum permitió comprobar idempotencia.
- El PDF original quedó persistido en GridFS.
- El procesamiento ocurrió de forma independiente mediante el worker.

### Compatibilidad de documentos anteriores

Se comprobó que documentos almacenados antes de incorporar la Etapa 4
continuaban siendo accesibles después de actualizar el entorno. Esta evidencia
corresponde a los documentos comprobados durante la integración; no afirma una
auditoría exhaustiva de todos los datos históricos.

### Indisponibilidad temporal de MS2 y corrección de infraestructura

**Primera prueba:**

- Documento: `6b0cec26a5ee5af80dacf630`.
- Traefik respondió HTTP 404.
- `attempt_count`: `1`.
- `last_error`: `ms2_http_404`.
- Estado final: `failed`.

El worker clasificó ese 404 como permanente. La corrección se aplicó
exclusivamente en infraestructura: se agregó la etiqueta
`traefik.docker.allownonrunning=true`, incluida en el commit
`e8a2694c5c48271b72e697a7512122fe1d13ae54`. No se modificó el worker.

Tras la corrección, Traefik respondió HTTP 500 en lugar de 404, permitiendo que
el flujo existente de resiliencia del worker tratara el error como temporal.

**Segunda prueba:**

- Documento: `6b0cf2d9a5ee5af80dacf635`.
- Estado final: `completed`.
- `attempt_count`: `4`.
- `page_count`: `2`.
- Texto extraído: 4.409 caracteres.
- `original_cleanup_status`: `pending`.

La respuesta HTTP 500 observada no es la respuesta 503 deseada para todos los
casos de ausencia de backend. La solución definitiva de enrutamiento queda
para la Etapa 5.

### Persistencia de reintentos tras interrupción abrupta del worker

Documento: `6b0cf5c4a5ee5af80dacf639`.

**Antes del reinicio:**

- `status`: `pending`.
- `attempt_count`: `1`.
- `last_error`: `ms2_http_500`.

**Después del reinicio:**

- `status`: `completed`.
- `attempt_count`: `2`.
- `processing_cycle_id` conservado.
- Nuevo `worker_id`.
- Nuevo `fencing_token`.
- `file_id` conservado.
- `page_count`: `3`.

Este escenario verifica la persistencia y continuación de los reintentos. **No**
verifica la recuperación de un lease vencido.

### Recuperación de un trabajo abandonado con lease vencido

Documento: `6b0cf8c2a5ee5af80dacf63d`.

**Procedimiento informado:**

1. Pausar MS2 mediante Docker Compose.
2. Enviar el PDF.
3. Detectar `processing`, lease vigente y `attempt_count=1`.
4. Interrumpir el worker mediante SIGKILL.
5. Restaurar MS2.
6. Confirmar directamente en MongoDB que el documento sigue en `processing`
   y que el lease venció.
7. Reiniciar el worker.

**Resultado informado:**

- `status`: `completed`.
- `attempt_count`: `2`.
- `processing_cycle_id` conservado.
- Nuevo `worker_id`.
- Nuevo `fencing_token`.
- `file_id` conservado.
- Lease eliminado al completar.
- `page_count`: `32`.
- `original_cleanup_status`: `pending`.

Este es el escenario que verifica la recuperación de un trabajo abandonado con
lease vencido, distinto del escenario anterior de reintento persistido.

### Integridad final informada

| Verificación | Resultado |
|---|---:|
| Documentos | 6 |
| Documentos `completed` | 5 |
| Documento `failed` conservado como evidencia del problema inicial de Traefik | 1 |
| Archivos originales en GridFS | 6 |
| Duplicados por checksum | 0 |
| Referencias GridFS duplicadas | 0 |
| Archivos GridFS sin documento asociado | 0 |
| Errores de integridad | 0 |

Se comprobaron checksums SHA-256 y tamaños correctos para los seis documentos.

El entorno se detuvo mediante Docker Compose `down` sin `-v`. El operador
verificó que el volumen `pdf-async-processing_integration_mongo_data` continuó
disponible. No se modificó ese volumen al crear este documento.

## Verificación complementaria de multipart en MS1

Durante la auditoría se planteó el riesgo de que el boundary del
`Content-Type` multipart entrante no coincidiera con el del cuerpo serializado
por HTTPX.

La verificación complementaria encontró:

- HTTPX efectivo y fijado en `uv.lock`: **0.28.1**.
- El comportamiento se probó con un boundary de entrada explícito y un PDF de
  prueba.
- El encabezado y los delimitadores del cuerpo saliente coincidieron.
- Un parser multipart recuperó exactamente los bytes originales del PDF.
- El Gateway respondió **HTTP 202**.
- El defecto no se reprodujo; la brecha identificada era de cobertura explícita
  de la prueba, no un defecto confirmado.

Se amplió exclusivamente `tests/test_gateway.py::test_multipart_preserved` en
el commit posterior de MS1
`ef0f5f3f9a67c1990c3e5de9150f3ccc9a40977b`. La prueba usa un boundary explícito
en la entrada, captura la solicitud saliente, interpreta el cuerpo con el
parser estándar `email` y verifica el número de partes, campo, nombre, tipo MIME
y bytes recuperados. No requiere que el boundary de salida sea idéntico al de
entrada.

Las validaciones posteriores de MS1 fueron:

- Prueba específica: **1 passed**.
- Módulo `tests/test_gateway.py`: **63 passed**.
- Suite completa: **229 passed**.
- `git diff --check`: sin errores.
- Código de producción: sin modificaciones.

Estas ejecuciones repetidas no se suman otra vez al total automatizado.

## Pull Requests y revisión

- MS3: [pdfcrudservice PR #1](https://github.com/MauriValdes/pdfcrudservice/pull/1)
- MS1: [pdfapigateway PR #1](https://github.com/MauriValdes/pdfapigateway/pull/1)
- Infraestructura: [pdfinfraestructure PR #1](https://github.com/MauriValdes/pdfinfraestructure/pull/1)

Según el estado informado, MS3 e infraestructura cuentan con revisión técnica
favorable del compañero A. La confirmación final del cambio de cobertura de
MS1 queda pendiente.

## Observaciones y límites

- En la prueba corregida de indisponibilidad, Traefik respondió HTTP 500 en
  lugar de 503. La recuperación automática se comprobó; el manejo definitivo
  de ausencia de backends pertenece a la Etapa 5.
- Se observaron advertencias deprecadas de dependencias durante pruebas; no
  provocaron fallos. Entre las observadas en la ejecución de MS1 figura la
  deprecación de `anyio.abc.BlockingPortal` reportada por Starlette.
- Las Etapas 5 y 6 no están implementadas según el alcance de este registro.
- Estos resultados no reemplazan ni completan por sí solos la matriz general
  de aceptación A01–A28 de la Etapa 7.
- Los resultados funcionales e históricos aquí consignados proceden de la
  evidencia suministrada por el operador; no se recrearon durante la creación
  del documento.
