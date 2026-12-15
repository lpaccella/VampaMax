# Casos de aceptación de inventario y monitor

Los nombres, dominios, recursos, respuestas y etiquetas de credenciales de estos casos son ficticios. Las fechas se expresan en UTC. La evidencia indicada corresponde a la verificación futura del producto.

Stack recomendado de referencia documental. Python 3.14, Django 5.2 LTS con plantillas, PostgreSQL 18 con Psycopg 3, Procrastinate 3.x y Docker Compose sobre Linux.

## A01 — Atribución de referencias de terceros y homónimos

- **Precondiciones.** Una cuenta autenticada crea la investigación de `Bruma Nácar` con el dominio conocido `bruma-nacar.example` y habilita una fuente de prueba.
- **Datos.** La fuente devuelve dos referencias. La cuenta de tercero `taller-brisa` publica una ficha en `guias.taller-brisa.example` que identifica expresamente a Bruma Nácar y enlaza su dominio conocido. Otra cuenta publica en `club-del-faro.example` una agenda de un club homónimo llamado «Bruma Nácar», con una coincidencia de nombre y sin vínculo con la empresa investigada.
- **Acción.** Ejecutar la búsqueda inicial con esa respuesta y revisar la atribución de cada referencia.
- **Resultado esperado.** El inventario incluye la ficha de `taller-brisa` aunque se publique fuera del dominio inicial. La atribución de la ficha a la investigación se justifica con el enlace y la identificación expresa. El publicador sigue registrado como tercero. El homónimo queda sin atribución confirmada. Si se pide descargar contenido de un origen de atribución incierta, se aplica la regla de terceros.
- **Evidencia observable.** El inventario permite consultar por separado el publicador, la empresa relacionada cuando proceda, la evidencia y la confianza de atribución. En el homónimo se observa la coincidencia de nombre y la falta de una relación confirmada.

**Decisión pendiente del propietario.** Definir qué evidencia permite validar un alias nuevo o confirmar un servidor como propio de la empresa. El vínculo explícito del ejemplo justifica una relación con la referencia y el permiso de origen se decide por separado.

## A02 — Consulta literal y expansión de plantilla

- **Precondiciones.** La investigación de Bruma Nácar tiene una consulta literal y una plantilla habilitadas para Google Dorks. El caso usa respuestas ficticias. La viabilidad del mecanismo automatizado corresponde a la etapa 1.
- **Datos.** Literal `"Bruma Nácar" "guía pública"`. Plantilla `"{empresa}" "{dominio}" "guía pública"`. Expansión esperada `"Bruma Nácar" "bruma-nacar.example" "guía pública"`. Ambas respuestas incluyen `https://guias.taller-brisa.example/ficha`.
- **Acción.** Registrar las consultas emitidas durante el inventario inicial y repetir la observación en un ciclo de seguimiento.
- **Resultado esperado.** En ambos ciclos se emite la literal intacta y se sustituyen las dos variables de la plantilla. La expansión conserva exactamente el texto indicado, sin añadir `site:`. El inventario registra el recurso una sola vez y conserva las dos procedencias.
- **Evidencia observable.** Se pueden cotejar la literal enviada, la plantilla original, la expansión enviada y las dos asociaciones recurso–consulta bajo la fuente Google Dorks.

## A03 — Calendarios, fuentes, credenciales y permisos por empresa

