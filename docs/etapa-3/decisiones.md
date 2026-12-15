# Etapa 3 · Instalación aislada y decisiones

Registro de 3.1 del 2026-11-30 en Europe/Paris. El entorno queda activo para los pasos de etapa 3. La configuración persiste después de reiniciar los servicios, según el recorrido por HTTP. El recorrido visual de 2.15 quedó conforme en una segunda instalación aislada con Chrome local y Playwright. [Aceptación de etapa 2](../etapa-2/aceptacion.md#recorrido-visual-en-chrome-local) · Paso 3.1

## Entorno

| Recurso | Valor observado |
|---|---|
| Proyecto Compose | `vampamax-stage31-20261130-zpb86r9`, contexto `desktop-linux`, motor Docker `29.8.1`, Compose `v5.5.1`. |
| Web | `http://127.0.0.1:53947/companies/`. El puerto `53947` se eligió con un bind temporal en loopback y se comprobó contra las publicaciones Docker existentes. |
| Base de datos | PostgreSQL `18.7 (Debian 18.7-1.pgdg13+5)`, base y rol `vampamax`. Mapa de publicaciones de `db` igual a `{}`. |
| Volumen | Nuevo `vampamax-stage31-20261130-zpb86r9_postgres_data` en `/var/lib/postgresql`. Antes de migrar, `public` carecía de tablas. El identificador del clúster fue `7713925795942330412` antes y después del reinicio. |
| Red | `vampamax-stage31-20261130-zpb86r9_default`, subred `10.242.1.0/24` en `compose-network.yaml` fuera del árbol. Docker agotó los rangos automáticos. Se eligió la subred tras comparar las redes Docker y las rutas IPv4 locales. |
| Secretos de prueba | En `VAMPAMAX_SECRETS_DIR`, archivos `django_secret_key`, `postgres_password` y `credentials_master_key` con formato Fernet para la clave maestra. Directorio `0700`, archivos `0444`, según el README. La cuenta `owner-stage31` y el token son ficticios. La contraseña local está en el archivo `owner-password` del directorio de prueba, con permiso `0600`. |
| Stack observado en `web` | Python `3.14.10`, Django `5.2.19` LTS, Psycopg y Psycopg Binary `3.3.9`, Procrastinate `3.12.0`, Gunicorn `27.0.1`, cryptography `50.0.2` y uv `0.13.10`. |

Desde la raíz de VampaMax, estas variables vuelven a seleccionar la instalación de 3.1.

```sh
export COMPOSE_PROJECT_NAME=vampamax-stage31-20261130-zpb86r9
export VAMPAMAX_WEB_PORT=53947
export VAMPAMAX_SECRETS_DIR=/private/tmp/vampamax-stage31-zp_b86r9/secrets
export COMPOSE_FILE="$PWD/compose.yaml:/private/tmp/vampamax-stage31-zp_b86r9/compose-network.yaml"
export COMPOSE_ENV_FILES=/dev/null
unset VAMPAMAX_WORKER_HEARTBEAT_SECONDS VAMPAMAX_WORKER_STALLED_SECONDS VAMPAMAX_JOB_RECOVERY_INTERVAL_SECONDS

docker compose ps
docker compose port web 8000
```

El override fija `networks.default.ipam.config` con `subnet: 10.242.1.0/24`. Los tres ajustes del worker usan los valores de Compose de 10, 30 y 60 segundos. Para reusar el volumen guarda el directorio externo junto con la instalación, ya que contiene la contraseña de PostgreSQL y la misma clave Fernet. Para crear otra instalación limpia, elige un nombre, un puerto y un directorio nuevos y genera allí los archivos como indica el README. Si se necesita un override nuevo, comprueba las subredes y rutas en ese momento. [README](../../README.md#instalar-y-abrir-la-web) · [Guía de red](../etapa-2/instalacion-local.md#rangos-de-red-agotados-en-docker)

## Resultado por comprobación

| Comprobación | Resultado | Evidencia |
|---|---|---|
| Cierre de etapa 1 | Conforme | `python3 -B tools/check_stage1.py --close` devolvió `0` y escribió «Etapa 1 cerrada. Primer conector aprobado · grayhatwarfare». El registro previo acredita una lectura de metadatos de una muestra pública de NOAA con Premium. En 3.1 se comprobó solo la evidencia local. [Cierre de etapa 1](../etapa-1/decisiones.md#grayhatwarfare-noaa-20261129) |
| Instalación limpia | Conforme | `docker compose up -d --wait --wait-timeout 60 db` dejó PostgreSQL saludable. `SHOW server_version` confirmó la versión y `to_regclass('public.django_migrations') IS NULL` devolvió `t`. Se construyeron `web` y `worker` con los archivos fijados y `python manage.py migrate --noinput` aplicó las migraciones en un contenedor web de una sola ejecución. |
| Cuenta e identidad Compose | Conforme | `python manage.py bootstrap_owner`, en un contenedor web con terminal interactivo, imprimió `Owner account created.` Tras `up -d --wait web worker`, `docker compose ps` mostró `db`, `web` y `worker` con el prefijo del proyecto. Las etiquetas de los tres contenedores confirmaron el mismo proyecto. |
| Configuración inicial | Conforme por HTTP | Formularios con cookies y CSRF desde la web en loopback. Una sesión autenticada partió del listado vacío y creó **Bruma Nácar** (`/companies/1/`) con `bruma-nacar.example`. Guardó **12 hours**, **Europe/Paris**, **GrayHatWarfare**, la consulta literal habilitada `"Bruma Nácar" bruma-nacar.example` y el token ficticio. La credencial figuró como **Configured**, con el campo vacío. |
| Reinicio | Conforme | `docker compose restart db web worker` y `docker compose up -d --wait --wait-timeout 60 db web worker` terminaron correctamente. `docker compose ps` mostró los tres servicios activos y `db` saludable. `docker inspect` confirmó nuevas horas de arranque y los mismos IDs de contenedor. El volumen y el identificador de PostgreSQL coincidieron con los anteriores al reinicio. `procrastinate_workers` mostró un worker con heartbeat en los últimos 30 segundos. |
| Persistencia | Conforme por HTTP | Tras cerrar sesión, reiniciar y autenticarse con un almacén de cookies nuevo, la ficha, las fuentes y las consultas devolvieron `200` con la misma configuración. GrayHatWarfare seguía mostrando **Configured** con el campo del token vacío. Las respuestas HTML omitieron el valor de la credencial. |
| Navegador | Conforme en Chrome local | El propietario vio **Sign in to VampaMax** en 3.1 y Codex devolvió `The browser access host is unavailable` al intentar controlar la pestaña. El recorrido completo en `vampamax-stage215-visual-d4740934` verificó desde el listado vacío hasta la persistencia tras reiniciar, con un perfil temporal de Chrome y datos ficticios. [Recorrido visual](../etapa-2/aceptacion.md#recorrido-visual-en-chrome-local) |

Las comprobaciones de rollback, recuperación de un trabajo interrumpido y el estado de CI constan en el registro de etapa 2. [Resultado por criterio de etapa 2](../etapa-2/aceptacion.md#resultado-por-criterio)

## Decisiones pendientes

El propietario debe confirmar estas decisiones. El árbol actual usa sesión Django y publicación en loopback. Las relaciones de empresa, dominios, fuentes, consultas, credenciales y trabajos emplean `PROTECT` donde dependen de la configuración. El plan documenta conservar referencias y procedencias durante el seguimiento y limpiar los archivos descargados y el texto extraído. El plazo del historial y su destino al borrar una empresa siguen abiertos. [Decisiones de base](../etapa-2/decisiones.md#decisiones-de-la-base) · [Modelos de configuración](../../companies/models.py) · [Modelo de trabajo](../../jobs/models.py) · [Retención](../../LINEAMIENTOS_Y_PLAN.md#28-retención)

| Decisión | Qué falta definir | Paso afectado |
|---|---|---|
| Suficiencia del acceso local | Si el inventario privado se acepta en el equipo que ejecuta Compose o requiere otro dispositivo. Para ese caso quedan por elegir dispositivo y ruta privada autenticada. | **2.15** para el alcance de aceptación de la base. **3.14 y 3.15** para el acceso a las vistas y acciones del inventario. **3.17** para el recorrido en el dispositivo acordado. |
| Borrado de empresas e historial de búsquedas | Si se archiva o se borra definitivamente. Qué ejecuciones, consultas originales y efectivas, estados, fechas y avances se conservan o anonimizan, durante cuánto tiempo y con qué identificadores. | **3.3**, `0001_search_runs.py`. La decisión condiciona el vínculo de ejecución a `CompanySource`, la posible referencia a `CompanyQuery` frente a su copia histórica y el comportamiento de borrado de ambas relaciones. `PROTECT` describe la protección actual de la configuración y es la referencia provisional de 3.3. |
| Retención de recursos, observaciones y procedencias | Qué referencias, fechas, evidencia de atribución y origen se purgan o conservan, con qué plazos y si la procedencia retenida debe mantenerse asociada a una investigación o anonimizarse. | **3.4**, `0002_inventory.py`. Define la dependencia de las observaciones respecto de la consulta de ejecución y de la procedencia respecto de la observación. Si deben sobrevivir a la ejecución o empresa, se debe decidir cómo preservar su contexto sin vincularlas a identificadores que deban borrarse. |
| Copias tras un borrado | Cuánto tiempo pueden contener historial borrado y cómo aplicar ese borrado al restaurar sin reactivar ejecuciones ni avisos. | **3.3 o 3.4** si hay que persistir identificadores o marcas de borrado en el esquema. **Etapa 9**, prueba de restauración A22. |
| Evidencia de atribución y alias | Qué evidencia permite declarar un origen o alias confirmado, y quién lo valida. | **3.8** si se incorpora validación de alias. **Etapa 5** antes de usar origen confirmado para autorizar descargas. [Caso A01](../etapa-0/casos-inventario.md#a01--atribución-de-referencias-de-terceros-y-homónimos) |
| Alcance de la lectura real | Resuelto para las dos ejecuciones de 3.17. El propietario confirmó cuenta, automatización, muestra, operación, llamadas y gasto. | **3.17** incluye una reanudación autorizada tras la respuesta restringida. [Alcance autorizado](aceptacion.md#autorización-de-317) |

## Cierre de la etapa 3 · 2026-12-05

Las dos búsquedas iniciadas por el propietario en el navegador completaron el inventario de la muestra NOAA. La ejecución 1 requirió una lectura diagnóstica separada y una reanudación autorizada con el hostname exacto del bucket. La ejecución 2 completó la búsqueda en un intento. El listado y el historial autenticados muestran un único recurso y dos observaciones correspondientes a ejecuciones distintas. El propietario confirmó en su navegador las dos entradas del detalle. Con esta comprobación, la etapa 3 queda aprobada y cerrada para la muestra NOAA. El worker quedó con lectura real desactivada. [Resultado y balance del recorrido](aceptacion.md#resultado-final-del-inventario)
