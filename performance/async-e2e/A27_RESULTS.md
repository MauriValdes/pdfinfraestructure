# A27 — rendimiento y escalabilidad (V0–V5)

**Fecha:** 2026-12-04
**Resultado:** V0 corregido y V1–V5 ejecutados en el proyecto desechable.
**Cierre:** mediciones completadas, sin SLO académico. En V3 no apareció backpressure hasta 5/s; este es el máximo ensayado, no una capacidad máxima certificada.

## Alcance y entorno

- Se usó el reemplazo mínimo de `performance/async-e2e/`, porque el harness
  mencionado en el plan no estaba en el candidato ni en las copias locales.
  Seis tests locales del reemplazo pasan.
- Proyecto Compose aislado: `stage7b1-a27-20261204`, entrada solo en
  `127.0.0.1:18080`, base Mongo y volúmenes propios. No se modificó el proyecto
  ni el volumen `stage7b1-20261204`.
- Candidato confirmado: MS1 `4eebc7e65e2205b023fae3ad91abb7ee116f0038`;
  MS2 `25f11c0bba4f6c3210fe7780e2d1f035505b30ee`;
  MS3 `790e564f7cb98007954a984d5cb7c13abcb2308e`;
  Infra `10c3f44c872a4eeb60235b700cf51616ebb3baff`.
- WSL2 / Ubuntu, Docker Server 29.8.0 y Vegeta 12.12.0. Límite observado de
  WSL: 8 vCPU y 3.5 GiB RAM.
- Los perfiles medidos usaron PDFs sintéticos válidos. D usa checksums únicos;
  I usa un único checksum repetido. Configuraciones V0/V1: 1 MS2/1 worker;
  V2: 1 MS2/2 workers; V3–V5: 2 MS2/1 worker salvo comparación V3 explícita.
- Las cifras de latencia son de respuestas HTTP observadas por Vegeta. El
  throughput de recepción es el `throughput` del reporte Vegeta nativo.
  Throughput de completados usa documentos `completed` entre el primer
  `created_at` y el último `completed_at`. Cola y tiempos se consultaron en
  Mongo limitado a checksums de cada corrida.
- El tiempo exclusivo de extracción **no se midió**: el candidato no expone
  timestamps fiables de inicio y fin por llamada de extracción. CPU/memoria de
  host son muestras de WSL y pueden incluir otros contenedores ya activos.

## Resultados