- **Precondiciones.** Una cuenta autenticada gestiona dos empresas en la misma instalación. Los vencimientos están guardados y las referencias a credenciales son ficticias.
- **Datos.** Bruma Nácar (`bruma-nacar.example`) usa GitHub y GitLab cada mes. Su vencimiento inicial es el 31 de enero de 2027 a las 09:00 UTC y su referencia de credencial para GitHub es `GitHub de Bruma`. Orla Junco (`orla-junco.example`) usa GitHub y Postman cada 24 horas, con primer vencimiento ese mismo día a las 15:00 UTC y referencia `GitHub de Orla`. Ambas investigaciones observan un recurso del repositorio de tercero `taller-brisa/fichas`. Solo Bruma Nácar tiene un permiso permanente y revocable para ese repositorio.
- **Acción.** Observar los vencimientos de enero, febrero y marzo. Interrumpir y reanudar el trabajo de Bruma Nácar durante el vencimiento de febrero y comprobar el avance de Orla Junco. Consultar la decisión de permiso para el mismo repositorio en ambas investigaciones y para otro repositorio del mismo publicador en Bruma Nácar.
- **Resultado esperado.** Bruma Nácar usa solo GitHub con `GitHub de Bruma` y GitLab. Orla Junco usa solo GitHub con `GitHub de Orla` y Postman, y sigue su calendario de 24 horas a las 15:00 UTC aunque haya trabajo pendiente de Bruma Nácar. El mensual de Bruma Nácar vence el 28 de febrero a las 09:00 UTC, último día disponible. Al conservar el ancla del día 31, el siguiente vencimiento es el 31 de marzo a las 09:00 UTC, también tras reanudar el trabajo de febrero. El permiso permite continuar la evaluación de descarga del repositorio en Bruma Nácar. Para Orla Junco y para el otro repositorio se requiere un permiso propio del origen dentro de la investigación.
- **Evidencia observable.** El historial permite comprobar empresa, fuente, vencimiento, reanudación y etiqueta de credencial sin exponer su valor. Las decisiones de permiso identifican empresa y repositorio, incluso cuando ambas investigaciones comparten el recurso.

**Estado de la regla mensual.** La sección 2.4 establece el mes calendario y presenta la conservación del día ancla original como propuesta de implementación. La etapa 4 incluye conservar el ancla en su criterio de aceptación. El vencimiento de marzo expresa esa expectativa.

## A06 — Detección de recursos repetidos, modificados y nuevos

- **Precondiciones.** El ciclo del 1 de febrero de 2027 a las 09:00 UTC ya registró dos recursos y sus fragmentos indexados. Se comparan únicamente los datos observados en el inventario.
- **Datos.** El 2 de febrero a las 09:00 UTC, la `Ficha de horarios` vuelve con el mismo fragmento relevante «Recepción a las 09:00» y una nueva fecha de consulta. La `Ficha de contacto` vuelve con el mismo identificador y un fragmento que cambia el contacto descrito de «Equipo Norte» a «Equipo Sur». Aparece por primera vez la `Ficha de visitas`, con fecha de publicación informada del 15 de enero de 2027.
- **Acción.** Comparar las observaciones del segundo ciclo con las del primero y revisar las fechas y eventos que produce el monitor.
- **Resultado esperado.** En la `Ficha de horarios` se actualiza la última observación y se conserva la fecha del último cambio relevante. El mero cambio de fecha de consulta genera cero solicitudes de análisis. En la `Ficha de contacto` se registra un cambio relevante en la evidencia indexada y se conserva la observación anterior. En la `Ficha de visitas`, la primera detección es el 2 de febrero y la publicación informada sigue siendo el 15 de enero. Se registran un cambio y una novedad como entradas para el análisis posterior, sujeto a permisos, límites y presupuesto.
- **Evidencia observable.** El inventario muestra un recurso repetido, uno cambiado y uno nuevo, con las fechas separadas. El historial permite cotejar los dos fragmentos de contacto y verificar que el cambio puramente operativo en horarios no produjo una solicitud de análisis.

**Decisión pendiente del propietario.** Acordar qué diferencias ambiguas cuentan como relevantes, por ejemplo un cambio de tamaño informado o un fragmento truncado. Con solo metadatos se registra la señal y la cobertura disponible. Una huella del archivo requiere haber leído sus bytes.

## A07 — Un recurso con dos procedencias

- **Precondiciones.** Una investigación habilita GitHub y Google Dorks con respuestas ficticias que permiten comprobar la equivalencia del recurso.
- **Datos.** La consulta de GitHub devuelve una referencia publicada por `taller-brisa`. La consulta de Google Dorks devuelve una referencia indexada. Ambas apuntan a `https://guias.taller-brisa.example/ficha`, con el mismo identificador documental `Ficha-17` y revisión `2`.
- **Acción.** Incorporar ambas respuestas y volver a incorporar la segunda con los mismos datos. Para comprobar la deduplicación de avisos, partir de un aviso ya registrado para el hallazgo de esa revisión.
- **Resultado esperado.** Queda un recurso con dos procedencias consultables, GitHub y su consulta, y Google Dorks y su consulta. Reprocesar la segunda respuesta conserva las dos asociaciones. La segunda procedencia de una revisión equivalente genera cero avisos redundantes.
- **Evidencia observable.** Una fila de recurso, dos asociaciones fuente–consulta y el aviso previo, sin un evento adicional para el mismo hallazgo y revisión.

