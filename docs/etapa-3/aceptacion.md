# Etapa 3 · Aceptación del primer inventario

**2026-12-05 · Etapa 3 aprobada y cerrada.** En el proyecto aislado `vampamax-stage317-a0kz7nb`, el propietario inició ambas búsquedas desde Inventario. PostgreSQL y el detalle interno autenticado confirman un recurso y dos observaciones. El propietario abrió el detalle local del recurso 1 y confirmó que vio las dos entradas bajo **Observations**, con horas 12:12:59 y 12:18:12 UTC.

## Resultado final del inventario

| Ejecución | Estado y cobertura | Intentos de inventario | Recurso | Observación local (UTC) |
|---|---|---:|---|---|
| 1 | `completed` · `complete` | 2, incluida la reanudación autorizada | 1 | 2026-12-05 12:12:59 |
| 2 | `completed` · `complete` | 1 | 1 | 2026-12-05 12:18:12 |

El segundo clic confirmado por el propietario dejó la ejecución 2 en cola, con contador cero. Un worker temporal de Procrastinate consumió la entrega de inventario con `max_requests=1`, `page_limit=1` y `max_offset=0`. La ejecución terminó en un intento. Se restableció el worker habitual con lectura real desactivada y alcance vacío.

Una sesión HTTP autenticada en loopback verificó un solo enlace al recurso 1 desde el listado y dos entradas en el HTML de su detalle interno (HTTP 200). Nombre y consulta: `ghcnd-inventory.txt`. Fuente GrayHatWarfare, tipo AWS y bucket `noaa-ghcn-pds.s3.amazonaws.com`. Ambas observaciones conservan la modificación del proveedor del 2026-10-29 a las 05:05:26 UTC. Publicación y captura figuran como desconocidas. La consulta en PostgreSQL vinculó las observaciones 1 y 2 con sus respectivas ejecuciones. El controlador de Chrome de Codex devolvió `The browser access host is unavailable`.

En total se realizaron **cuatro llamadas**: tres intentos de inventario y una lectura diagnóstica autorizada por separado. Gasto adicional autorizado: 0 EUR. La facturación no se midió. Se consultó únicamente el índice; el objeto permaneció sin abrir. El ensayo 3.16 acredita por separado la recuperación entre páginas ficticias.

## Entorno y recorrido

