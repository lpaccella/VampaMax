# Instalación local de VampaMax

Ejecuta los comandos desde la raíz de VampaMax con Docker Compose y un motor Docker para contenedores Linux. Compose usa `vampamax` como nombre de proyecto, base de datos y rol de desarrollo. El proyecto determina los nombres de sus contenedores, red y volumen. Usa otro `COMPOSE_PROJECT_NAME` para aislar una prueba y un directorio de secretos propio para esa instalación.

Las imágenes están fijadas por etiqueta y digest. La web usa Python `3.14.10-slim-trixie`, uv `0.13.10` y las dependencias de `uv.lock`. La base usa PostgreSQL `18.7-trixie`. [Imagen de Python](https://hub.docker.com/_/python) · [uv en Docker](https://docs.astral.sh/uv/guides/integration/docker/) · [Imagen de PostgreSQL](https://hub.docker.com/_/postgres)

## Secretos y puerto

Prepara los secretos de desarrollo fuera del árbol del proyecto. El directorio tiene permisos `0700`. Los archivos tienen permisos `0444` para que el usuario sin privilegios del contenedor web pueda leerlos mediante el montaje de Compose. El generador conserva los archivos existentes. [Secretos de Compose](https://docs.docker.com/compose/how-tos/use-secrets/)

```sh
export VAMPAMAX_SECRETS_DIR="$HOME/.config/vampamax/secrets"
export VAMPAMAX_WEB_PORT=8000
install -d -m 700 "$VAMPAMAX_SECRETS_DIR"

python3 - <<'PY'
from base64 import urlsafe_b64encode
import os
import secrets
from pathlib import Path

os.umask(0o077)
directory = Path(os.environ["VAMPAMAX_SECRETS_DIR"])
secrets_by_name = {
    "django_secret_key": secrets.token_urlsafe(64),
    "postgres_password": secrets.token_urlsafe(64),
    "credentials_master_key": urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"),
}
for name, value in secrets_by_name.items():
    path = directory / name
    try:
        with path.open("x", encoding="utf-8") as secret_file:
            secret_file.write(value + "\n")
    except FileExistsError:
        continue
    path.chmod(0o444)
PY
```

`VAMPAMAX_WEB_PORT` cambia el puerto del equipo. La web se publica en `127.0.0.1` y el contenedor escucha en el puerto `8000`. PostgreSQL se alcanza como `db` dentro de la red de Compose. La web recibe los tres archivos en `/run/secrets/` y la base recibe el de PostgreSQL. Conserva la contraseña con el volumen, ya que la imagen la aplica al inicializar una base nueva. El acceso desde otros dispositivos requiere la decisión de acceso privado de 2.1. [Decisiones de arranque](decisiones.md)

### Clave maestra de credenciales

El script genera `credentials_master_key` como una clave Fernet local de prueba. En una instalación de pruebas usa un directorio nuevo y tokens ficticios. Si el archivo falta o es inválido, el cifrado y el descifrado fallan. En la página de fuentes, un fallo de cifrado conserva la credencial guardada y el campo en blanco también la conserva.

Respalda el archivo completo `credentials_master_key` importándolo como secreto de archivo en un almacén cifrado con acceso restringido, separado del volumen y de las copias de PostgreSQL. Conserva la misma clave mientras existan credenciales cifradas con ella. La ubicación operativa de la clave sigue pendiente de confirmación antes de introducir credenciales reales. [Decisiones de arranque](decisiones.md)

## Arranque y migraciones

Espera a que la base acepte conexiones TCP, comprueba su versión y aplica las migraciones en un contenedor web de una sola ejecución. Arranca Gunicorn después de que la migración termine correctamente. Repite la migración antes de arrancar una nueva versión de la aplicación.

```sh
docker compose up -d --wait db
docker compose exec -T db psql -U vampamax -d vampamax -Atc 'SHOW server_version'
docker compose run --rm web python manage.py migrate --noinput
docker compose up -d web
```

El volumen nombrado `postgres_data` se monta en `/var/lib/postgresql`. La imagen de PostgreSQL 18 guarda los datos en `/var/lib/postgresql/18/docker` dentro de ese volumen. `docker compose down` conserva el volumen. [Ruta de datos de la imagen oficial](https://hub.docker.com/_/postgres#pgdata)

## Comprobaciones

```sh
docker compose run --rm web python manage.py test vampamax.test_settings
docker compose run --rm web python manage.py test companies.test_credentials
docker compose ps
docker compose port web 8000
docker inspect --format '{{json .HostConfig.PortBindings}}' "$(docker compose ps -q db)"
curl -sS --retry 5 --retry-all-errors -o /dev/null -w 'HTTP %{http_code}\n' "http://127.0.0.1:${VAMPAMAX_WEB_PORT:-8000}/"
```

La respuesta de la consulta de versión empieza por `18.7`. `docker compose port` debe mostrar el puerto configurado en `127.0.0.1` y el contenedor `db` debe tener un mapa vacío de publicaciones. En el esqueleto de 2.3, `HTTP 404` en `/` confirma que Gunicorn alcanza Django mientras el proyecto aún carece de rutas web.

## Rangos de red agotados en Docker

Si Docker devuelve `all predefined address pools have been fully subnetted`, elige una subred privada libre tras comprobar las subredes de Docker y las rutas del equipo. La prueba de 2.3 usó `10.242.0.0/24`, comprobada en ese momento. En Linux consulta las rutas con `ip -4 route`. En macOS usa `netstat -rn -f inet`.

```sh
docker network ls -q | xargs docker network inspect --format '{{range .IPAM.Config}}{{println .Subnet}}{{end}}'
```

Guarda este archivo como `compose-network.yaml` fuera del repositorio con la subred verificada.

```yaml
networks:
  default:
    ipam:
      config:
        - subnet: 10.242.0.0/24
```

Incluye el archivo junto con `compose.yaml` al ejecutar los comandos de arranque y comprobación.

```sh
export COMPOSE_FILE="$PWD/compose.yaml:$HOME/.config/vampamax/compose-network.yaml"
```
