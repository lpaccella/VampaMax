# VampaMax

Aplicación web privada para inventariar referencias públicas y revisar posibles exposiciones de información por empresa. Lee datos ya indexados y conserva su procedencia. Consulta el [plan](LINEAMIENTOS_Y_PLAN.md) y las decisiones de la etapa solo cuando afecten a la tarea.

## Stack

- Python 3.14, Django 5.2 LTS con ORM y plantillas, Gunicorn.
- PostgreSQL 18 con Psycopg 3 y cola Procrastinate 3. Credenciales cifradas con Fernet.
- Docker Compose y `uv`. Versiones exactas en `pyproject.toml`, `uv.lock`, `Dockerfile` y `compose.yaml`.

## Setup

Prepara `VAMPAMAX_SECRETS_DIR` y elige un puerto libre según el [README](README.md). Ejecuta estos comandos desde la raíz.

```bash
docker compose up -d --wait db &&
docker compose build web worker &&
docker compose run --rm --no-deps -T web python manage.py migrate --noinput &&
docker compose run --rm --no-deps web python manage.py bootstrap_owner &&
docker compose up -d --wait web worker
```

Abre `http://127.0.0.1:8000/companies/` o el puerto de `VAMPAMAX_WEB_PORT`.

## Comandos

- Suite completa para cambios de aplicación, esquema o worker — `bash tools/check_stage2.sh`. Comprueba lock, migraciones, tests y recuperación en un entorno temporal.
- Test puntual, con la base del entorno de prueba activa — `docker compose run --rm --no-deps -T web python manage.py test inventory.test_queries --noinput`. Sustituye el módulo según el cambio.
- Cambios en fichas o cierre de etapa 1 — `python3 -B tools/check_stage1.py --source ID` o `python3 -B tools/check_stage1.py --close`. Lee el resultado además del código de salida.
- Aceptación de bandeja y avisos — `bash tools/check_stage6.sh inbox notifications analysis.test_acceptance`. Procesador — `bash tools/check_stage5.sh`. Reinicio de avisos — `bash tools/check_notifications_restart.sh`. Chrome local — `bash tools/check_inbox_browser.sh`. Ensayo Telegram sin red — `python3 -B tools/check_telegram_delivery.py --dry-run` (requiere imágenes locales compatibles). Consulta la [guía de operación](docs/etapa-7/operacion.md).
- Para cambios solo de documentación, revisa enlaces, rutas y comandos afectados.

## Estilo

- Usa `snake_case` para funciones y módulos, `PascalCase` para clases y nombres de tests en inglés. Sigue los patrones Django del módulo.
- Conserva las consultas literales tal como se guardaron. Registra el texto original y el efectivo por separado. Usa fechas con zona e instantes en UTC.

## Límites

- Genera nuevas migraciones de esquema con `makemigrations` y conserva las ya aplicadas. Consulta antes de añadir dependencias.
- Mantén `.env`, credenciales y claves fuera del control de versiones. Excluye secretos de logs, colas, avisos y datos de prueba.
- Usa un proyecto Compose, volumen y secretos ficticios propios para las pruebas. Mantén la web en loopback y PostgreSQL sin puerto publicado.
- Para lecturas en vivo, respeta la cuenta, muestra, operación, tope de llamadas y gasto autorizados. Usa resultados ya indexados y evita lanzar escaneos o enviar solicitudes de captura.

## Arquitectura

- `accounts/` gestiona el acceso del propietario. `companies/` reúne configuración, dominios, horarios, fuentes, consultas y credenciales.
- `inventory/` modela ejecuciones, recursos, observaciones y procedencia. Distingue cobertura, fechas de la fuente y fechas de observación local. El [contrato del conector](docs/etapa-3/contrato-conector.md) define una lectura de página.
- `content/` controla permisos, descargas y extracción temporal con `processor/` aislado. `analysis/` conserva evaluaciones y revisiones por versión, reservas, consumos y agotamiento. E6-01 sigue vigente.
- `inbox/` reúne evidencia por empresa y versión, permisos pendientes y revisión humana autenticada. `notifications/` conserva preferencias, novedades, cortes, eventos, intentos, recibos y resolución humana de entregas inciertas. Telegram real desactivado por defecto; token exclusivo del worker y destino privado confirmado.
- `jobs/` usa PostgreSQL para guardar el trabajo y encolarlo en una transacción. Mantén las tareas idempotentes frente a reintentos y reinicios.

## Tests

- Usa `test_*.py` en cada app y `unittest` en `tests/` para etapa 1. Usa `SimpleTestCase` sin base, `TestCase` con ORM y `TransactionTestCase` para probar commits o concurrencia.
- Simula la red con respuestas locales y datos ficticios. Verifica los recorridos de interfaz en navegador cuando la aceptación los requiera.
