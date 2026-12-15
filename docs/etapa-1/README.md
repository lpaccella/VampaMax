# Etapa 1 · Fichas de evidencia por fuente

Copia [plantilla.json](fuentes/plantilla.json) a `docs/etapa-1/fuentes/ID.json`. Sustituye `ID` en el nombre y en `fuente` por uno de los valores de la tabla. Completa `fecha` con la fecha de revisión y ajusta los motivos pendientes a la situación de la fuente. Las ocho fichas se preparan en los pasos 1.2–1.9. Las autorizaciones se consultan en el registro de cada fuente y en las decisiones del propietario. [Pruebas de fuentes](../etapa-0/pruebas-fuentes.md) · [Decisiones de la etapa 0](../etapa-0/decisiones.md)

| ID | Fuente |
|---|---|
| `google` | Google Dorks |
| `github` | GitHub |
| `gitlab` | GitLab |
| `postman` | Postman |
| `shodan` | Shodan |
| `grayhatwarfare` | GrayHatWarfare |
| `urlscan` | urlscan.io |
| `wayback` | Wayback Machine |

## Contrato JSON

La ficha es un objeto JSON en UTF-8 con los campos obligatorios de la tabla. Las fechas usan `AAAA-MM-DD` y los textos obligatorios contienen al menos un carácter distinto de un espacio en blanco. Donde se admite un valor desconocido, usa `{"desconocido": "Motivo concreto"}`, por ejemplo `{"desconocido": "La documentación del plan no publica el límite diario."}`. Usa el motivo para indicar qué falta consultar o comprobar. `null`, las cadenas vacías y los campos omitidos se rechazan. Para datos conocidos se admite el valor de su tipo, incluido `0` para un precio o límite que es cero.

| Campo | Contenido |
|---|---|
| `fuente`, `fecha` | ID que coincide con el nombre del archivo y fecha de revisión de la ficha. |
| `estado`, `motivo` | Conclusión de la ficha y explicación del alcance acreditado, los límites o lo que sigue pendiente. |
| `plan` | Nombre del plan o modalidad de acceso prevista, como texto o valor desconocido. Describe la cuenta con una etiqueta. |
| `acceso` | Objeto con `estado`, `detalle` y `evidencia`. En `detalle`, indica la operación, modalidad y alcance del acceso, o el motivo por el que sigue sin verificarse. `evidencia` es un arreglo de IDs de `referencias`, que puede estar vacío si el acceso sigue pendiente de evidencia. |
| `resultado_esperado` | Arreglo no vacío de objetos con `muestra` (ID local único) y `descripcion` (referencia conocida y qué debe devolver la prueba para ese alcance). También admite un valor desconocido con motivo. Si hay expectativas distintas por consulta o ámbito, asígnales IDs de muestra distintos. |
| `cobertura` | Objeto con `estado`, `detalle`, `documentada` y `observada`. `detalle` explica el alcance comprobado, sus límites y pendientes. `documentada` describe el alcance que declara el proveedor como texto o valor desconocido. `observada` es un arreglo de observaciones, que puede estar vacío. |
| `paginacion` | Texto o valor desconocido. Describe el mecanismo y cómo se reconoce la continuación o el fin. Si hubo una comprobación, distingue lo documentado de lo observado y registra qué quedó parcial o pendiente. |
| `cuotas` | Arreglo no vacío de objetos con `limite` (entero mayor o igual a cero), `unidad` (por ejemplo, consultas o créditos), `periodo`, `ambito` (plan, cuenta u operación) y `referencia` (ID en `referencias`). Los campos salvo `referencia` admiten un valor desconocido. También se admite un valor desconocido para todo `cuotas`. |
| `condiciones` | Texto o valor desconocido. Resume las condiciones aplicables a la lectura automatizada y las restricciones relevantes para el uso previsto. |
| `tarifa` | Arreglo no vacío de objetos con `importe` (número mayor o igual a cero), `moneda` (código de tres letras mayúsculas), `impuestos`, `unidad` (unidad de cobro), `fecha` (fecha de la tarifa o de su consulta) y `referencia` (ID en `referencias`). Los campos salvo `referencia` admiten un valor desconocido. También se admite un valor desconocido para todo `tarifa`. Registra los precios en su moneda original y el plan en `plan`. |
| `referencias` | Arreglo de objetos con `id` único, `tipo`, `fecha`, `referencia` (URL o ubicación del registro) y `resumen` (qué sustenta). Puede quedar vacío mientras se reúne evidencia. Usa referencias oficiales fechadas para documentación y tarifas, y registros depurados para las observaciones. |

Cada entrada de `cobertura.observada` lleva `muestra` (ID exacto de `resultado_esperado`), `consulta` (lectura realizada sobre la muestra), `resultado`, `detalle` y `evidencia` (ID en `referencias`). Los resultados admitidos son `encontrado`, `vacío`, `parcial`, `restringido` y `fallo`. `encontrado` requiere `referencia_resultado` con el identificador o la URL que devolvió la lectura. En `detalle`, registra los campos relevantes y la procedencia según el resultado esperado. Usa etiquetas de cuenta y evidencia depurada de secretos y respuestas sin revisar.

### Evidencia y estados

| `referencias[].tipo` | Qué registra |
|---|---|
| `documental` | Lo que una referencia describe sobre el acceso, la cobertura, las condiciones o el precio. |
| `simulada` | Lo observado con datos ficticios o respuestas simuladas. |
| `en vivo` | Lo observado en una lectura real de la muestra autorizada o en una comprobación real de acceso con la cuenta o modalidad prevista. |

| Estado | Criterio |
|---|---|
| `probado` | El alcance descrito se comprobó en vivo. Para el acceso, enlaza una referencia en vivo a la comprobación de lectura. Para la cobertura, exige `acceso.estado` igual a `probado` y un resultado `encontrado` con evidencia en vivo por cada muestra esperada. El estado general `probado` también exige `cobertura.estado` igual a `probado`. |
| `restringido` | El acceso o la cobertura están limitados a un ámbito más estrecho. Describe el límite y la evidencia en que se basa. |
| `no disponible` | La evidencia indica que el acceso o alcance requerido no está disponible en la modalidad evaluada. Explica el alcance de esa conclusión. |
| `pendiente` | Falta evidencia para concluir. Una lectura puede acreditar el acceso y dejar la cobertura pendiente si la muestra aún no se comprobó. Registra el motivo y, si hubo una consulta, distingue una respuesta vacía, un fallo y una lectura parcial. |

## Verificación local

Desde la raíz del proyecto, ejecuta el comando con el ID de la ficha que preparaste.

```sh
python3 tools/check_stage1.py --source github
python3 -m unittest discover -s tests -p test_stage1_evidence.py
```

El comando lee `docs/etapa-1/fuentes/ID.json` y devuelve `0` si la ficha cumple el contrato, también cuando su estado es `pendiente`. Devuelve `1` si la ficha falta, no se puede leer o incumple el contrato. El error indica el motivo y, cuando corresponde, el campo afectado. Un ID fuera de la lista es un error de argumentos (`2`).

Validar la ficha comprueba su estructura y la relación entre sus declaraciones y las referencias registradas. Comprobar el acceso con una cuenta exige una lectura real y autorizada con esa cuenta o modalidad. El verificador trabaja sobre el archivo local. La autenticidad de las referencias y el alcance de la lectura se comprueban al revisar la evidencia de la prueba. Las pruebas unitarias usan datos ficticios.