| Corrida | Carga y configuración | HTTP / latencia p50·p95·p99 | Procesamiento y cola | Resultado |
|---|---|---|---|---|
| V0 diagnóstico (no válido como baseline) | 1/s × 10 s; 1 MS2/1 worker | 10/10 respuestas 202; Vegeta nativo ≈0.778 resp/s; 8.259·12.724·12.724 s | En el límite de observación: 8 `pending`, 2 `failed`, 9 retries; pico de cola 10. Luego los 10 terminaron `failed`. | Se detuvo la secuencia. Logs mostraron `forbidden` en MS2 y catálogo/ruta ausente en Traefik. |
| **V0 corregido** | 1/s × 10 s; 1 MS2/1 worker; D=10 | 10/10 202; **1.097 resp/s**; **241·2,305·2,628 ms** | 10/10 `completed`; 10 extracciones MS2; 0 retries; pico 5; cola final 0; **1.181 completados/s**. | Baseline válido, drenado. |
| **V1** | 2/s × 15 s; 1 MS2/1 worker; D=30 | 30/30 202; **2.055 resp/s**; **110·1,652·2,190 ms** | 30/30 `completed`; 30 extracciones; 0 retries; pico 2; cola final 0; **2.267 completados/s**. | Drenado. |
| **V2** | 2/s × 30 s; 1 MS2/2 workers; D=60 | 60/60 202; **2.028 resp/s**; **877·14,717·15,827 ms** | 60/60 `completed`; 60 extracciones; 5 retries; pico 41; cola final 0; **1.523 completados/s**. | Drenado; se comparó MS2 adicional a la misma carga. |
| **V3 — escala MS2** | 2/s × 30 s; 2 MS2/2 workers; D=60 | 60/60 202; **1.982 resp/s**; **117·1,591·2,146 ms** | 60/60 `completed`; 30 extracciones por MS2; 0 retries; pico 5; cola final 0; **2.012 completados/s**. | Mejora frente a V2 en cola/latencia observadas; workers iniciaron 43 y 17 trabajos. |
| **V3 — escala workers** | 2/s × 30 s; 2 MS2/1 worker; D=60 | 60/60 202; **2.030 resp/s**; **63·195·359 ms** | 60/60 `completed`; 30 extracciones por MS2; 0 retries; pico 5; cola final 0; **1.991 completados/s**. | A esta tasa, duplicar workers no elevó el throughput observado. |
| **V3 — escalón 3/s** | 3/s × 15 s; 2 MS2/1 worker; D=45 | 45/45 202; **3.050 resp/s**; **67·123·174 ms** | 45/45 `completed`; 22/23 extracciones MS2; 0 retries; pico 7; cola final 0; **2.989 completados/s**. | Drenado; sin backpressure HTTP. |
| **V3 — escalón 4/s** | 4/s × 10 s; 2 MS2/1 worker; D=40 | 40/40 202; **4.074 resp/s**; **65·123·265 ms** | 40/40 `completed`; 20 extracciones por MS2; 0 retries; pico 5; cola final 0; **3.828 completados/s**. | Drenado; sin backpressure HTTP. |
| **V3 — escalón 5/s** | 5/s × 10 s; 2 MS2/1 worker; D=50 | 50/50 202; **5.069 resp/s**; **64·100·209 ms** | 50/50 `completed`; 25 extracciones por MS2; 0 retries; pico 10; cola final 0; **5.013 completados/s**. | Drenado; sin backpressure HTTP hasta el máximo ensayado de 5/s. |
| **V4 — idempotencia** | 8/s × 5 s; 2 MS2/1 worker; I=50 copias idénticas | 40 requests; 1×202 y 39×200; **8.183 resp/s**; **18·52·84 ms** | 1 ID, 1 documento `completed`, 1 extracción; 0 retries; pico/final 0. | Sin duplicación de identidad, documento ni extracción. |
| **V5 — resiliencia** | 2/s × 20 s; 2 MS2/1 worker; D=40; detener MS2-1 durante 5 s | 40/40 202; **2.041 resp/s**; **65·95·109 ms** | 40/40 `completed`; 3 retries; pico 6; cola final 0; **1.938 completados/s**; 36 extracciones en MS2-2 y 4 en MS2-1 tras restaurar. | Una réplica se interrumpió y restauró; sin fallos terminales ni pérdida observada. |

Latencia de cola y total (`queue wait p50/p95/p99`; `created→completed p50/p95/p99`):

| Corrida | Espera de cola (ms) | Total hasta terminal (ms) |
|---|---:|---:|
| V0 corregido | 2,769 / 4,856 / 5,238 | 3,650 / 6,021 / 6,036 |
| V1 | 613 / 1,336 / 1,393 | 786 / 1,480 / 1,507 |
| V2 | 5,296 / 6,665 / 6,724 | 30,886 / 36,113 / 37,069 |
| V3 escala MS2 | 767 / 5,127 / 5,727 | 1,057 / 6,528 / 7,908 |
| V3 escala workers | 604 / 1,132 / 1,713 | 675 / 1,214 / 2,037 |
| V3 3/s | 571 / 1,738 / 2,136 | 647 / 1,887 / 2,338 |
| V3 4/s | 622 / 1,052 / 1,191 | 683 / 1,124 / 1,308 |
| V3 5/s | 823 / 3,215 / 3,502 | 891 / 3,276 / 3,585 |
| V4 | 861 / 861 / 861 | 1,004 / 1,004 / 1,004 |
| V5 | 946 / 5,135 / 5,776 | 1,108 / 6,218 / 10,394 |

Picos de recursos relevantes (CPU Docker; memoria):

