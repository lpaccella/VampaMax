# Casos de aceptación de permisos, contenido y temporales

Los orígenes, documentos y comportamientos de este archivo son ejemplos ficticios descritos en texto. La evidencia indicada se comprobará en la etapa 5. En las variantes que continúan, se presupone que los demás permisos, límites y condiciones de presupuesto se cumplen.

El stack de referencia del plan incluye Python 3.14, Django 5.2 LTS con plantillas, PostgreSQL 18 con Psycopg 3, Procrastinate 3.x y Docker Compose sobre Linux. Para documentos se proponen pypdf para contar páginas y extraer texto nativo, Poppler para rasterizar páginas autorizadas y Tesseract 5 para OCR local.

## A08 — Permiso único, permanente y revocado

**Precondiciones.** La investigación de Bruma Nácar necesita información adicional a la evidencia indexada para revisar una ficha publicada por un tercero. La ficha pertenece al repositorio `taller-brisa/fichas` de un proveedor compartido. Orla Junco observa la misma ficha en su propia investigación.

| Variante | Acción | Resultado esperado | Evidencia observable |
|---|---|---|---|
| Sin permiso vigente | Solicitar la descarga para Bruma Nácar. Repetir la observación con un origen de atribución incierta. | **Espera decisión.** El trabajo no descarga contenido antes de la autorización. El resto del monitor sigue activo. | Cero solicitudes de descarga a ese origen mientras espera. El aviso muestra URL, origen concreto, motivo y tamaño si se conoce. |
| Permiso único | Elegir «una vez», completar la descarga autorizada y solicitar después otra descarga de la misma ficha. | **Continúa** una vez y el permiso queda consumido. La segunda solicitud **espera una nueva decisión**. | El historial identifica la descarga autorizada y el uso del permiso. La segunda solicitud queda pendiente con cero descargas adicionales. |
| Permiso permanente | Autorizar ese repositorio para Bruma Nácar. Solicitar otra descarga del mismo repositorio en esa investigación. Probar también con otro repositorio del mismo proveedor y con el repositorio original en Orla Junco. | **Continúa** dentro de Bruma Nácar para el repositorio autorizado. Los otros dos accesos **esperan decisión**. | El historial identifica empresa y repositorio en las comprobaciones. Las dos solicitudes fuera de alcance quedan pendientes. |
| Permiso permanente revocado | Revocar el permiso de Bruma Nácar y solicitar otra descarga del repositorio. | **Espera una nueva decisión.** La revocación bloquea accesos posteriores amparados por ese permiso. | Registro de revocación y cero solicitudes de descarga posteriores con el permiso revocado. |
| Rechazo | Rechazar la solicitud de descarga. | **Termina** el intento de descarga. Se conserva la referencia, la evaluación preliminar si existe y sus limitaciones. | Decisión de rechazo registrada y cero solicitudes de descarga para ese intento. |

## A09 — Permisos al cambiar de origen en una redirección

**Precondiciones.** Para este caso, `documentos.bruma-nacar.example` ya se considera un servidor confirmado de Bruma Nácar. Una URL de ese origen redirige a una ficha del tercero `guias.taller-brisa.example`. Cada variante parte del mismo destino, con el estado de permiso indicado.

| Variante | Acción | Resultado esperado | Evidencia observable |
|---|---|---|---|
| Destino sin permiso | Solicitar la descarga al primer origen y recibir la redirección. | **Continúa** hasta el servidor confirmado sin aviso adicional de origen. Al detectar el cambio, **espera decisión** antes de contactar con el tercero. | Una solicitud al primer origen y cero al destino. El aviso pendiente identifica la URL y el origen de destino. |
| Destino autorizado | Autorizar una vez el destino de tercero y reanudar. | **Continúa** al destino después de comprobar el permiso dentro de Bruma Nácar y de aplicar los controles de red y descarga. | El historial relaciona la redirección, la comprobación del permiso para el nuevo origen y el acceso posterior a ese destino. |
| Destino rechazado | Rechazar el permiso pedido para el tercero. | **Termina** el intento de descarga. | Rechazo registrado y cero solicitudes de descarga al destino. |

## A10 — Control de páginas antes de OCR o análisis

