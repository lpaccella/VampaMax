# Etapa 1 · Decisiones de cierre

**Etapa 1 cerrada el 2026-11-29.** `python3 -B tools/check_stage1.py --close` devolvió `0` y confirmó a GrayHatWarfare Premium como primer conector. La prueba acredita acceso y cobertura útil sobre una muestra pública de NOAA. El propietario aprobó trasladar a la etapa 8 la validación en vivo de las otras siete fuentes, que siguen previstas para la primera entrega. [Aprobación de 0.7](../etapa-0/decisiones.md#cierre-0-7) · [Prueba de GrayHatWarfare](#grayhatwarfare-noaa-20261129) · [Presupuesto](presupuesto.md)

| Fuente | Tipo | Decisión | Estado | Referencia de aprobación | Prueba de acceso | Prueba de cobertura | Aceptación del costo |
|---|---|---|---|---|---|---|---|
| etapa-0 | cierre 0.7 | Registrar la aprobación del alcance de la primera entrega y el cierre de 0.7. | aprobado | [Aprobación del propietario](../etapa-0/decisiones.md#cierre-0-7) | — | — | — |
| grayhatwarfare | primer conector | Usar GrayHatWarfare Premium por API para el primer inventario. La prueba encontró los metadatos del inventario público de estaciones de NOAA dentro del bucket previsto. | aprobado | [Elección del propietario](#grayhatwarfare-primer-conector) | [grayhatwarfare-noaa-20261129](#grayhatwarfare-noaa-20261129) | [grayhatwarfare-noaa-20261129](#grayhatwarfare-noaa-20261129) | [Costo de la prueba](#grayhatwarfare-costo) |
| google | alcance | Validar en etapa 8 el mecanismo autorizado y su cobertura efectiva. | excepción aprobada | [Aplazamiento](#google-etapa-8) | — | — | — |
| github | alcance | Validar en etapa 8 repositorios y código público con muestras autorizadas. La cuenta Free identificada por el propietario es `luigivampa10`. | excepción aprobada | [Aplazamiento](#github-etapa-8) | — | — | — |
| gitlab | alcance | Validar en etapa 8 la instancia y la cobertura de proyectos y código. | excepción aprobada | [Aplazamiento](#gitlab-etapa-8) | — | — | — |
| postman | alcance | Validar en etapa 8 la cuenta, región y cobertura de metadatos de recursos públicos de terceros. | excepción aprobada | [Aplazamiento](#postman-etapa-8) | — | — | — |
| shodan | alcance | Validar en etapa 8 la lectura de registros indexados con el plan, cuota y gasto autorizados. | excepción aprobada | [Aplazamiento](#shodan-etapa-8) | — | — | — |
| grayhatwarfare | alcance | Comprobada la consulta autenticada de metadatos de una muestra pública de AWS ya indexada. | conforme | — | [grayhatwarfare-noaa-20261129](#grayhatwarfare-noaa-20261129) | [grayhatwarfare-noaa-20261129](#grayhatwarfare-noaa-20261129) | [Costo de la prueba](#grayhatwarfare-costo) |
| urlscan | alcance | Validar en etapa 8 la búsqueda y lectura de escaneos existentes y su ventana histórica. | excepción aprobada | [Aplazamiento](#urlscan-etapa-8) | — | — | — |
| wayback | alcance | Validar en etapa 8 la consulta CDX de capturas existentes con la muestra y modalidad previstas. | excepción aprobada | [Aplazamiento](#wayback-etapa-8) | — | — | — |

## Registro de evidencia de cierre

**—** indica que el registro todavía falta. En filas de alcance, **conforme** se apoya en acceso y cobertura comprobados de la ficha. **excepción aprobada** enlaza una decisión del propietario que identifica el alcance que se limita, sustituye o aplaza. Una excepción aprobada puede acotar la cobertura del primer conector cuando la evidencia en vivo demuestra un resultado útil dentro de ese alcance.

Para cada aprobación, registra la decisión del propietario en una sección Markdown local y enlaza su ancla en la tabla. Usa un encabezado de nivel 3 con un identificador en minúsculas, sin espacios. En la primera línea de la sección registra **Propietario · AAAA-MM-DD · fuente · asunto** y a continuación el texto de la decisión. Los asuntos que comprueba el verificador son **cierre 0.7**, **primer conector**, **excepción de alcance** y **aceptación del costo**. En la aprobación de costo deja identificados la cuenta o el plan, el importe o la cuota incluida, y los límites aceptados.

Los enlaces de prueba llevan como texto el ID de la referencia **en vivo** y apuntan al registro indicado en la ficha. La prueba de acceso corresponde a la evidencia de acceso. La de cobertura corresponde a una observación con resultado **encontrado**. El verificador comprueba la trazabilidad local de las declaraciones y referencias. La autorización y la autenticidad del registro se verifican al revisarlo.

Ejecuta `python3 tools/check_stage1.py --close` desde el proyecto. Devuelve `0` al comprobar el cierre y `1` cuando quedan impedimentos, que se detallan en la salida.


### grayhatwarfare-stats-20261129

El 2026-11-29 el propietario autorizó usar la API de su cuenta Premium de pruebas y expresó su preferencia por esa modalidad. Se hizo una única lectura autenticada de estadísticas agregadas mediante `GET /api/v2/stats`. Se observó HTTP `200`, JSON válido y un contador entero en `stats.filesCount`. La credencial y el cuerpo de respuesta quedaron fuera del registro. [Ficha](fuentes/grayhatwarfare.json) · [Referencia de estadísticas](https://buckets.grayhatwarfare.com/docs/api/v2#view-stats)

### grayhatwarfare-fila-aportada-20261129

El propietario aportó una fila de la interfaz de GrayHatWarfare. La fila asocia una entrada PDF de Azure Blob Storage con un contenedor y muestra un tamaño y una fecha. El nombre del PDF contiene un localizador de reserva. El registro conserva solo los campos que presenta la interfaz y omite sus valores identificativos.

La evidencia procede del texto aportado. La prueba de `/api/v2/files` usó una muestra de NOAA publicada con acceso abierto y licencia CC0. [Prueba en vivo](#grayhatwarfare-noaa-20261129) · [Pruebas previstas](../etapa-0/pruebas-fuentes.md#decisiones-pendientes-por-fuente)

### grayhatwarfare-noaa-20261129

Prueba de solo lectura el 2026-11-29 con la API v2 de la cuenta Premium de pruebas. Para el encargo de cerrar la etapa se eligió `ghcnd-inventory.txt`, un inventario de estaciones publicado por NOAA en `noaa-ghcn-pds` bajo CC0. [Registro de datos abiertos](https://registry.opendata.aws/noaa-ghcn/) · [Ruta documentada de la muestra](https://github.com/awslabs/open-data-docs/tree/main/docs/noaa/noaa-ghcn)

`GET /api/v2/files` con `buckets=noaa-ghcn-pds.s3.amazonaws.com`, `keywords=ghcnd-inventory.txt`, `start=0` y `limit=1` devolvió HTTP `200`, `meta.results=1` y una coincidencia por bucket y ruta. La primera página agotó el resultado. La API devolvió `id=15802840384`, `bucketId=617236`, `size=36400398` bytes, `type=aws` y `lastModified=1793250326` (Unix). El objeto quedó sin descargar. [Ficha](fuentes/grayhatwarfare.json) · [API oficial](https://buckets.grayhatwarfare.com/docs/api/v2#search-bucket-files)

### grayhatwarfare-primer-conector

Propietario · 2026-11-29 · grayhatwarfare · primer conector

Ante la propuesta de probar GrayHatWarfare Premium primero, el propietario indicó «Autorizo GreyHat» y «Utiliza la Api». Se registra la elección de la API estándar de Buckets del plan Premium para el primer inventario, respaldada por la lectura en vivo de la muestra de NOAA. [Prueba de acceso y cobertura](#grayhatwarfare-noaa-20261129)

### grayhatwarfare-costo

Propietario · 2026-11-29 · grayhatwarfare · aceptación del costo

La autorización de usar la API de la cuenta Premium de pruebas se dio ante el alcance propuesto de solo lectura de metadatos, hasta dos páginas y cero gasto adicional. La búsqueda de NOAA usó una página de la API estándar incluida en el plan contratado. El límite registrado es **0 EUR de gasto adicional** para esta prueba. El precio de renovación y la cuota operativa del monitor quedan por definir. El saldo de créditos y los cargos reales de la cuenta quedaron sin medir. [Planes y complementos](https://buckets.grayhatwarfare.com/packages) · [Prueba](#grayhatwarfare-noaa-20261129)

### google-etapa-8

Propietario · 2026-11-29 · google · excepción de alcance

El propietario respondió «Sí» a aplazar a etapa 8 la validación en vivo de las siete fuentes enumeradas, incluida Google Dorks. Google Dorks sigue en la primera entrega. En etapa 8 queda por validar el mecanismo autorizado y su cobertura efectiva.

### github-etapa-8

Propietario · 2026-11-29 · github · excepción de alcance

El propietario respondió «Sí» a aplazar a etapa 8 la validación en vivo de las siete fuentes enumeradas, incluida GitHub. GitHub sigue en la primera entrega. En etapa 8 queda por validar repositorios y código público con muestras autorizadas. La cuenta Free identificada por el propietario es `luigivampa10`.

### gitlab-etapa-8

Propietario · 2026-11-29 · gitlab · excepción de alcance

El propietario respondió «Sí» a aplazar a etapa 8 la validación en vivo de las siete fuentes enumeradas, incluida GitLab. GitLab sigue en la primera entrega. En etapa 8 queda por validar la instancia y la cobertura de proyectos y código.

### postman-etapa-8

Propietario · 2026-11-29 · postman · excepción de alcance

El propietario respondió «Sí» a aplazar a etapa 8 la validación en vivo de las siete fuentes enumeradas, incluida Postman. Postman sigue en la primera entrega. En etapa 8 queda por validar la cuenta, región y cobertura de metadatos de recursos públicos de terceros.

### shodan-etapa-8

Propietario · 2026-11-29 · shodan · excepción de alcance

El propietario respondió «Sí» a aplazar a etapa 8 la validación en vivo de las siete fuentes enumeradas, incluida Shodan. Shodan sigue en la primera entrega. En etapa 8 queda por validar la lectura de registros indexados con el plan, cuota y gasto autorizados.

### urlscan-etapa-8

Propietario · 2026-11-29 · urlscan · excepción de alcance

El propietario respondió «Sí» a aplazar a etapa 8 la validación en vivo de las siete fuentes enumeradas, incluida urlscan.io. urlscan.io sigue en la primera entrega. En etapa 8 queda por validar la búsqueda y lectura de escaneos existentes y su ventana histórica.

### wayback-etapa-8

Propietario · 2026-11-29 · wayback · excepción de alcance

El propietario respondió «Sí» a aplazar a etapa 8 la validación en vivo de las siete fuentes enumeradas, incluida Wayback Machine. Wayback Machine sigue en la primera entrega. En etapa 8 queda por validar la consulta CDX de capturas existentes con la muestra y modalidad previstas.
