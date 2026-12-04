# Registro de exposición accidental de credenciales

**Estado:** la ruta de despliegue limpio genera credenciales nuevas e independientes. Sigue pendiente determinar y revocar/rotar las credenciales históricas que podrían ser compartidas; no se modificaron credenciales de propietario desconocido.

Durante A27 se identificó exposición accidental de credenciales procedentes de una configuración original. Este registro no reproduce valores, nombres sensibles, URI, hashes de secretos ni rutas privadas. Las credenciales generadas para el laboratorio A27 eran aleatorias y aisladas, y no se publican. Esto no acredita que todas las credenciales originales expuestas hayan sido rotadas.

## Verificación de alcance y despliegue limpio (4 de diciembre de 2026)

- La validación limpia partió de clones de `integration/stage6-final`. `uv run --locked python -m scripts.local_setup init` crea un `.env` nuevo con contraseñas Mongo aleatorias, identificador Compose aleatorio, TLS/CA privados y rechaza sobrescribir un `.env` existente. El paso `consul-setup` aprovisiona tokens ACL de runtime propios para ese Consul nuevo. El despliegue/smoke aislado ya verificado consumió esa configuración. Por lo tanto, profesores pueden generar sus propias credenciales desde cero siguiendo [Clonar e instalar desde cero](../README.md#clonar-e-instalar-desde-cero); no requieren ni deben copiar credenciales históricas. No se repitió el despliegue ni el smoke para esta actualización.
- Se compararon localmente, sin mostrar ni guardar valores, las entradas sensibles de la configuración recién generada con las del Compose preservado. Las cuatro coincidencias de texto estaban en campos Stage 6 marcados como placeholders; no hubo coincidencias de secretos activos generados. Ese resultado no se usa para afirmar exclusividad de las credenciales históricas.
- El Compose preservado `stage7b1-20261204` continúa activo y su servicio MongoDB recibe dos valores de configuración sensibles del entorno local histórico. La comparación local se limitó a comprobar coincidencias; los valores no se mostraron ni se registraron. Que ese consumidor esté en un Compose local no demuestra que las credenciales no se hayan compartido ni identifica todos sus consumidores. No se intentó autenticación, rotación ni revocación y no se alteraron servicios, secretos, redes o volúmenes.
- **Acción concreta requerida de Mauricio (propietario de la configuración histórica):** identificar privadamente la fuente y todos los consumidores de las dos credenciales usadas por ese MongoDB, y confirmar si son exclusivas del laboratorio local. Si confirma exclusividad, autorizar y ejecutar su revocación/rotación en la base local y actualizar su configuración. Si alguno es compartido o externo, el propietario de ese servicio debe rotarlo en su fuente y actualizar a sus consumidores. En ambos casos, aportar fecha, alcance y evidencia sanitizada de que el valor anterior falla y el reemplazo funciona. No publicar valores, hashes ni URI; no reutilizar el stack preservado para comprobar credenciales históricas.

## Acciones obligatorias antes de aprobar merge o reutilizar credenciales

1. Completar la identificación de propietario/consumidores y la decisión de alcance descrita arriba.
2. El propietario correspondiente debe revocar/rotar la credencial en su fuente, actualizar consumidores por canal seguro y verificar el rechazo de la credencial anterior.
3. Registrar fecha, responsable, sistemas y resultado, sin valores secretos.
4. Revisar historial y distribución externa con el procedimiento de respuesta a incidentes aplicable. Borrar un archivo no elimina una exposición histórica.

No se ejecuta una rotación automática desde esta documentación: la operación puede interrumpir servicios y corresponde a propietarios autorizados. Hasta adjuntar evidencia no sensible de su conclusión, este punto sigue siendo un gate pendiente.
