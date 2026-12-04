# Registro de exposición accidental de credenciales

**Estado:** exposición reconocida; no hay evidencia disponible de rotación/revocación completa ni de comprobación de credenciales antiguas.

Durante A27 se identificó exposición accidental de credenciales procedentes de una configuración original. Este registro no reproduce valores, nombres sensibles, URI, hashes de secretos ni rutas privadas. Las credenciales generadas para el laboratorio A27 eran aleatorias y aisladas, y no se publican. Esto no acredita que todas las credenciales originales expuestas hayan sido rotadas.

## Acciones obligatorias antes de aprobar merge o reutilizar credenciales

1. Los responsables de cada sistema deben identificar internamente credenciales afectadas sin copiarlas a Git, issues o evidencia pública.
2. Revocar y rotar las credenciales activas; usar identidades de mínimo privilegio.
3. Actualizar los entornos consumidores por canal seguro y validar sus servicios.
4. Comprobar que las credenciales antiguas ya no autentican.
5. Registrar fecha, responsable, sistemas y resultado de verificación, sin incluir valores secretos.
6. Revisar historial y distribución externa con el procedimiento de respuesta a incidentes aplicable. Borrar un archivo no elimina una exposición histórica.

No se ejecuta una rotación automática desde esta documentación: la operación puede interrumpir servicios y corresponde a propietarios autorizados. Hasta adjuntar evidencia no sensible de su conclusión, este punto sigue siendo un gate pendiente.