**Precondiciones.** Tres PDF ficticios tienen 9, 10 y 11 páginas, están dentro del límite de 100 MB y contienen páginas escaneadas. En estas variantes el total de páginas solo se conoce después de la descarga autorizada. El recuento precede a cualquier invocación de IA u OCR.

| Variante | Acción | Resultado esperado | Evidencia observable |
|---|---|---|---|
| 9 páginas | Contar las páginas y solicitar el procesamiento ordinario. | **Continúa** automáticamente si se cumplen las demás condiciones. Extrae texto nativo primero y aplica OCR autorizado cuando haga falta. | Recuento de 9 y registro de las operaciones posteriores sobre las páginas que correspondan. |
| 10 páginas | Contar las páginas y dejar pendiente la elección. Después, elegir solo las páginas 2 y 4 e incluir el OCR que necesiten. | **Espera decisión** antes del análisis completo o del OCR. Se muestra el consumo estimado y se elimina el temporal durante la espera. Tras la elección, **continúa** con esas páginas, reobteniendo el archivo con permisos vigentes. | Recuento de 10, estimación con OCR previsto, cero invocaciones de OCR e IA mientras espera, y ausencia del temporal. Al continuar, la cobertura registrada identifica las páginas 2 y 4. |
| 11 páginas | Contar las páginas y dejar pendiente la elección. Considerar por separado «analizar todo» y «descartar». | **Espera decisión** y elimina el temporal, con estimación disponible. Si se autoriza el análisis completo, **continúa** tras reobtener el archivo con los permisos vigentes. Si se descarta, **termina** el procesamiento. | Recuento de 11, cero invocaciones de OCR e IA antes de decidir, registro de la elección y evidencia de cobertura o descarte según la rama. |

Para 10 páginas o más, el usuario puede analizar todo, seleccionar páginas o descartar. La autorización de páginas y el permiso de descarga se comprueban por separado. Si al reobtener el archivo ya se consumió un permiso único, la nueva descarga espera el permiso que corresponda.

## A11 — Límite de 100 MB durante la descarga

**Precondiciones.** La prueba describe un flujo de bytes de origen autorizado. Para ilustrar el borde se usa la propuesta de la sección 2.7 de expresar 100 MB como 100.000.000 bytes. El tamaño anunciado puede aportar una señal inicial. El conteo de bytes efectivamente recibidos controla el límite durante la transferencia.

| Variante | Acción | Resultado esperado | Evidencia observable |
|---|---|---|---|
| Exactamente 100 MB | Procesar un tamaño anunciado de 100.000.000 bytes y un flujo que termina exactamente en ese valor. | **Continúa** a la siguiente comprobación de procesamiento. | Total medido de 100.000.000 bytes y descarga completa dentro del umbral. |
| Mayor de 100 MB con tamaño conocido | Evaluar una referencia cuyo tamaño anunciado es de 100.000.001 bytes. | **Espera decisión** antes de descargar automáticamente el cuerpo. | Tamaño mostrado, estado pendiente y cero bytes del cuerpo descargados. |
| Sin tamaño anunciado, dentro del límite | Procesar una respuesta sin `Content-Length` cuyo flujo termina en 80.000.000 bytes. | **Continúa** al terminar la transferencia dentro del límite, comprobando el total durante la lectura. | Tamaño inicialmente desconocido y total medido de 80.000.000 bytes al completar el flujo. |
| Sin tamaño anunciado, supera el límite | Procesar una respuesta sin `Content-Length` cuyo flujo alcanza el umbral y ofrece más datos. | **Termina** la descarga automática al detectar el exceso. Mantiene la escritura dentro del límite y elimina el parcial. El recurso **espera decisión** sobre el tamaño. | Cancelación por exceso de bytes, máximo escrito dentro del umbral, parcial eliminado y cero invocaciones de extracción, OCR o IA para ese intento. |

## A12 — OCR autorizado y cobertura de PDF problemáticos

**Precondiciones.** Las muestras son PDF ficticios dentro de 100 MB. Salvo la variante de 10 páginas, caben dentro del umbral automático de páginas. El procesamiento examina primero el texto nativo. La cobertura se registra según lo que se haya podido leer.

