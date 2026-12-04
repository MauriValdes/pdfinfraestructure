# Registro de exposición accidental de credenciales

**Estado:** exposición reconocida; no hay evidencia disponible de rotación/revocación completa ni de comprobación de credenciales antiguas.

Durante A27 se identificó exposición accidental de credenciales procedentes de una configuración original. Este registro no reproduce valores, nombres sensibles, URI, hashes de secretos ni rutas privadas. Las credenciales generadas para el laboratorio A27 eran aleatorias y aisladas, y no se publican. Esto no acredita que todas las credenciales originales expuestas hayan sido rotadas.

## Verificación local de cierre (4 de diciembre de 2026)

- Se inspeccionaron en privado archivos `.env` del checkout temporal de infraestructura, de la copia local de infraestructura y de una carpeta de compatibilidad; solo se registraron tipos de archivo y presencia de configuración sensible. No se copiaron valores ni se incorporaron al repositorio.
- El Compose local `stage7b1-20261204` continúa activo. No se alteraron servicios, credenciales, redes ni volúmenes y no se hicieron intentos de autenticación con credenciales históricas. La presencia de un secreto local no demuestra que sea exclusivo del laboratorio; las copias de infraestructura incluyen configuración adicional y no se pudo acreditar qué consumidores siguen usándola.
- Por tanto, no se revocó ni rotó ninguna credencial de origen desconocido. No hay evidencia de revocación ni de que la credencial anterior haya dejado de autenticar; el gate sigue abierto.
- **Acción requerida de Mauricio / propietario de cada sistema:** confirmar fuera de Git el origen, propietario y consumidores de cada credencial histórica; para cada una que confirme como exclusiva de un entorno local desechable, autorizar una ventana de cambio, rotarla en su fuente, actualizar consumidores y verificar con evidencia sanitizada que la anterior falla y la nueva funciona. Para credenciales compartidas/externas, el propietario del servicio debe ejecutar esos mismos pasos y reportar fecha, alcance y resultado sin valores secretos. No reutilizar el stack activo para esa comprobación.

## Acciones obligatorias antes de aprobar merge o reutilizar credenciales

1. Los responsables de cada sistema deben identificar internamente credenciales afectadas sin copiarlas a Git, issues o evidencia pública.
2. Revocar y rotar las credenciales activas; usar identidades de mínimo privilegio.
3. Actualizar los entornos consumidores por canal seguro y validar sus servicios.
4. Comprobar que las credenciales antiguas ya no autentican.
5. Registrar fecha, responsable, sistemas y resultado de verificación, sin incluir valores secretos.
6. Revisar historial y distribución externa con el procedimiento de respuesta a incidentes aplicable. Borrar un archivo no elimina una exposición histórica.

No se ejecuta una rotación automática desde esta documentación: la operación puede interrumpir servicios y corresponde a propietarios autorizados. Hasta adjuntar evidencia no sensible de su conclusión, este punto sigue siendo un gate pendiente.
