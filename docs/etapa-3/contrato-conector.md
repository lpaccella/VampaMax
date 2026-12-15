# Etapa 3 · Contrato de una página del conector

`inventory.connectors.contracts` representa la entrada y el resultado de una sola lectura. El resultado conserva la entrada exacta para relacionar las referencias con la fuente y consulta que las devolvieron. La agrupación por empresa y la cobertura de toda la ejecución corresponden a los pasos posteriores. [Casos de inventario](../etapa-0/casos-inventario.md) · [Roadmap](../../LINEAMIENTOS_Y_PLAN.md#6-roadmap-de-desarrollo)

## Entrada y referencias

| Tipo | Campos y significado |
|---|---|
| `PageRequest` | `source_id` usa el valor existente de `companies.models.Source`, por ejemplo `grayhatwarfare`. `effective_query` conserva el texto enviado, incluidos espacios y comillas. La expansión de plantillas se hace en 3.5 y la consulta original se conserva en la ejecución. `position` es el offset entero o el cursor opaco recibido. En la primera lectura se usa `0` para GrayHatWarfare Premium o `None` para una fuente cuyo cursor se obtiene de la primera respuesta. |
| `NormalizedReference` | `name` identifica la referencia para mostrarla. Los metadatos disponibles son `url`, `storage`, `provider_id`, `provider_bucket_id`, `size_bytes`, `published_at`, `modified_at`, `captured_at`, `publisher` y `attribution_evidence`. Los campos desconocidos quedan en `None` o en una tupla vacía para la evidencia. |
| `StorageLocation` | `storage_type`, `bucket` y `path` exacta componen la identidad de la referencia de almacenamiento dentro de la investigación, según 3.4. Conserva mayúsculas y caracteres de la ruta. Los IDs del proveedor se conservan como texto en la referencia porque el índice puede reasignarlos. |

`published_at` expresa la publicación informada, `modified_at` la modificación informada y `captured_at` la fecha de una captura histórica. Usa fechas con zona en UTC. En GrayHatWarfare, `lastModified` alimenta `modified_at` y la publicación permanece desconocida salvo evidencia propia. La primera detección y la última observación son fechas locales del inventario. La URL es metadato de referencia y el publicador es el que informa la fuente. La evidencia de atribución conserva solo los indicios disponibles y la relación con la empresa se evalúa en 3.8. [Ficha de GrayHatWarfare](../etapa-1/fuentes/grayhatwarfare.json) · [A01, A06 y A21](../etapa-0/casos-inventario.md)

## Resultado de una página

`PageResult` incluye `request`, `coverage`, las `references` utilizables en el orden de la página, `next_position` y `reason`. Un resultado restringido puede conservar las referencias recibidas con evidencia suficiente. Un resultado fallido deja pendiente la posición recibida; los datos previamente confirmados se conservan.

| `PageCoverage` | Referencias | Posición siguiente | Motivo | Transición observable |
|---|---|---|---|---|
| `PARTIAL` | Cero o más | Obligatoria y distinta de la recibida. Un offset debe avanzar. | Ausente | Se puede confirmar esta página y solicitar una sola página adicional usando la misma consulta y la posición siguiente. Una página sin referencias requiere una continuación válida para quedar en este estado. |
| `COMPLETE` | Una o más | Ausente | Ausente | La página contiene datos y agota la paginación de esta consulta. |
| `EMPTY` | Ninguna | Ausente | Ausente | La respuesta válida agota la paginación con cero referencias en esta página. Si hubo páginas anteriores, se conservan sus referencias. |
| `RESTRICTED` | Cero o más | Ausente | Obligatorio | La fuente informó una restricción de acceso, filtro, plan o cuota que impide dar por agotada la cobertura solicitada. |
| `FAILED` | Ninguna | Ausente | Obligatorio | La lectura carece de un resultado utilizable, por ejemplo por fallo transitorio, limitación de frecuencia o respuesta inválida. |

El campo `reason` es un `PageReason`. Conserva el código y un detalle apto para persistir, sin valores de credenciales, cabeceras, URLs firmadas ni cuerpos sin depurar. `http_status` y `retry_after_seconds` son opcionales. Este último expresa el tiempo de espera informado por la fuente en segundos. Para un `429` transitorio confirmado se usa `RATE_LIMITED`, para un `503` recuperable `TRANSIENT_ERROR` y para una respuesta incoherente `INVALID_RESPONSE`. `QUOTA_EXHAUSTED`, `ACCESS_DENIED`, `PLAN_LIMIT` y `FILTER_RESTRICTION` requieren evidencia de esa causa. Usa `UNKNOWN` cuando la causa del fallo no se pueda precisar. La política de reintento o pausa se decide en 3.10. [Caso A18](../etapa-0/casos-inventario.md#a18--fallos-cobertura-parcial-y-reanudación)

Solo una página parcial deja avance. El servicio de 3.8 comprobará que `request.position` sigue vigente y confirmará referencias y avance en una transacción. El paso 3.9 decidirá si se completaron todas las consultas, incluso si alguna termina vacía. Una restricción o un fallo no acredita un ciclo completo. Pasos 3.8–3.10

## Ejemplos ficticios

Esta lectura de prueba devuelve una referencia de almacenamiento y deja disponible el offset siguiente.

```python
from datetime import UTC, datetime

from inventory.connectors.contracts import (
    NormalizedReference,
    PageCoverage,
    PageRequest,
    PageResult,
    StorageLocation,
)

request = PageRequest(
    source_id="grayhatwarfare",
    effective_query='"Bruma Nácar" "guía pública"',
    position=0,
)
reference = NormalizedReference(
    name="Ficha-21.txt",
    storage=StorageLocation(
        storage_type="aws",
        bucket="bruma-archivo-ejemplo",
        path="Guías/Ficha-21.txt",
    ),
    provider_id="record-21",
    size_bytes=42,
    modified_at=datetime(2026, 11, 12, 9, tzinfo=UTC),
)
page = PageResult(
    request=request,
    coverage=PageCoverage.PARTIAL,
    references=(reference,),
    next_position=1,
)
```

- Un conector ficticio con ID `github` recibe `position=None` y la consulta literal `"Ficha-17"`. Devuelve `PARTIAL`, la referencia `https://guias.taller-brisa.example/ficha`, el publicador informado `taller-brisa` y el cursor opaco `pagina-2`. Al recibir ese cursor, si la respuesta válida llega vacía y acredita el final, devuelve `EMPTY` y la primera referencia sigue en el inventario.
- Un conector ficticio con ID `wayback` devuelve `COMPLETE` con la misma URL de referencia y `captured_at` del 12 de noviembre de 2026 a las 09:00 UTC. `published_at` queda en `None`. La equivalencia entre fuentes se decide en el inventario.
- Una respuesta ficticia que trae `Ficha-21.txt` junto con un aviso explícito de tope de plan devuelve `RESTRICTED` con esa referencia, `reason.code=PLAN_LIMIT` y `next_position=None`.

## Evidencia pendiente para 3.17

La ficha de etapa 1 registra una consulta de metadatos de NOAA agotada en una sola página con la cuenta Premium de pruebas. Distingue el máximo documentado de 1.000 archivos por página y el tope técnico de 1.000.000 de resultados por offset de los límites efectivos del plan y de la cuenta. La prueba acredita el acceso a esa muestra con las condiciones acordadas para esa lectura. [Ficha](../etapa-1/fuentes/grayhatwarfare.json) · [Lectura de NOAA](../etapa-1/decisiones.md#grayhatwarfare-noaa-20261129)

Para 3.17 queda por confirmar la cuenta o plan del recorrido, sus condiciones de automatización, los filtros y topes efectivos de resultados para la muestra, la frecuencia y la cuota de peticiones con su ventana si existe, y el saldo, consumo o cargo de créditos aplicable. El registro del recorrido debe identificar la muestra pública autorizada, la operación de solo lectura de metadatos, el máximo total de llamadas para ambas ejecuciones incluidos los reintentos y el gasto acordado. Si la muestra vuelve a agotarse en una página, el ensayo ficticio de 3.16 aporta la evidencia de reanudación entre páginas. [Costo de la prueba anterior](../etapa-1/decisiones.md#grayhatwarfare-costo) · Paso 3.17
