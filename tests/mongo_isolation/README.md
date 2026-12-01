# Laboratorio desechable — aislamiento efectivo 6.9.1

Este fixture valida exclusivamente el alcance de aislamiento de red 6.9.1.
Usa un proyecto Compose y credenciales aleatorios por ejecución; no usa
Compose compartidos, `.env`, bases/volúmenes existentes ni puertos publicados.
La limpieza comprueba propiedad por labels antes de `down --volumes`.

## Requisitos y ejecución (Windows / PowerShell)

- Docker Desktop iniciado con contenedores Linux y Docker Compose v2.
- Python con `pytest` en el entorno activo.
- Acceso inicial a Internet para descargar las imágenes e instalar PyMongo.

Desde `pdfinfraestructure`:

```powershell
.\tests\mongo_isolation\run.ps1
```

También puede ejecutarse con `PDF_MONGO_ISOLATION_LAB=1` y pytest sobre
`tests/test_mongo_isolation_lab.py -m mongo_isolation`. La prueba es opt-in.
Las sondas y subprocess tienen límites de tiempo.

## Garantías 6.9.1 demostradas por el fixture

1. Se identifican el proyecto y sus contenedores, redes y volumen Mongo; se
   comprueban puertos publicados, rutas efectivas y membresía exacta de redes.
2. Se deshabilitan y vuelven a inspeccionar las restart policies de todos los
   writers inventariados.
3. Se retira Mongo de la red writer y después de la red controller, conectándolo
   a la red offline interna. No se restaura conectividad ante errores.
4. Se prueban operaciones positivas del controlador durante cuarentena y del
   cliente offline en la fase offline. Se prueban denegaciones por hostname e IP
   desde writers y el cliente externo simulado; la sesión persistente del writer
   también debe fallar por conectividad.
5. Se validan resultados de probe estrictos: errores de autenticación,
   configuración, programación o de Mongo no cuentan como denegación de red.

La integración real **no acepta ni invoca un censo limpio** como parte de 6.9.1.
Un test unitario separado conserva el caso de conexiones residuales y exige que
`inspect_connections()` falle cerrado, mostrando IPs observadas, permitidas y
rechazadas. No se cierran clientes para forzar un censo vacío ni se ignoran IPs.

## Pendiente de 6.9.2

El plan `PLAN_DESARROLLO_ETAPA_6.md` asigna a 6.9.2 el drenaje y cierre de
clientes/escritores, reinicio y recuperación de MongoDB en la red offline y
readiness posterior. La aceptación de un censo sin conexiones inesperadas solo
corresponde después de esas fases. `currentOp` es evidencia auxiliar, no una
prueba independiente de aislamiento de red ni de drenaje.

El adaptador no implementa drenaje ni recuperación de MongoDB. Un censo con IPs
residuales sigue siendo fallo; hasta que 6.9.2 demuestre sus precondiciones, no
hay evidencia de censo limpio ni autorización de mutación. `safe_to_mutate` no
se emite.

## Límites

El fixture valida Docker Desktop/Linux containers; no demuestra firewall del
host, clientes físicos/NAT, túneles, Docker socket privilegiado, schedulers
externos ni que el inventario de writers represente una instalación real. El
cliente externo simula solo otra red Docker aislada. No autoriza reconciliación,
backup ni acciones destructivas.