Proyecto Compose de pruebas `vampamax-stage31-20261130-zpb86r9`. Desde la raíz se ejecutó el siguiente comando de consulta del puerto. [Instalación aislada](decisiones.md#entorno) · [README](../../README.md#instalar-y-abrir-la-web)

```sh
VAMPAMAX_SECRETS_DIR=/private/tmp/vampamax-stage31-zp_b86r9/secrets VAMPAMAX_WEB_PORT=53947 \
  docker compose --env-file /dev/null -p vampamax-stage31-20261130-zpb86r9 -f compose.yaml port web 8000
```

| Criterio | Resultado del primer intento del 5 de diciembre | Evidencia necesaria para cerrar |
|---|---|---|
| Abrir la instalación e iniciar sesión | El propietario confirmó el clic solicitado en Inventario de 3.17. El controlador de Chrome de Codex siguió inaccesible. | La evidencia visual procede del operador. Los estados de abajo se comprobaron en PostgreSQL. |
| Primera búsqueda | Ejecución 1, un intento, estado `paused`, cobertura `restricted`. | El conector rechazó la referencia por quedar fuera de la muestra aprobada. |
| Referencia y fechas | Cero referencias y cero observaciones. | Falta una coincidencia admisible para abrir su detalle y cotejar fechas. |
| Repetición e historial | Segundo inicio pendiente. El servicio considera activa la ejecución pausada. | Queda una llamada reservada al segundo inicio. La primera ejecución agotó su límite. |
| Recuperación entre páginas | Verificada con dos páginas ficticias en 3.16. | Si la consulta real termina en una página, registrar esa cobertura y remitir al ensayo de recuperación de este documento. |

El recorrido visual previo de Chrome verificó la configuración de una empresa con credencial ficticia en otra instalación. La ficha histórica de **Bruma Nácar** en 3.1 tenía una consulta distinta de la muestra de NOAA. Antes del primer inicio se debe comprobar en la app qué empresa, fuente, credencial y consulta habilitada corresponden al alcance confirmado. La credencial se configura desde **Edit sources**. [Aceptación de etapa 2](../etapa-2/aceptacion.md#recorrido-visual-en-chrome-local) · [Registro de 3.1](decisiones.md#resultado-por-comprobación)

## Reintento de cierre

Se intentó abrir la instalación aislada con Chrome. El controlador devolvió `The browser access host is unavailable` antes de mostrar la página. Por separado, una petición local `GET /companies/` sin sesión devolvió HTTP 302 hacia `/accounts/login/?next=/companies/`. Esto verifica la respuesta de la web y la redirección al acceso privado. El inicio de sesión, las dos búsquedas y el historial siguen pendientes de observación en navegador. El reintento consumió cero llamadas a GrayHatWarfare.

## Autorización de 3.17

El 2026-12-05 el propietario confirmó que su cuenta GrayHatWarfare Premium permite las dos consultas automatizadas del worker y autorizó este recorrido con un gasto adicional máximo de **0 EUR**.

| Parámetro | Límite autorizado |
|---|---|
| Operación | Solo metadatos indexados mediante `GET /api/v2/files`. |
| Muestra | NOAA GHCN-D, tipo `aws`, bucket `noaa-ghcn-pds`, ruta `ghcnd-inventory.txt`. |
| Consulta | `keywords=ghcnd-inventory.txt`, `buckets=noaa-ghcn-pds.s3.amazonaws.com`, `start=0`, `limit=1`. |
| Presupuesto | Dos llamadas totales. Una para el primer inicio y otra para la repetición. Cero reintentos. |
| Límites de 3.12 para cada inicio | `max_requests=1`, `max_offset=0`, `page_limit=1`. |

**Comprobación posterior a la autorización.** Compose devolvió nuevamente `127.0.0.1:53947`. El intento de abrir Chrome y la consulta de navegadores disponibles devolvieron `The browser access host is unavailable`. El clúster de 3.1 conservaba el identificador `7713925795942330412` y la tabla `inventory_searchrun`. En el contenedor web activo se comprobó que la acción `inventory_start` de 3.15 estaba ausente de `/app/inventory/views.py`. Para completar el recorrido se necesita una web aislada con esa versión y acceso al navegador. No se activó la lectura real. En aquella comprobación previa estaban disponibles ambas llamadas.

## Instalación preparada para el cierre

Proyecto `vampamax-stage317-a0kz7nb`, red propia `10.242.17.0/24`, volumen `vampamax-stage317-a0kz7nb_postgres_data`, clúster PostgreSQL `7715786655657513002`. Se construyeron web y worker, se aplicaron las migraciones y se arrancaron los tres servicios. Compose publicó la web en `127.0.0.1:53948`. Los archivos locales privados de esa instalación se conservan en `/private/tmp/vampamax-stage317-a0kz_7nb`.

Se creó el propietario local `owner-stage317` y la empresa `NOAA GHCN-D` (ID 1) con una sola fuente habilitada, GrayHatWarfare (ID 1), y la consulta literal `ghcnd-inventory.txt` (ID 1). Django resolvió la acción de inicio en `/companies/1/inventory/sources/1/start/`. El acceso por HTTP a `/companies/1/sources/` redirigió al login. Al abrir la página en Chrome el control del navegador devolvió `The browser access host is unavailable`.

## Resultado en vivo de 3.17

El propietario guardó la credencial en la aplicación. Se verificó su presencia y se vinculó al alcance autorizado en el worker. Tras el clic comunicado por el propietario sobre **Start search**, PostgreSQL registró la ejecución `1`, consulta efectiva `ghcnd-inventory.txt`, contador `1`, estado `paused`, cobertura `restricted` y motivo `filter_restriction`. El detalle depurado fue `GrayHatWarfare returned a reference outside the approved sample.` El conector comprueba el nombre y la identidad de almacenamiento. El motivo guardado no identifica qué campo discrepó. [Validación de la respuesta](../../inventory/connectors/grayhatwarfare.py)

La consulta conserva posición `0`, una página procesada, cero referencias y ninguna fecha de reintento. El inventario tiene cero recursos y cero observaciones. La ejecución pausada impide otro inicio para la misma fuente. Se conservó su estado y se verificó en el worker `INVENTORY_REAL_ENABLED=False` con alcance vacío. La llamada restante está asignada a la segunda ejecución. Siguen sin acreditarse la referencia NOAA, su detalle y el historial de dos búsquedas. [Servicio de inicio](../../inventory/services.py)

## Diagnóstico local de la restricción

Se ejercitó el conector desplegado con cinco respuestas sintéticas mediante `httpx.MockTransport`. Una fila con los cuatro valores exactos de la muestra produjo cobertura completa y una referencia. Al variar por separado `filename`, `type`, `bucket` o `fullPath`, los cuatro casos produjeron `filter_restriction` y cero referencias. Entre las variantes se probaron el hostname usado como filtro de bucket y una ruta con barra inicial. Ambas son hipótesis de formato. Para identificar la discrepancia real hace falta cotejar los cuatro campos literales de una respuesta ya conservada o autorizar una lectura diagnóstica aparte.

La comprobación posterior en PostgreSQL devolvió una sola ejecución, ID 1, pausada con contador 1, cero recursos y cero observaciones. Las cinco respuestas sintéticas consumieron cero llamadas reales. Con una sola llamada restante se podría obtener a lo sumo una observación nueva de esta muestra. El criterio original requiere dos ejecuciones con observación.

## Lectura diagnóstica adicional · 2026-12-05

El propietario autorizó un intento diagnóstico adicional con los mismos filtros y 0 EUR adicionales. Se reservó el intento antes del GET y se usó la credencial configurada en la aplicación. La única fila comparada coincidió en `filename`, `type` y `fullPath`. El campo `bucket` difirió de `noaa-ghcn-pds`. Solo se registraron los cuatro resultados de igualdad. El valor real del bucket y su posible equivalencia con el autorizado siguen sin determinar.

Balance del recorrido: una llamada de inventario y una diagnóstica, cero reintentos. Sigue disponible la llamada asignada a la segunda búsqueda. El diagnóstico no generó observaciones de inventario ni modificó la ejecución pausada.

## Comprobación del nombre de host S3

AWS documenta la forma global `<bucket>.s3.amazonaws.com`. Por ello, `noaa-ghcn-pds.s3.amazonaws.com`, ya usado como filtro de búsqueda, identifica el bucket autorizado. Sigue sin conocerse si el índice devuelve exactamente ese literal en `bucket`. [Documentación de AWS sobre el endpoint global](https://docs.aws.amazon.com/AmazonS3/latest/userguide/VirtualHosting.html#VirtualHostingBackwardsCompatibility)

Con transporte simulado en el worker desplegado, configurar ese hostname exacto como identidad esperada dio una referencia para la fila coincidente y cero para las variantes de otro bucket u otra ruta. No se modificó la aplicación. PostgreSQL conservó la ejecución 1 pausada con contador 1, cero recursos y cero observaciones. La lectura real siguió desactivada.

Para comprobar esa representación en el propio recorrido hace falta autorizar un intento adicional de reanudación de la ejecución 1. Si da cobertura completa, la llamada ya reservada permite repetir desde Inventario con un nuevo ID y el límite original de un intento para esa segunda ejecución. Si vuelve a fallar, se conserva la pausa.

## Reanudación autorizada · ejecución 1

El propietario autorizó un intento adicional para reanudar la misma ejecución y conservó una llamada para repetir la búsqueda. Se usó como identidad esperada el host exacto `noaa-ghcn-pds.s3.amazonaws.com`. Los filtros, la ruta, el tipo, la página y el presupuesto económico se conservaron. Se reanudó mediante el servicio de cola y se procesó la entrega con un worker temporal, limitado a dos intentos acumulados para la ejecución 1. PostgreSQL confirmó `completed`, cobertura `complete` y contador 2. El recurso 1 es `ghcnd-inventory.txt`; su primera observación se registró a las 12:12:59 UTC del 5 de diciembre. La modificación indicada por el proveedor fue el 29 de octubre a las 05:05:26 UTC.

## Evidencias cotejadas

**Lectura real anterior · etapa 1, 2026-11-29.** GrayHatWarfare Premium respondió HTTP 200 para `buckets=noaa-ghcn-pds.s3.amazonaws.com`, `keywords=ghcnd-inventory.txt`, `start=0` y `limit=1`. Se observó la referencia esperada, un resultado total y fin de paginación en la primera página. El valor histórico de `lastModified` fue `1793250326` (Unix). El objeto quedó sin abrir. La facturación y el saldo de créditos quedaron sin medir. [Prueba de NOAA](../etapa-1/decisiones.md#grayhatwarfare-noaa-20261129) · [Alcance económico](../etapa-1/decisiones.md#grayhatwarfare-costo) · [Ficha de la fuente](../etapa-1/fuentes/grayhatwarfare.json)

**Ensayo ficticio · paso 3.16, 2026-12-05.** Resultado ya observado al ejecutar `bash tools/check_inventory_restart.sh` en `vampamax-stage316-5cf80789e246`, con red desactivada y transporte HTTPX ficticio. Antes y después del SIGKILL, la ejecución `1` tenía una página confirmada, cobertura parcial, una observación de `Ficha-21.txt` y posición pendiente `1`. Tras el reinicio, el worker registrado como `2` completó la misma entrega `3` con un reintento. La ejecución `1` terminó con dos páginas, dos referencias únicas (`Ficha-21.txt` y `Ficha-22.txt`), dos observaciones, cobertura completa y posición nula. El proyecto desechable se limpió. [Script del ensayo](../../tools/check_inventory_restart.sh) · [Comprobaciones del estado](../../inventory/management/commands/prepare_inventory_smoke.py)
