# Ensayo de reinicio del worker

Desde la raíz de VampaMax, ejecuta el ensayo con Bash, Python 3 y Docker Compose con el motor Linux activo.

```sh
bash tools/check_worker_restart.sh
```

El ensayo aplica las migraciones en PostgreSQL 18 y encola un trabajo para una empresa ficticia. Toma un bloqueo de fila antes de arrancar el worker. Envía `SIGKILL` al contenedor del ensayo cuando PostgreSQL confirma que el trabajo está en `doing` y que la escritura del resultado está esperando el bloqueo. Comprueba la salida `137`, espera a que PostgreSQL detecte la desconexión y verifica que el resultado sigue vacío. Entonces libera el bloqueo y arranca el mismo contenedor sobre la misma base. La recuperación por heartbeat debe llevar la misma fila de cola a `succeeded`, con un evento de reintento y un único resultado persistido.

La salida muestra el ID de aplicación, el ID de la fila de Procrastinate, el ID del worker registrado, el estado de la cola y el número de resultados antes de interrumpir el proceso, después de la señal y al completar la recuperación. `VAMPAMAX_SMOKE_TIMEOUT_SECONDS` ajusta la espera de cada comprobación y vale 45 segundos por defecto. Si se agota la espera, el ensayo sale con código distinto de cero e imprime el último estado observado y los logs recientes del worker. El ensayo usa un heartbeat de 2 segundos, una caducidad de 8 segundos y una comprobación cada 2 segundos, configurados en [compose.stage2-smoke.yaml](../../compose.stage2-smoke.yaml).

## Recursos del ensayo

Cada ejecución imprime un proyecto nuevo `vampamax-stage213-<id>` y sus volúmenes `postgres_data` y `postgres_socket`. Los contenedores se comunican mediante un socket Unix compartido. El script genera los secretos ficticios en un directorio temporal y retira los recursos del proyecto al salir.

Si necesitas inspeccionar una ejecución activa o interrumpida, copia el nombre exacto del proyecto que imprimió el ensayo y úsalo para filtrar por etiqueta.

```sh
project='vampamax-stage213-<id>'
docker ps -a --filter "label=com.docker.compose.project=$project"
docker volume ls --filter "label=com.docker.compose.project=$project"
```
