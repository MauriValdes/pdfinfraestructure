# Adaptador de aislamiento MongoDB — 6.9.1.b

`scripts/mongo_network_isolation.py` proporciona operaciones verificables de
aislamiento efectivo para un proyecto Docker Compose identificado
explícitamente. Sigue la división del plan `PLAN_DESARROLLO_ETAPA_6.md`: 6.9.1
prueba la exclusión efectiva de writers; 6.9.2 es responsable del drenaje,
recuperación y observación posterior.

## Responsabilidad de 6.9.1.b

El adaptador:

- valida identidad del proyecto, servicios/contendedores, redes y volumen
  objetivo; rechaza inventarios ambiguos, miembros inesperados, puertos
  publicados, rutas alternativas y allowlists efectivas distintas de las
  declaradas;
- deshabilita restart policies de los writers identificados y verifica la
  configuración efectiva;
- aplica cuarentena de writers y transición unidireccional hacia la red offline
  exclusiva; ante timeout, cancelación o resultado ambiguo no intenta restaurar
  conectividad;
- ejecuta probes positivos y negativos por hostname e IP directa, incluyendo
  sesión persistente del writer, cliente externo declarado y el controlador
  durante la fase en que está permitido;
- devuelve evidencia tipada no simulada por operación. Los resultados no
  incluyen `safe_to_mutate` ni crean una autorización.

Los probes negativos solo pasan con errores de conectividad reconocidos.
Autenticación, configuración, errores Mongo inesperados, resultados incompletos
o errores de Docker fallan cerrados.

## Frontera de 6.9.2

Este adaptador no drena clientes, no detiene ordenadamente todos los writers,
no reinicia ni recupera MongoDB y no verifica readiness tras recuperación. La
operación `inspect_connections()` mantiene una allowlist estricta y rechaza
cualquier IP residual que no pertenezca al cliente offline o loopback. No
ignora monitores `hello`, no normaliza IPs residuales como permitidas y no
considera un censo vacío como prueba de aislamiento de red.

Por tanto:

| Evidencia | Etapa | Estado |
|---|---|---|
| Identidad, configuración efectiva de redes/volumen/puertos, restart policies | 6.9.1.b | Implementado y probado |
| Rutas writer bloqueadas, sesión persistente y probes hostname/IP positivas/negativas | 6.9.1.b | Implementado y validado en el fixture desechable |
| Drenaje/cierre de writers y sesiones residuales | 6.9.2 | Pendiente; no se simula en 6.9.1.b |
| Reinicio, recuperación y readiness Mongo en la red offline | 6.9.2 | Pendiente; no se implementa aquí |
| Aceptación de censo posterior al drenaje y recuperación | 6.9.2 | Pendiente; el censo residual sigue fallando cerrado |
| `safe_to_mutate` o ventana exclusiva | Fuera de esta unidad | No se emite ni habilita |

`currentOp` solo sirve como evidencia auxiliar del censo, no como prueba
independiente de conectividad ni como sustituto de drenaje. El censo debe
ejecutarse y aceptarse únicamente después de que 6.9.2 haya completado y
verificado drenaje y recuperación. Ante conexiones residuales, el resultado
permanece fallido; nunca se obtiene un pase cerrando clientes artificialmente.

## Limitaciones de entorno

El fixture desechable cubre las redes y servicios declarados en Compose. No
demuestra por sí solo rutas del host, clientes externos no inventariados,
firewalls, túneles, schedulers externos ni topologías de producción. Su
evidencia no constituye una atestación criptográfica ni autorización para
operaciones destructivas.