| Corrida | MS2 | Workers | CRUD / Mongo | WSL |
|---|---|---|---|---|
| V0 corregido | 0.3%; 166.7 MiB | 0.6%; 108.3 MiB | CRUD 101%; 259 MiB; Mongo 1.8%; 120 MiB | CPU  no disponible (una muestra); RAM usada ≈2.02 GiB |
| V1 | 48.6%; 167.6 MiB | 6.9%; 108.8 MiB | CRUD 100%; 267 MiB; Mongo 110%; 179 MiB | CPU 43.8%; RAM usada ≈2.33 GiB |
| V2 | 21.0%; 159.6 MiB | W1 41.9%, 98.7 MiB; W2 32.8%, 103.2 MiB | CRUD 130%; 226 MiB; Mongo 154%; 270 MiB | CPU 38.7%; RAM usada ≈1.94 GiB |
| V3 escala MS2 | MS2-1 69.0%; 161.5 MiB; MS2-2 57.5%; 168.6 MiB | W1 8.3%, 107.0 MiB; W2 52.4%, 108.1 MiB | CRUD 147%; 271.6 MiB; Mongo 10.2%; 125.8 MiB | CPU 28.7%; RAM usada ≈2.40 GiB |
| V3 escala workers | MS2-1 23.1%; 165.2 MiB; MS2-2 45.7%; 153.6 MiB | 7.5%; 107.5 MiB | CRUD 24.5%; 238.6 MiB; Mongo 58.6%; 100.7 MiB | CPU 23.6%; RAM usada ≈2.32 GiB |
| V3 escalera 3–5/s | máximos por réplica <30% en muestreo | máximo muestreado 29.8%; 108.2 MiB | CRUD máximo 76.5%; 260.9 MiB; Mongo 74.8%; 108.0 MiB | CPU máx. 29.9%; RAM usada máx. ≈2.34 GiB |
| V4 | MS2-1 41.6%; 170.2 MiB; MS2-2 33.8%; 154.5 MiB | 0.2%; 108.1 MiB | CRUD 43.5%; 249.4 MiB; Mongo 1.4%; 112.2 MiB | CPU 22.9%; RAM usada ≈2.19 GiB |
| V5 | MS2-1 35.7%; 161.0 MiB; MS2-2 38.7%; 163.4 MiB | 9.9%; 109.2 MiB | CRUD 54.4%; 235.3 MiB; Mongo 8.3%; 112.8 MiB | CPU 33.9%; RAM usada ≈2.24 GiB |

Porcentaje Docker puede superar 100% cuando un contenedor usa más de un core.
La memoria Docker indicada es pico muestreado, no límite ni consumo promedio.

## Incidencias, integridad y límites

1. El Consul nuevo del proyecto desechable no tenía ACL bootstrap, políticas ni
   tokens provisionados. Los tokens preexistentes de configuración no daban
   acceso a esa instancia vacía. Se inicializó únicamente ese Consul, se
   crearon `ms2-registration` y `traefik-catalog-read`, y se actualizaron los
   tokens del `.env` aislado. MS2 quedó registrado y healthy; Traefik pudo leer
   el catálogo. No se alteró el Consul del proyecto preservado.
2. Las 10 entradas del V0 diagnóstico fallido se dejaron separadas en la base
   aislada; no se reintentaron ni se mezclaron en los perfiles válidos. El
   conteo final fue 406 documentos: 396 `completed` de V0 corregido–V5 y esos
   10 `failed` del diagnóstico. En las corridas D, recibos/documentos únicos
   coincidieron; V4 persistió una identidad y una extracción para el checksum I.
3. Dos lanzamientos anteriores de V3 se abortaron con `WSL/Service/WSAETIMEDOUT`
   antes de crear resultados o enviar requests. Tras el reinicio de WSL se
   reanudó en V3 sin repetir V0–V2. Al levantar el proyecto se retiró del
   catálogo A27 una entrada MS2 vieja y se verificaron exactamente dos
   instancias passing antes de cargar. No se tocó el Consul preservado.
4. La rampa V3 llegó hasta 5/s sin 429/503 ni errores de transporte; no se
   observó backpressure en ese rango. 5/s es solo el máximo ensayado y no
   representa un límite de capacidad ni SLO. V2 sí observó cola pico 41 y 5
   retries con una MS2/2 workers; escalar a dos MS2 a la misma tasa redujo la
   cola observada a 5 y eliminó retries en esa corrida.
5. V5 interrumpió una sola réplica por 5 s. Las 40 entradas terminaron
   `completed`; hubo 3 retries y no hubo estado final `failed`. Las dos
   instancias MS2 quedaron healthy y passing al cierre. No se fijan SLO ni
   umbrales académicos.

## Reproducción y evidencias

El harness no administra Compose ni limpia datos. Ejemplos ejecutados desde
WSL; usar corpus y directorio de resultados nuevos para una repetición:

