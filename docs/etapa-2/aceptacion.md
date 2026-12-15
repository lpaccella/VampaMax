# Etapa 2 · Aceptación en una instalación limpia

Registro actualizado el 2026-11-30 en Europe/Paris. El cierre previo y las comprobaciones técnicas son conformes. El paso 3.1 reprodujo la persistencia por HTTP. El recorrido visual de 2.15 quedó conforme en una instalación limpia con Chrome local y Playwright. La ejecución en CI sigue pendiente. [Criterio del roadmap](../../LINEAMIENTOS_Y_PLAN.md#6-roadmap-de-desarrollo) · [Instalación de 3.1](../etapa-3/decisiones.md) · [Recorrido visual](#recorrido-visual-en-chrome-local)

## Instalación utilizada

| Recurso | Valor observado |
|---|---|
| Proyecto Compose | `vampamax-stage2-aceptacion` en Docker Desktop (`desktop-linux`, motor 29.8.1, Compose v5.5.1) |
| Web | `http://127.0.0.1:52070/companies/`. `docker compose port web 8000` devolvió `127.0.0.1:52070`. |
| PostgreSQL | `18.7 (Debian 18.7-1.pgdg13+5)`. El mapa de puertos publicados de `db` era `{}`. |
| Volumen | Nuevo `vampamax-stage2-aceptacion_postgres_data`, montado en `/var/lib/postgresql`. Se comprobó la ausencia de `public.django_migrations` antes de migrar. |
| Red | `vampamax-stage2-aceptacion_default`, subred `10.242.15.0/24` en un override fuera del repositorio. La red automática falló por agotamiento de rangos. Se revisaron las redes Docker y las rutas IPv4 del equipo antes de elegir la subred. |
| Secretos | Archivos de prueba en un directorio externo privado. La cuenta y el token del recorrido fueron ficticios. |
| Stack observado en `web` | Python `3.14.10`, Django `5.2.19` LTS con plantillas, Psycopg y Psycopg Binary `3.3.9`, Procrastinate `3.12.0`, Gunicorn `27.0.1`, uv `0.13.10`, cryptography `50.0.2`. |

Antes de iniciar, el nombre de proyecto carecía de contenedores, redes y volúmenes. El primer `up` creó el volumen e informó un error al crear la red. Con el override de red se inició PostgreSQL por primera vez en ese volumen. La consulta de esquema vacío devolvió `t` antes de `migrate`.

## Resultado por criterio

| Paso | Resultado | Evidencia |
|---|---|---|
| Cierre de etapas 0 y 1 | Conforme | `python3 -B tools/check_stage1.py --close` devolvió `0` y confirmó `grayhatwarfare` como primer conector. [Decisiones de cierre](../etapa-1/decisiones.md) |
| 2.2–2.3, instalación limpia | Conforme | Las imágenes se construyeron con el lock existente. PostgreSQL aceptó conexiones, el esquema estaba vacío y `migrate --noinput` aplicó las migraciones. `db`, `web` y `worker` quedaron en ejecución. |
| 2.4, cuenta y sesión | Conforme por HTTP | `bootstrap_owner` devolvió `Owner account created.`. `/companies/` redirigió a login sin sesión. El formulario con CSRF inició sesión y abrió el listado. `POST` de salida devolvió `302` al login y la ruta protegida volvió a exigir sesión. |
| 2.5, empresa y dominio | Conforme por HTTP | El formulario creó **Bruma Nácar** con **bruma-nacar.example**. El listado enlazó la ficha `/companies/1/` y la ficha mostró el dominio. |
| 2.6–2.9, configuración | Conforme por HTTP | Se guardaron **12 hours**, **Europe/Paris**, la fuente **GrayHatWarfare** y la consulta literal habilitada `"Bruma Nácar" bruma-nacar.example`. La credencial de la fuente pasó de **Not configured** a **Configured**. El campo quedó vacío y el token ficticio no apareció en el HTML recuperado. |
| 2.10–2.12, suite, rollback y recuperación | Conforme | Los 62 tests Django pasaron sobre PostgreSQL 18.7. `EnqueueTests` usa una segunda conexión para observar las filas de `jobs_job` y `procrastinate_jobs`. Comprueba que ambas se hacen visibles tras el commit, que un error después del encolado revierte ambas y que el rechazo del encolado tampoco deja una fila de aplicación. [Pruebas de encolado](../../jobs/test_enqueue.py) · [Pruebas de recuperación](../../jobs/test_recovery.py) |
| 2.13, caída del worker | Conforme | El ensayo aislado `vampamax-stage213-680fb209a0c1` interrumpió el worker `1` con `SIGKILL` mientras el trabajo `1`, fila de cola `1`, estaba en `doing` y bloqueado. Salió con `137` y todavía había cero resultados. Tras el arranque, el worker `2` llevó esa misma fila a `succeeded`, con un evento de reintento y exactamente un resultado. [Ensayo](../../tools/check_worker_restart.sh) |
| 2.14, comprobación local | Conforme | `bash tools/check_stage2.sh` devolvió `0`. Pasaron `uv lock --check`, `migrate`, `makemigrations --check --dry-run`, 44 tests de etapa 1, 62 tests Django y el ensayo de caída. [Comando común](../../tools/check_stage2.sh) |
| 2.14, CI | Pendiente | La plataforma y el repositorio siguen sin confirmarse. El árbol local carece de repositorio Git y la evidencia de 2.14 es local. [Decisión de CI](decisiones.md#decisiones-de-la-base) |
| 2.15, reinicio y persistencia | Conforme por HTTP | `restart db web worker` cambió la hora de arranque de los tres contenedores y conservó sus IDs, el volumen nombrado y el identificador de clúster PostgreSQL `7713766259000365099`. Una sesión HTTP nueva volvió a mostrar el dominio, el horario, la fuente, la consulta y la credencial **Configured**. |
| 2.15, navegador | Conforme en la repetición | En este primer intento, la herramienta de navegador devolvió `The browser access host is unavailable`. El recorrido se completó después con Chrome local y Playwright. [Recorrido visual](#recorrido-visual-en-chrome-local) |

## Comandos ejecutados

Desde la raíz se ejecutaron las verificaciones documentales y técnicas.

```sh
python3 -B tools/check_stage1.py --close
bash tools/check_stage2.sh
```

La comprobación inicial consultó `docker ps -aq`, `docker volume ls -q` y `docker network ls -q` con el filtro `label=com.docker.compose.project=vampamax-stage2-aceptacion`. Se eligió el puerto mediante un bind temporal de Python a `127.0.0.1:0`. `mktemp -d` creó el directorio externo y se generaron los tres archivos con el formato de la guía de instalación. Después del primer `up`, se compararon las subredes de `docker network inspect` y las rutas de `netstat -rn -f inet`. [Guía de instalación](../../README.md) · [Override de red](instalacion-local.md#rangos-de-red-agotados-en-docker)

La ejecución conservó estas variables y este override para poder volver al mismo volumen. El archivo `compose-network.yaml` establece `networks.default.ipam.config` con `subnet: 10.242.15.0/24`.

```sh
export VAMPAMAX_WEB_PORT=52070
export VAMPAMAX_SECRETS_DIR=/private/tmp/vampamax-stage2-aceptacion.khrLQ2xq
export COMPOSE_FILE="$PWD/compose.yaml:$VAMPAMAX_SECRETS_DIR/compose-network.yaml"
export COMPOSE_ENV_FILES=/dev/null

docker compose -p vampamax-stage2-aceptacion up -d --wait --wait-timeout 60 db
docker compose -p vampamax-stage2-aceptacion exec -T db psql -X -U vampamax -d vampamax -Atc 'SHOW server_version'
docker compose -p vampamax-stage2-aceptacion exec -T db psql -X -U vampamax -d vampamax -Atc "SELECT to_regclass('public.django_migrations') IS NULL AS fresh_database"
docker compose -p vampamax-stage2-aceptacion build web worker
docker compose -p vampamax-stage2-aceptacion run --rm --no-deps -T web python manage.py migrate --noinput
docker compose -p vampamax-stage2-aceptacion run --rm --no-deps web python manage.py bootstrap_owner
docker compose -p vampamax-stage2-aceptacion up -d --wait web worker
docker compose -p vampamax-stage2-aceptacion port web 8000
docker inspect --format '{{json .HostConfig.PortBindings}}' "$(docker compose -p vampamax-stage2-aceptacion ps -q db)"
```

El recorrido usó `python3 -Bu -` con `urllib` y un almacén de cookies por sesión. Cada `POST` usó el campo CSRF leído del formulario correspondiente.

| Solicitud local | Resultado observado |
|---|---|
| `GET /companies/` sin sesión | `302` a `/accounts/login/?next=/companies/`. |
| `GET` y `POST /accounts/login/?next=/companies/` | Formulario `200`, `POST` con `302` y listado autenticado `200`. |
| `POST /companies/new/` | `302` a `/companies/1/`. |
| `POST /companies/1/schedule/` y `POST /companies/1/sources/` | Ambos `302` a la ficha. |
| `POST /companies/1/queries/` y `POST /companies/1/sources/` con `action=save_credential` | Ambos `302` a sus páginas. La página de fuentes devolvió `200` con **Configured** para GrayHatWarfare. |
| `GET /accounts/logout/`, luego `POST /accounts/logout/` desde `/` | `GET` devolvió `405`. El token CSRF para salir se leyó del formulario de **Sign out** en `/`. El `POST` devolvió `302` a `/accounts/login/` y el listado volvió a requerir autenticación. |
| Después del reinicio, nueva sesión y `GET` de ficha, fuentes y consultas | Login correcto y `200` en las tres páginas. Persistieron los valores y el indicador de credencial guardada. |

Comandos de reinicio, identidad y comprobación del stack. La consulta de identificador y la inspección de contenedores y montajes se hicieron antes y después del reinicio.

```sh
docker compose -p vampamax-stage2-aceptacion restart db web worker
docker compose -p vampamax-stage2-aceptacion up -d --wait --wait-timeout 60 db web worker
docker compose -p vampamax-stage2-aceptacion exec -T db psql -X -U vampamax -d vampamax -Atc 'SELECT system_identifier FROM pg_control_system()'
docker compose -p vampamax-stage2-aceptacion exec -T web uv --version
docker compose -p vampamax-stage2-aceptacion exec -T web python -c 'from importlib.metadata import version; import sys; print(sys.version.split()[0]); print({p: version(p) for p in ("django", "psycopg", "psycopg-binary", "procrastinate", "gunicorn", "cryptography")})'
docker compose -p vampamax-stage2-aceptacion ps
```

La instalación de aceptación quedó en ejecución en loopback, con su volumen y sus secretos de prueba.

## Repetición de 2.15 durante 3.1

Se usó `vampamax-stage31-20261130-zpb86r9` en `127.0.0.1:53947` con volumen nuevo, PostgreSQL 18.7 y secretos de prueba propios fuera del repositorio. El cierre de etapa 1 devolvió `0`. La instalación limpia aplicó las migraciones del README y `bootstrap_owner` creó la cuenta ficticia con la entrada de contraseña oculta. [Configuración y comprobaciones de 3.1](../etapa-3/decisiones.md)

| Criterio de 2.15 | Resultado en 3.1 |
|---|---|
| Acceso privado | Conforme por HTTP. `GET /companies/` sin sesión redirigió al login. El formulario con CSRF abrió el listado vacío. **Sign out**, enviado por `POST`, volvió a exigir autenticación. |
| Escritura | Conforme por HTTP. Los formularios guardaron **Bruma Nácar**, `bruma-nacar.example`, **12 hours**, **Europe/Paris**, **GrayHatWarfare**, la consulta literal habilitada `"Bruma Nácar" bruma-nacar.example` y el token ficticio. El estado de la credencial pasó de **Not configured** a **Configured**. |
| Reinicio y persistencia | Conforme por HTTP. `docker compose restart db web worker` y `docker compose up -d --wait --wait-timeout 60 db web worker` terminaron correctamente. Los tres servicios cambiaron su hora de arranque y conservaron sus IDs. El volumen y el clúster PostgreSQL se conservaron. Una sesión nueva recuperó la ficha, fuentes y consultas por HTTP `200`, con los mismos valores y **Configured**. El campo de token estaba vacío y las respuestas omitieron su valor. |
| Navegador | El propietario vio **Sign in to VampaMax** al abrir `http://127.0.0.1:53947/companies/`. Codex devolvió `The browser access host is unavailable` al intentar acceder a la pestaña. El recorrido posterior usó un proyecto Compose nuevo. [Recorrido visual](#recorrido-visual-en-chrome-local) |

## Recorrido visual en Chrome local

Playwright `1.57.0` ejecutó los clics en Google Chrome `158.0.8127.37` local, sin ventana y con un perfil temporal. Se limitó la navegación al origen de la prueba. Las capturas de Chrome se revisaron después de la ejecución.

| Comprobación | Resultado |
|---|---|
| Instalación limpia | `vampamax-stage215-visual-d4740934`, web en `127.0.0.1:54957` y red con subred `10.242.2.0/24`. PostgreSQL `18.7 (Debian 18.7-1.pgdg13+5)` arrancó en un volumen propio vacío. Se aplicaron las migraciones y `bootstrap_owner` creó `owner-visual`. |
| Inicio de sesión y empresa | `/companies/` redirigió a **Sign in**. Tras pulsarlo apareció el listado vacío. **New company** y **Create company** guardaron **Bruma Nácar** con `bruma-nacar.example`. |
| Configuración | **Save schedule**, **Save sources** y **Save query** guardaron **12 hours**, **Europe/Paris**, **GrayHatWarfare** y la consulta literal habilitada `"Bruma Nácar" bruma-nacar.example`. Tras **Save credential**, la fuente pasó de **Not configured** a **Configured** con el campo **New token** vacío. |
| Reinicio | Se pulsó **Sign out** desde **Home** y se cerró el primer contexto de Chrome. `docker compose restart db web worker` y `docker compose up -d --wait --wait-timeout 60 db web worker` terminaron correctamente. `docker compose ps` mostró los tres servicios activos. Los contenedores cambiaron su hora de arranque y conservaron sus IDs, el volumen `vampamax-stage215-visual-d4740934_postgres_data` y el clúster PostgreSQL `7713953928797061163`. |
| Sesión nueva | Un contexto de Chrome sin cookies volvió a **Sign in** y abrió la ficha, el horario, las consultas y las fuentes. Se observaron los mismos valores y el estado **Configured**, con el campo vacío y el valor del token ausente del HTML. **Sign out** devolvió el flujo al formulario de acceso. |

El entorno visual se detuvo tras la prueba y conserva su volumen. La instalación de 3.1 sigue activa en `127.0.0.1:53947`. Los archivos de configuración, el registro de la ejecución y las capturas de inicio de sesión, ficha, consultas y fuentes se guardaron en `/private/tmp/vampamax-visual-i0lcs6b2`, fuera del repositorio.

El propietario aún debe confirmar si el acceso desde el mismo equipo basta para el inventario. [Decisión de acceso privado](../etapa-3/decisiones.md#decisiones-pendientes)