## A18 — Fallos, cobertura parcial y reanudación

- **Precondiciones.** El inventario de una empresa tiene una ejecución completa anterior y una fuente con paginación. Las respuestas de cada variante son ficticias y se comparan desde el mismo estado inicial.
- **Datos.** Las variantes simulan una caída con `503`, una limitación `429` con `Retry-After: 120`, una cuota agotada confirmada por la fuente, una credencial revocada, una lectura interrumpida entre páginas y una respuesta válida sin elementos ni más páginas. Para la lectura interrumpida, la primera página aporta `Ficha-21` y el cursor `pagina-2`. La segunda aporta `Ficha-22` y termina la lectura.
- **Acción.** Procesar cada variante. Para la lectura parcial, reiniciar antes de recibir la segunda página y ofrecerla en la reanudación. Para los fallos transitorios, simular la recuperación del acceso dentro de la política de reintentos.
- **Resultado esperado.** El `503` deja un error transitorio con reintento espaciado y acotado. El `429` respeta al menos 120 segundos antes de reintentar. La cuota agotada y el acceso revocado quedan visibles como causas distintas. La revocación deja pendiente el acceso hasta contar con una credencial válida. En la lectura parcial se persisten juntos la primera página y su cursor, se conserva la fecha de la última ejecución completa y se reanuda desde `pagina-2` sin duplicar recursos. La respuesta válida vacía termina como ejecución completa sin resultados. Todas las variantes conservan el inventario previo.
- **Evidencia observable.** Los registros muestran estado, causa, espera de reintento cuando corresponde, cobertura y último ciclo completo. Antes de reanudar, «lectura parcial» muestra una página registrada y progreso pendiente. Tras reanudar, el inventario incorpora `Ficha-21` y `Ficha-22` una vez cada una. «Sin resultados» muestra cobertura completa para esa consulta y ningún cursor pendiente.

## A21 — Captura histórica y referencia ausente

- **Precondiciones.** La investigación conserva una referencia histórica de Wayback Machine y una observación anterior de otra fuente para la misma URL. Ambas fuentes usan respuestas ficticias.
- **Datos.** La captura de `https://guias.taller-brisa.example/ficha` está fechada el 12 de noviembre de 2026 y su primera detección local es el 3 de febrero de 2027. No se conoce la fecha de publicación. La otra fuente observó la URL el 3 de febrero y el 4 de febrero completa la misma consulta sin devolverla. Como variante, la consulta del día 4 se interrumpe antes de terminar.
- **Acción.** Consultar el inventario al terminar el ciclo del día 4 y comparar el registro histórico con el estado de la fuente que antes devolvió la URL. Repetir la comparación con la variante parcial.
- **Resultado esperado.** La captura acredita lo registrado el 12 de noviembre y se conserva como evidencia histórica. La primera detección local queda en el 3 de febrero y la publicación permanece desconocida. Con una consulta completa se registra la ausencia solo para esa fuente, consulta y ciclo. Con una lectura parcial queda visible que la cobertura se interrumpió. En ambos casos se conserva la última observación confirmada de la fuente y el estado del recurso queda sin nueva evidencia de vigencia, remediación o eliminación.
- **Evidencia observable.** El inventario y el historial distinguen fecha de captura, publicación desconocida, primera detección y última observación. El ciclo completo permite ver que la consulta dejó de devolver la URL. El ciclo parcial muestra hasta dónde llegó la lectura y conserva la evidencia previa.

[Lineamientos y plan de desarrollo, secciones 2, 4–7 y 10](../../LINEAMIENTOS_Y_PLAN.md) · [Alcance de la primera entrega, paso 0.1](alcance.md)