| Variante | Acción | Resultado esperado | Evidencia observable |
|---|---|---|---|
| Escaneado de 3 páginas con OCR autorizado | Comprobar que las páginas carecen de texto nativo utilizable y procesarlas con OCR. | **Continúa** con OCR en las páginas autorizadas que lo requieran. | Registro de método por página y del resultado del OCR, con calidad baja visible si ocurre. |
| Escaneado de 10 páginas con decisión pendiente | Contar páginas y solicitar análisis. | **Espera decisión**. Las páginas escaneadas quedan sin OCR durante la espera. | Recuento de 10, estimación y cero invocaciones de OCR o IA mientras espera. |
| PDF mixto con una página ilegible | Extraer el texto nativo de la página 1 y aplicar OCR autorizado en las páginas 2 y 3. La página 3 sigue ilegible. | **Continúa** con la lectura permitida y **termina con cobertura parcial** por la página ilegible. | Página 1 con texto nativo, página 2 leída por OCR y página 3 marcada como ilegible. La cobertura visible es de dos páginas de tres. |
| PDF corrupto que no puede abrirse | Intentar la lectura en el extractor. | **Termina con fallo de lectura**. | Estado de fallo por archivo corrupto, cobertura sin páginas leídas y temporales eliminados. |
| PDF protegido sin acceso habilitado | Intentar la lectura y detectar la protección. | **Termina sin lectura**. La protección queda visible como causa. | Estado de documento protegido, cero páginas leídas, cero invocaciones de OCR y temporales eliminados. |

## A19 — Limpieza normal, tras cancelación, fallo y reinicio

**Precondiciones.** Cada variante parte de un trabajo ficticio autorizado. Para comprobar la limpieza se puede identificar en el área temporal el PDF completo o parcial, las páginas rasterizadas y el texto extraído que el trabajo haya generado. Se conserva el estado del trabajo por separado.

| Variante | Acción | Resultado esperado | Evidencia observable |
|---|---|---|---|
| Finalización normal | Completar el análisis de un PDF ficticio. | **Termina** el procesamiento y elimina el archivo, las páginas rasterizadas y el texto temporal. | Al finalizar, el área temporal del trabajo queda vacía. El historial conserva la referencia, las fechas, la huella si se leyeron los bytes y la evaluación redactada. |
| Cancelación | Cancelar durante la transferencia con un parcial presente. Repetir durante la extracción con el archivo completo y texto temporal presentes. | **Termina** el intento cancelado y elimina los temporales de cada variante. | Estado de cancelación y ausencia del parcial o de los artefactos de extracción que se habían observado antes de cancelar. |
| Fallo durante extracción u OCR | Provocar un fallo después de generar artefactos temporales. | **Termina con fallo** y elimina los temporales del intento. | Estado y causa del fallo visibles. El área temporal queda vacía tras el cierre del intento. |
| Reinicio durante extracción | Interrumpir el proceso antes de su limpieza ordinaria y reiniciarlo con el archivo y el texto temporal abandonados. | La recuperación **termina la limpieza** del intento interrumpido. Si se reanuda y hace falta el contenido, **continúa** con una nueva descarga bajo permisos vigentes. Si falta autorización, **espera decisión**. | Se observa el temporal antes del reinicio y su ausencia tras recuperar. El historial conserva el estado del trabajo y muestra la comprobación de permisos antes de cualquier descarga nueva. |

En cada variante se comprueba que archivos, imágenes rasterizadas y texto temporal quedan fuera de volúmenes persistentes, copias de seguridad, logs y colas persistentes. La referencia y el historial siguen disponibles con las limitaciones de lectura que correspondan.

## Decisiones pendientes del propietario

- Definir la evidencia necesaria para considerar confirmado un servidor de la empresa y el procedimiento para validar alias. A09 parte de un servidor ya confirmado como precondición del caso.
- Confirmar los formatos de la primera entrega. El plan propone PDF y PNG/JPEG como primeras muestras y deja por decidir el tratamiento de comprimidos y archivos cifrados.
- Fijar límites adicionales de texto, tokens y tiempo en formatos sin páginas, y los límites absolutos aplicables si se autoriza un tamaño mayor. Confirmar la equivalencia propuesta de 100 MB en bytes para las pruebas de borde.

[Lineamientos y plan de desarrollo, secciones 2.6–2.8, 4–7 y 10](../../LINEAMIENTOS_Y_PLAN.md) · [Alcance de la primera entrega, paso 0.1](alcance.md)
