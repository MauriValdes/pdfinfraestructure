# Laboratorio desechable 6.9.1.a — aislamiento efectivo de MongoDB

Este fixture no usa Compose compartidos, `.env`, bases/volúmenes existentes ni puertos publicados. Genera un proyecto Compose y credenciales efímeras por ejecución; recursos con labels del proyecto único. La limpieza ejecuta `down --volumes` solo para ese nombre aleatorio, después de comprobar labels de propiedad.

## Requisitos y ejecución (Windows / PowerShell)

- Docker Desktop iniciado con contenedores Linux y Docker Compose v2.
- Python 3.12+ con `pytest` en el entorno activo (`.\.venv\Scripts\Activate.ps1` si corresponde).
- Internet la primera vez para descargar `mongo:8.0`, `python:3.12-slim` e instalar PyMongo durante el build.

Desde `pdfinfraestructure`:

```powershell
.\tests\mongo_isolation\run.ps1
```

También puede ejecutarse con:

```powershell
$env:PDF_MONGO_ISOLATION_LAB = "1"
python -m pytest -q tests/test_mongo_isolation_lab.py -m mongo_isolation
```

Las sondas tienen límites de 1.5–2.5 s en la selección/conexión/socket y los subprocess tienen timeouts. Es opt-in, no parte de la suite local normal.

## Ensayo reproducible

1. Un writer mantiene un `MongoClient` PyMongo con pool de una conexión y hace una escritura positiva; el controlador hace otra. Se capturan las IP de Mongo en las redes `writers` y `control`.
2. `docker network disconnect` retira Mongo de la red writer sin parar el proceso. Se prueban operaciones de escritura por hostname y por cada IP anterior capturada, desde writer y cliente externo simulado, además de reutilizar la sesión persistente del writer. El controlador mantiene acceso.
3. Los errores se clasifican: solo fallos de conexión/selección/socket conocidos cuentan como denegación. Errores Mongo no relacionados con conectividad y errores de programación/configuración hacen fallar la prueba. El controlador verifica que cada etiqueta única de intento denegado está ausente y que las escrituras positivas iniciales existen.
4. Un contenedor separado `restart_probe` cambia efectivamente de `unless-stopped` a `no`; se usa `SIGKILL` y se verifica que no reaparece. El writer persistente de probes permanece disponible.
5. Se desconecta Mongo del controlador y se conecta a la red `offline` interna. Se captura la IP vigente de esa red; el writer persistente y el cliente externo prueban por hostname y por las IP vigente/anterior. Solo el cliente offline consigue insertar. Este cliente autorizado verifica que no persistió ningún intento posterior al corte y que las escrituras positivas del writer, controlador y fase offline sí existen.
6. Se comprueban adjuntos efectivos a redes, políticas y ausencia de bindings del puerto 27017 al host.

No se usan `currentOp` ni el estado de contenedores detenidos como demostración de aislamiento. `SIGKILL` se usa exclusivamente para simular una caída del servicio `restart_probe` dentro de este laboratorio desechable; no es un procedimiento operativo ni una instrucción para servicios o datos reales.

## Mecanismo y limitaciones

El mecanismo experimental es retirar el endpoint Mongo del bridge Docker de writers. La prueba confirma el corte efectivo con sockets Mongo persistentes, clientes nuevos y escrituras reales, tanto por DNS como por las IP capturadas de las redes Docker. Las redes de writer, controlador, externo y offline son distintas; en la fase offline Mongo solo comparte la red interna con el cliente offline.

Es una prueba de Docker Desktop/Linux containers, no valida firewall del host Windows, clientes físicos/NAT, rutas de host/túneles, Docker socket privilegiado ni redes no representadas por el fixture. El cliente externo simula solo una red Docker aislada; tampoco integra la suspensión de schedulers externos ni enumera todos los writers reales. No es el adaptador/integración final de 6.9.1 y no autoriza `safe_to_mutate`, reconciliación ni acciones destructivas.

## Resultado reproducible de esta revisión

Ejecutado en Windows / PowerShell 5.1, Docker Engine 29.4.1 y Docker Compose 5.1.3:

```text
.\tests\mongo_isolation\run.ps1
1 passed in 118.03s
```

El proyecto temporal terminó sin contenedores, redes o volúmenes residuales. El test falla si una escritura denegada aparece en Mongo, una denegación es por autenticación/autorización o error inesperado en lugar de conectividad, el cliente offline no puede escribir, o redes/policies/bindings efectivos no coinciden.