```sh
python3 performance/async-e2e/harness.py generate \
  --output /tmp/a27/V0-D --run-id V0 --distinct 10 --identical 1
python3 performance/async-e2e/harness.py attack \
  --corpus /tmp/a27/V0-D --output /tmp/a27/results/V0 \
  --profile V0 --mode D --rate 1/s --duration 10s \
  --expected-unique 10 --drain-timeout 300

python3 performance/async-e2e/harness.py generate \
  --output /tmp/a27/V1-D --run-id V1 --distinct 30 --identical 1
python3 performance/async-e2e/harness.py attack \
  --corpus /tmp/a27/V1-D --output /tmp/a27/results/V1 \
  --profile V1 --mode D --rate 2/s --duration 15s \
  --expected-unique 30 --drain-timeout 300

python3 performance/async-e2e/harness.py generate \
  --output /tmp/a27/V2-D --run-id V2 --distinct 60 --identical 1
python3 performance/async-e2e/harness.py attack \
  --corpus /tmp/a27/V2-D --output /tmp/a27/results/V2 \
  --profile V2 --mode D --rate 2/s --duration 30s \
  --expected-unique 60 --drain-timeout 300

# Generar cada corpus V3 por separado; mantener 2 MS2/1 worker.
python3 performance/async-e2e/harness.py generate \
  --output /tmp/a27/V3-45-D --run-id V3-3 --distinct 45 --identical 1
python3 performance/async-e2e/harness.py generate \
  --output /tmp/a27/V3-40-D --run-id V3-4 --distinct 40 --identical 1
python3 performance/async-e2e/harness.py generate \
  --output /tmp/a27/V3-50-D --run-id V3-5 --distinct 50 --identical 1
# Escalera V3: usar corpus fresco por cada escalón.
python3 performance/async-e2e/harness.py attack \
  --corpus /tmp/a27/V3-45-D --output /tmp/a27/results/V3-3 \
  --profile V3-3 --mode D --rate 3/s --duration 15s \
  --expected-unique 45 --drain-timeout 300
python3 performance/async-e2e/harness.py attack \
  --corpus /tmp/a27/V3-40-D --output /tmp/a27/results/V3-4 \
  --profile V3-4 --mode D --rate 4/s --duration 10s \
  --expected-unique 40 --drain-timeout 300
python3 performance/async-e2e/harness.py attack \
  --corpus /tmp/a27/V3-50-D --output /tmp/a27/results/V3-5 \
  --profile V3-5 --mode D --rate 5/s --duration 10s \
  --expected-unique 50 --drain-timeout 300

# V4: 50 copias de un PDF idéntico; el target usa una identidad repetidamente.
python3 performance/async-e2e/harness.py generate \
  --output /tmp/a27/V4-I --run-id V4 --distinct 0 --identical 50
python3 performance/async-e2e/harness.py attack \
  --corpus /tmp/a27/V4-I --output /tmp/a27/results/V4 \
  --profile V4 --mode I --rate 8/s --duration 5s \
  --expected-unique 1 --drain-timeout 300

# V5: proyecto desechable; generar 40 D y restaurar automáticamente una réplica nombrada.
python3 performance/async-e2e/harness.py generate \
  --output /tmp/a27/V5-D --run-id V5 --distinct 40 --identical 1
python3 performance/async-e2e/harness.py attack \
  --corpus /tmp/a27/V5-D --output /tmp/a27/results/V5 \
  --profile V5 --mode D --rate 2/s --duration 20s \
  --expected-unique 40 --drain-timeout 300 \
  --interrupt-container stage7b1-a27-20261204-extract-service-1 \
  --interrupt-after 5 --interrupt-for 5
```

V0–V5 conservan resumen saneado, reporte nativo Vegeta, muestreo de recursos y
manifest de checksums sintéticos en `evidence/2026-12-04/`.
`results.bin`, targets y corpus completos permanecen fuera del repositorio en
`%LOCALAPPDATA%\Temp\opencode\stage7-a27-lab\`.

**Cierre:** V0–V5 medidos y drenados en el entorno autorizado desechable.
V3 no observó backpressure hasta 5/s; no se afirma un límite máximo ni SLO.
Tras capturar evidencia, el proyecto se detuvo con `docker compose down` sin
`--volumes`; los volúmenes A27 y el volumen Mongo original permanecen. No se
hizo commit, push ni cambio en `main`.
