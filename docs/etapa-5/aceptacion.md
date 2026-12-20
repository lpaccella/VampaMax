# Etapa 5 · Matriz de aceptación

Los resultados de 5.18 aportan evidencia automatizada para los seis casos. El 18 de diciembre de 2026, 5.19 comprobó el recorrido autenticado por HTTP, lo repitió en Chrome local con una sesión nueva y cotejó ambos con PostgreSQL. La [sección de cierre visual](#cierre-visual-en-chrome-local) resuelve la incidencia inicial del navegador integrado. Las menciones a IA expresan un contador esperado de cero.

La [aceptación del inventario](../etapa-3/aceptacion.md) registra un recurso con dos observaciones. El [cierre del monitor](../etapa-4/aceptacion.md) registra A03, A06, A18 y A21 en Chrome y PostgreSQL. Cada intento de contenido deberá seguir vinculado a su empresa, recurso y observación de origen, incluso tras un rechazo o un fallo.

Matriz derivada de los [casos de contenido](../etapa-0/casos-contenido.md). Los criterios aprobados por delegación figuran en las [decisiones de 5.1](decisiones.md).

## A08 — Permiso único, permanente y revocado

**Precondiciones.** La investigación de Bruma Nácar necesita información adicional a la evidencia indexada para revisar una ficha publicada por un tercero. La ficha pertenece al repositorio `taller-brisa/fichas` de un proveedor compartido. Orla Junco observa la misma ficha en su propia investigación.

| Estado inicial o variante | Acción | Resultado esperado | Evidencia observable | Paso que aportará evidencia |
|---|---|---|---|---|
| Sin permiso vigente | Solicitar la descarga para Bruma Nácar. Repetir la observación con un origen de atribución incierta. | **Espera decisión.** El trabajo no descarga contenido antes de la autorización. El resto del monitor sigue activo. | Cero solicitudes de descarga a ese origen mientras espera. El aviso muestra URL, origen concreto, motivo y tamaño si se conoce. | 5.3–5.5 |
| Permiso único | Elegir «una vez», completar la descarga autorizada y solicitar después otra descarga de la misma ficha. | **Continúa** una vez y el permiso queda consumido. La segunda solicitud **espera una nueva decisión**. | El historial identifica la descarga autorizada y el uso del permiso. La segunda solicitud queda pendiente con cero descargas adicionales. | 5.3–5.5 |
| Fallo con permiso único | Simular un fallo antes del registro de contacto y otro después, en intentos independientes. | El primero conserva el permiso. El segundo lo consume y espera nueva autorización para reintentar. | Cero consumos en el primer intento, uno en el segundo y cero contactos de reintento sin nuevo permiso. | 5.4, 5.14 |
| Permiso permanente | Autorizar ese repositorio para Bruma Nácar. Solicitar otra descarga del mismo repositorio en esa investigación. Probar también con otro repositorio del mismo proveedor y con el repositorio original en Orla Junco. | **Continúa** dentro de Bruma Nácar para el repositorio autorizado. Los otros dos accesos **esperan decisión**. | El historial identifica empresa y repositorio en las comprobaciones. Las dos solicitudes fuera de alcance quedan pendientes. | 5.3–5.5 |
| Permiso permanente revocado | Revocar el permiso de Bruma Nácar y solicitar otra descarga del repositorio. | **Espera una nueva decisión.** La revocación bloquea accesos posteriores amparados por ese permiso. | Registro de revocación y cero solicitudes de descarga posteriores con el permiso revocado. | 5.3–5.5 |
| Rechazo | Rechazar la solicitud de descarga. | **Termina** el intento de descarga. Se conserva la referencia, la evaluación preliminar si existe y sus limitaciones. | Decisión de rechazo registrada y cero solicitudes de descarga para ese intento. | 5.3–5.5 |

## A09 — Permisos al cambiar de origen en una redirección

**Precondiciones.** Para este caso, `documentos.bruma-nacar.example` ya se considera un servidor confirmado de Bruma Nácar. Una URL de ese origen redirige a una ficha del tercero `guias.taller-brisa.example`. Cada variante parte del mismo destino, con el estado de permiso indicado.

| Estado inicial o variante | Acción | Resultado esperado | Evidencia observable | Paso que aportará evidencia |
|---|---|---|---|---|
| Destino sin permiso | Solicitar la descarga al primer origen y recibir la redirección. | **Continúa** hasta el servidor confirmado sin aviso adicional de origen. Al detectar el cambio, **espera decisión** antes de contactar con el tercero. | Una solicitud al primer origen y cero al destino. El aviso pendiente identifica la URL y el origen de destino. | 5.6–5.7 |
| Destino autorizado | Autorizar una vez el destino de tercero y reanudar. | **Continúa** al destino después de comprobar el permiso dentro de Bruma Nácar y de aplicar los controles de red y descarga. | El historial relaciona la redirección, la comprobación del permiso para el nuevo origen y el acceso posterior a ese destino. | 5.6–5.7 |
| Destino rechazado | Rechazar el permiso pedido para el tercero. | **Termina** el intento de descarga. | Rechazo registrado y cero solicitudes de descarga al destino. | 5.6–5.7 |

## A10 — Control de páginas antes de OCR o análisis

**Precondiciones.** Tres PDF ficticios tienen 9, 10 y 11 páginas, están dentro del límite de 100 MB y contienen páginas escaneadas. En estas variantes el total de páginas solo se conoce después de la descarga autorizada. El recuento precede a cualquier invocación de IA u OCR.

| Estado inicial o variante | Acción | Resultado esperado | Evidencia observable | Paso que aportará evidencia |
|---|---|---|---|---|
| 9 páginas | Contar las páginas y solicitar el procesamiento ordinario. | **Continúa** automáticamente si se cumplen las demás condiciones. Extrae texto nativo primero y aplica OCR autorizado cuando haga falta. | Recuento de 9 y registro de las operaciones posteriores sobre las páginas que correspondan. | 5.11–5.13 |
| 10 páginas | Contar las páginas y dejar pendiente la elección. Después, elegir solo las páginas 2 y 4 e incluir el OCR que necesiten. | **Espera decisión** antes del análisis completo o del OCR. Se muestra el consumo estimado y se elimina el temporal durante la espera. Tras la elección, **continúa** con esas páginas, reobteniendo el archivo con permisos vigentes. | Recuento de 10, estimación con OCR previsto, cero invocaciones de OCR e IA mientras espera, y ausencia del temporal. Al continuar, la cobertura registrada identifica las páginas 2 y 4. | 5.11–5.13 |
| 11 páginas | Contar las páginas y dejar pendiente la elección. Considerar por separado «analizar todo» y «descartar». | **Espera decisión** y elimina el temporal, con estimación disponible. Si se autoriza el análisis completo, **continúa** tras reobtener el archivo con los permisos vigentes. Si se descarta, **termina** el procesamiento. | Recuento de 11, cero invocaciones de OCR e IA antes de decidir, registro de la elección y evidencia de cobertura o descarte según la rama. | 5.11–5.13 |

Para 10 páginas o más, el usuario puede analizar todo, seleccionar páginas o descartar. La autorización de páginas y el permiso de descarga se comprueban por separado. Si al reobtener el archivo ya se consumió un permiso único, la nueva descarga espera el permiso que corresponda.

## A11 — Límite de 100 MB durante la descarga

**Precondiciones.** La prueba describe un flujo de bytes de origen autorizado. El umbral ordinario aprobado es de 100.000.000 bytes. El tamaño anunciado puede aportar una señal inicial. El conteo de bytes efectivamente recibidos controla el límite durante la transferencia.

| Estado inicial o variante | Acción | Resultado esperado | Evidencia observable | Paso que aportará evidencia |
|---|---|---|---|---|
| Excepción individual vigente | Simular flujos de 200.000.000 y 200.000.001 bytes sin tamaño anunciado. | El primero completa la descarga. El segundo termina al detectar el exceso. | Máximo escrito de 200.000.000 bytes y cero parciales tras el exceso. Si el exceso se anuncia de antemano, cero bytes de cuerpo. | 5.8 |
| Exactamente 100 MB | Procesar un tamaño anunciado de 100.000.000 bytes y un flujo que termina exactamente en ese valor. | **Continúa** a la siguiente comprobación de procesamiento. | Total medido de 100.000.000 bytes y descarga completa dentro del umbral. | 5.8 |
| Mayor de 100 MB con tamaño conocido | Evaluar una referencia cuyo tamaño anunciado es de 100.000.001 bytes. | **Espera decisión** antes de descargar automáticamente el cuerpo. | Tamaño mostrado, estado pendiente y cero bytes del cuerpo descargados. | 5.8 |
| Sin tamaño anunciado, dentro del límite | Procesar una respuesta sin `Content-Length` cuyo flujo termina en 80.000.000 bytes. | **Continúa** al terminar la transferencia dentro del límite, comprobando el total durante la lectura. | Tamaño inicialmente desconocido y total medido de 80.000.000 bytes al completar el flujo. | 5.8 |
| Sin tamaño anunciado, supera el límite | Procesar una respuesta sin `Content-Length` cuyo flujo alcanza el umbral y ofrece más datos. | **Termina** la descarga automática al detectar el exceso. Mantiene la escritura dentro del límite y elimina el parcial. El recurso **espera decisión** sobre el tamaño. | Cancelación por exceso de bytes, máximo escrito dentro del umbral, parcial eliminado y cero invocaciones de extracción, OCR o IA para ese intento. | 5.8 |

## A12 — OCR autorizado y cobertura de PDF problemáticos

**Precondiciones.** Las muestras son PDF ficticios dentro de 100 MB. Salvo la variante de 10 páginas, caben dentro del umbral automático de páginas. El procesamiento examina primero el texto nativo. La cobertura se registra según lo que se haya podido leer.

| Estado inicial o variante | Acción | Resultado esperado | Evidencia observable | Paso que aportará evidencia |
|---|---|---|---|---|
| Escaneado de 3 páginas con OCR autorizado | Comprobar que las páginas carecen de texto nativo utilizable y procesarlas con OCR. | **Continúa** con OCR en las páginas autorizadas que lo requieran. | Registro de método por página y del resultado del OCR, con calidad baja visible si ocurre. | 5.11–5.13, 5.15 |
| Escaneado de 10 páginas con decisión pendiente | Contar páginas y solicitar análisis. | **Espera decisión**. Las páginas escaneadas quedan sin OCR durante la espera. | Recuento de 10, estimación y cero invocaciones de OCR o IA mientras espera. | 5.11–5.13, 5.15 |
| PDF mixto con una página ilegible | Extraer el texto nativo de la página 1 y aplicar OCR autorizado en las páginas 2 y 3. La página 3 sigue ilegible. | **Continúa** con la lectura permitida y **termina con cobertura parcial** por la página ilegible. | Página 1 con texto nativo, página 2 leída por OCR y página 3 marcada como ilegible. La cobertura visible es de dos páginas de tres. | 5.11–5.13, 5.15 |
| PDF corrupto que no puede abrirse | Intentar la lectura en el extractor. | **Termina con fallo de lectura**. | Estado de fallo por archivo corrupto, cobertura sin páginas leídas y temporales eliminados. | 5.11–5.13, 5.15 |
| PDF protegido sin acceso habilitado | Intentar la lectura y detectar la protección. | **Termina sin lectura**. La protección queda visible como causa. | Estado de documento protegido, cero páginas leídas, cero invocaciones de OCR y temporales eliminados. | 5.11–5.13, 5.15 |

## A19 — Limpieza normal, tras cancelación, fallo y reinicio

**Precondiciones.** Cada variante parte de un trabajo ficticio autorizado. Para comprobar la limpieza se puede identificar en el área temporal el PDF completo o parcial, las páginas rasterizadas y el texto extraído que el trabajo haya generado. Se conserva el estado del trabajo por separado.

| Estado inicial o variante | Acción | Resultado esperado | Evidencia observable | Paso que aportará evidencia |
|---|---|---|---|---|
| Finalización normal | Completar el análisis de un PDF ficticio. | **Termina** el procesamiento y elimina el archivo, las páginas rasterizadas y el texto temporal. | Al finalizar, el área temporal del trabajo queda vacía. El historial conserva la referencia, las fechas, la huella si se leyeron los bytes y la evaluación redactada. | 5.10, 5.16–5.17 |
| Cancelación | Cancelar durante la transferencia con un parcial presente. Repetir durante la extracción con el archivo completo y texto temporal presentes. | **Termina** el intento cancelado y elimina los temporales de cada variante. | Estado de cancelación y ausencia del parcial o de los artefactos de extracción que se habían observado antes de cancelar. | 5.10, 5.16–5.17 |
| Fallo durante extracción u OCR | Provocar un fallo después de generar artefactos temporales. | **Termina con fallo** y elimina los temporales del intento. | Estado y causa del fallo visibles. El área temporal queda vacía tras el cierre del intento. | 5.10, 5.16–5.17 |
| Reinicio durante extracción | Interrumpir el proceso antes de su limpieza ordinaria y reiniciarlo con el archivo y el texto temporal abandonados. | La recuperación **termina la limpieza** del intento interrumpido. Si se reanuda y hace falta el contenido, **continúa** con una nueva descarga bajo permisos vigentes. Si falta autorización, **espera decisión**. | Se observa el temporal antes del reinicio y su ausencia tras recuperar. El historial conserva el estado del trabajo y muestra la comprobación de permisos antes de cualquier descarga nueva. | 5.10, 5.16–5.17 |

En cada variante se comprueba que archivos, imágenes rasterizadas y texto temporal quedan fuera de volúmenes persistentes, copias de seguridad, logs y colas persistentes. La referencia y el historial siguen disponibles con las limitaciones de lectura que correspondan.

## Acta 5.19 · 18 de diciembre de 2026

**Primera ejecución: aceptación automatizada y HTTP aprobada; cierre visual pendiente en ese momento.** Se intentó abrir una sesión nueva en `http://127.0.0.1:63570/companies/` mediante el navegador integrado. Su servicio devolvió `The browser access host is unavailable` al crear la pestaña y en dos comprobaciones posteriores. **Último clic verificable de esa ejecución: ninguno.** No se atribuyen al navegador los pasos que siguen. El recorrido equivalente se hizo mediante formularios HTTP autenticados de Gunicorn, con CSRF y una sesión nueva.

### Revisión y entorno

Se probó `HEAD eaa75f8e2a582edaef089a5253d7e13d705a88d2` con los cambios locales de etapa 5 presentes. Para identificar los módulos de contenido, procesador, plantillas de contenido y verificadores de etapa 5 en este checkout, la lista ordenada de sus SHA-256 tiene SHA-256 `75d2054b3f512aee72d8d63a0013e46a730dc09e36108a914ff52b719713ffd8`. No se editó código de aplicación en 5.19.

El proyecto Compose desechable fue `vampamax-stage519-fcddf408c963`. Se construyeron las imágenes actuales de web, worker y dos procesadores, se migró la base y se creó un propietario ficticio. PostgreSQL 18.7 tuvo identificador de clúster `7720604807565676588`, base privada sin puerto publicado y socket compartido. La web se publicó solo en `127.0.0.1:63570`. El worker funcionó sin red y su lector ficticio solo aceptó las dos URL de prueba del repositorio ficticio. Los procesadores quedaron aislados. El PDF de prueba tenía diez páginas, con texto nativo ficticio solo en las páginas 2 y 4. No hubo solicitudes a destinos reales ni datos de producción.

### Recorrido HTTP y cotejo con PostgreSQL

| Paso de interfaz solicitado | Esperado | Observado en HTTP y PostgreSQL |
|---|---|---|
| **Sign in → Companies → recurso inventariado → Request content.** | Vincular la solicitud a la observación de origen y esperar permiso. | `/companies/` redirigió al inicio de sesión. El formulario llevó al catálogo autenticado, al recurso #1 y a la procedencia #1. La solicitud #1 quedó `pending`, con intento #1 y aviso «Awaiting an owner decision». El lector ficticio aún no tenía contactos. |
| **Allow once.** | Un contacto autorizado, recuento de diez páginas y espera de elección sin temporal. | El permiso #1 se usó en el evento #2. El salto #1 registró acceso y HTTP 200. La decisión de páginas #1 mostró diez páginas y «The temporary file was removed». El intento #1 terminó con causa `awaiting_pages`. |
| **Select 2 and 4 → Save page decision.** | Guardar solo las páginas elegidas y esperar un nuevo permiso para reobtener. | La decisión #1 quedó `select`, rangos inclusivos `[[2,2],[4,4]]`, y creó el intento de reobtención #2. El enlace de historial de permisos mostró de nuevo «Awaiting an owner decision». |
| **Download permission and history → Allow once → abrir cobertura del recurso.** | Revalidar antes del segundo contacto y mostrar cobertura exacta. | El permiso #3 se usó en el evento #4. El salto #2 registró acceso y HTTP 200. El intento #2 terminó `complete`. El historial del recurso mostró selección `2, 4`, cobertura `2 of 10 pages read` y estado `Partial coverage`. El registro de cobertura identifica únicamente las páginas 2 y 4, ambas leídas por texto nativo. |
| **Otra procedencia → Request content → Reject request.** | Conservar la referencia sin descargar. | La solicitud #2, vinculada a la procedencia #2, terminó `rejected` mediante el evento #5. Su intento #3 quedó `rejected`, con un salto sin acceso ni código HTTP. El contador de contactos ficticios permaneció en **2**, los dos ya autorizados para la solicitud #1. Se produjeron **cero descargas tras el rechazo**. |

Las consultas directas a PostgreSQL confirmaron las asociaciones solicitud–empresa–recurso–procedencia: `#1 → 1/1/1` y `#2 → 1/1/2`. Confirmaron también los intentos `#1 complete`, `#2 complete`, `#3 rejected`, los cinco eventos de permiso y el enlace `PageDecision #1 → refetch #2`. El intento #2 conservó `page_count=10`, `pages_read=2`, `partial=true` y los dos números de página exactos. El intento #3 careció de evento de acceso. Los marcadores de texto ficticio de esas páginas aparecieron cero veces en los checkpoints y en los argumentos de la cola. Tampoco aparecieron en los logs legibles de web y worker; los dos procesadores usan un controlador de logs que no permite lectura de vuelta.

### Evidencia por caso y límites

| Caso | Evidencia automatizada de 5.18 y focalizada | Evidencia adicional de 5.19 |
|---|---|---|
| A08 | `content.test_permissions` cubre espera, permiso único, alcance permanente, revocación y rechazo. `content.test_acceptance` comprueba cero contactos mientras espera y que el monitor de otra empresa completa un ciclo. | Solicitud #1 esperó, consumió dos permisos únicos separados y la solicitud #2 se rechazó sin nuevo contacto. |
| A09 | Las pruebas de redirección de contenido y el verificador de etapa 5 comprobaron autorización antes de contactar con el nuevo origen. | No se recorrió una redirección en este ensayo HTTP. |
| A10 | Las pruebas de páginas y procesador comprobaron el umbral y la decisión separada del permiso. | PDF de diez páginas, decisión #1 para 2 y 4, espera de reobtención y cobertura exacta de 2/10. |
| A11 | Las pruebas focalizadas del límite de descarga y el verificador de etapa 5 cubrieron los bordes de 100 y 200 MB. | El PDF ficticio estaba dentro del límite; no se repitieron los bordes en HTTP. |
| A12 | Las pruebas del procesador aislado comprobaron OCR, PDF mixto, protección, corrupción y cobertura parcial. | Las dos páginas seleccionadas se leyeron con texto nativo; no se necesitó OCR en este PDF. |
| A19 | `content.test_cleanup` cubrió cancelación durante streaming y extracción, fallo tras raster y texto, rechazo, limpieza e independencia de otro intento. `tools/check_content_restart.sh` ensayó la interrupción real y la recuperación idempotente. | La espera de páginas indicó la retirada del temporal. El rechazo no dejó contenido en checkpoints ni cola. |

**Regresión reutilizada de 5.18.** Con esta revisión de código, `bash tools/check_stage5.sh` pasó 83 pruebas de contenido y 23 de procesador, además de aislamiento, intercambio y reinicio. Por separado, `bash tools/check_stage2.sh` pasó 44 pruebas de etapa 1 y 356 pruebas Django, con tres omisiones previstas al no montar procesadores en esa suite. El ensayo de reinicio de contenido comprobó artefactos antes del corte, limpieza posterior, nueva comprobación de permisos y repetición sin duplicar historial. Estos comandos no se volvieron a ejecutar en 5.19, que solo cambió esta acta y el README.

**Limpieza de la primera ejecución.** `docker compose down --volumes --rmi local --timeout 5` retiró el proyecto 5.19. Se verificó la ausencia de sus contenedores, volúmenes, red e imágenes locales y se eliminó su directorio temporal con el PDF y secretos ficticios. El recorrido visual que faltaba se completó en el ensayo siguiente.

### Cierre visual en Chrome local

**Aceptación de etapa 5 cerrada el 18 de diciembre de 2026.** La incidencia descrita arriba afectó al navegador integrado. Con autorización del propietario, se repitió el flujo completo en Chrome local 159.0.8154.108 en modo headless, con un perfil nuevo y clics automatizados sobre la página renderizada. La revisión de código fue el mismo `HEAD` y conjunto de módulos identificados arriba. No se modificó código de aplicación entre ambos ensayos.

El proyecto desechable `vampamax-stage519-visual-85d08d3474` construyó las imágenes actuales, migró una base PostgreSQL 18.7 nueva y creó el propietario ficticio #1, empresa #1, recurso #1 y procedencias #1 y #2. El clúster de este segundo ensayo tuvo identificador `7720637067834347563`. La web estuvo solo en `127.0.0.1:63946`; PostgreSQL no publicó puerto y el worker siguió sin red. El PDF ficticio volvió a tener diez páginas, con texto nativo solo en las páginas 2 y 4. El lector local registró cada contacto únicamente después de la comprobación de permiso.

| Clics en Chrome desde el perfil nuevo | Esperado | Observado en Chrome y cotejo final |
|---|---|---|
| **Sign in → Fictional Orchid → Inventory → guide.pdf → Content requests for provenance 1 → Request content.** | El recurso inventariado conserva su procedencia y la descarga espera permiso. | `/companies/` abrió el inicio de sesión y **Sign in** devolvió el catálogo. Se abrieron empresa #1, recurso #1 y procedencia #1. La solicitud #1 quedó pendiente con intento #1. Chrome mostró «Awaiting an owner decision» y el lector tenía **0 contactos**. |
| **Allow once.** | Hacer un contacto, contar diez páginas y esperar selección tras retirar el temporal. | El permiso #1 se consumió en el evento #2 y el salto #1 registró HTTP 200. Chrome abrió la decisión de páginas #1, mostró «10 pages counted» y «The temporary file was removed». El lector tenía **1 contacto**. |
| **Select pages → escribir `2, 4` → Save page decision → Download permission and history.** | Guardar la selección y esperar otro permiso antes de reobtener. | Chrome mostró la selección `2, 4` y luego «Awaiting an owner decision» en el historial del permiso. El lector seguía en **1 contacto**. PostgreSQL guardó la decisión #1 como `select`, rangos `[[2,2],[4,4]]` y `refetch_id=2`. |
| **Renew allow once → Download permission and history → Return to resource.** | Revalidar y mostrar exactamente las páginas leídas. | El permiso #3 se consumió en el evento #4; el salto #2 registró HTTP 200. Chrome mostró el intento #2 con `Partial coverage`, selección `2, 4` y `2 of 10 pages read`. Una segunda sesión nueva de Chrome comprobó que la tabla visible tenía **solo las filas 2 y 4**. PostgreSQL confirmó diez páginas totales, dos leídas, cobertura parcial y método nativo en ambas. El lector tenía **2 contactos**. |
| **Content requests for provenance 2 → Request content → Reject request.** | Rechazar sin acceder al origen y conservar el historial. | Chrome mostró «Request rejected». La solicitud #2 se vinculó a la procedencia #2, el evento #5 registró el rechazo y el intento #3 quedó `rejected`. Su salto no tuvo permiso de acceso ni código HTTP. El lector permaneció en **2 contactos**, por lo que hubo **cero descargas tras el rechazo**. La segunda sesión de Chrome también mostró el intento rechazado en el historial del recurso. |

El cotejo directo en PostgreSQL confirmó `requests #1/#2 → company 1, resource 1, provenance 1/2`, intentos `#1 complete`, `#2 complete`, `#3 rejected`, los cinco eventos de permiso y cero accesos en el intento rechazado. Los marcadores de texto ficticio de las páginas tuvieron cero coincidencias en checkpoints y argumentos de la cola. A08, A10, A12 y A19 reciben además la evidencia visual de este recorrido; A09 y los bordes de A11 mantienen la evidencia automatizada de 5.18 indicada arriba. La regresión y los ensayos de aislamiento, intercambio y recuperación aprobados en 5.18 corresponden al mismo código y se informan por separado del navegador.

**Enlaces y limpieza.** Se revisaron los destinos locales de los enlaces del README y de esta acta. `docker compose down --volumes --rmi local --timeout 5` retiró el proyecto visual. La comprobación posterior encontró cero contenedores, volúmenes, redes e imágenes con su identificador. Se eliminaron también el perfil de Chrome, el PDF, los controles y los secretos ficticios del directorio temporal.
