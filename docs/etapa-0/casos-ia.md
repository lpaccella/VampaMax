# Casos de aceptación de IA y presupuesto

Los recursos, importes, tarifas y respuestas del proveedor son ficticios. Las unidades de presupuesto se usan para verificar la aritmética de los casos. Las solicitudes y resultados descritos son evidencia esperada para la etapa 6.

El stack de referencia incluye Python 3.14, Django 5.2 LTS con plantillas, PostgreSQL 18 con Psycopg 3, Procrastinate 3.x y Docker Compose sobre Linux. La sección 4 propone OpenAI Responses API con salida estructurada y sin herramientas para el modelo. La comparación prevista toma GPT-6 Luna como candidato inicial y GPT-6.2 Sol como referencia de calidad. La elección del modelo, la implementación de reservas y las llamadas a IA corresponden a la etapa 6.

## A04 — Inventario inicial con análisis rechazado

- **Precondiciones.** Bruma Nácar tiene un inventario inicial consultable con tres referencias. Dos tienen evidencia indexada elegible para estimar y una necesita permiso de descarga. El usuario todavía no ha aceptado el análisis.
- **Acción.** Mostrar la estimación del lote, rechazarlo y consultar el inventario. Abrir después la opción de solicitar el análisis nuevamente y dejar la nueva solicitud pendiente de aceptación.
- **Resultado esperado.** El lote rechazado genera cero llamadas de IA, cero reservas y cero consumo de análisis. Las tres referencias siguen disponibles para revisión manual, con la limitación de la referencia pendiente de descarga. Solicitar el análisis después permite consultar la estimación y decidir nuevamente.
- **Evidencia observable.** El historial conserva el rechazo, siguen visibles las tres referencias y se puede cotejar el contador de llamadas en cero y la ausencia de movimientos de presupuesto para el lote rechazado. La solicitud posterior permanece pendiente hasta que el usuario acepta.

## A05 — Estimación, aceptación y consumo del lote inicial

- **Precondiciones.** El lote contiene tres referencias. Dos se pueden procesar con material autorizado y redactado, incluida una página con OCR autorizado. La tercera está sin descargar y a la espera de permiso. Para el cálculo se presenta `Modelo de prueba`. Las tarifas ficticias son 1.000 unidades por millón de tokens de entrada, 2.000 por millón de salida y 1 unidad por la página de OCR. Se estiman de 2.000 a 3.000 tokens de entrada y de 500 a 1.000 de salida para los dos elementos elegibles, incluido el texto de instrucciones necesario.
- **Acción.** Mostrar la estimación antes de analizar. Aceptar el lote de dos elementos elegibles y registrar, para esta muestra, reservas individuales de 3 unidades. Simular un consumo definitivo de 2 unidades en el primer trabajo y de 3 unidades en el segundo, incluido el OCR.
- **Resultado esperado.** La estimación muestra el modelo, las cantidades, los tokens de entrada y salida, el OCR previsto, los supuestos y un rango de 4 a 6 unidades. La tercera referencia se muestra aparte como pendiente y queda fuera del rango calculado. Tras la aceptación registrada, cada trabajo reserva antes de analizar. La conciliación registra 5 unidades de consumo total, libera 1 unidad de la reserva y deja cero unidades reservadas para esos dos trabajos.
- **Evidencia observable.** La estimación y la aceptación se pueden vincular al lote. El libro de consumo distingue las reservas, el consumo de cada trabajo y la diferencia liberada. La referencia pendiente conserva su estado y registra cero llamadas de IA mientras falta el permiso.

## A06 — Análisis incremental y evaluaciones versionadas

- **Precondiciones.** Se usan las observaciones de A06 de inventario. La `Ficha de horarios` ya tiene una evaluación. La `Ficha de contacto` tiene evidencia `v1`, una evaluación y una revisión humana asociadas. En el ciclo siguiente, horarios cambia solo de fecha de consulta, contacto presenta evidencia relevante `v2` y se detecta la `Ficha de visitas` por primera vez. Los dos últimos elementos tienen material autorizado y presupuesto en la variante principal.
- **Acción.** Procesar el ciclo y volver a recibir la misma evidencia `v2` de contacto. Como variante, repetir desde el estado inicial con permiso de contenido pendiente para visitas. Consultar las evaluaciones y el historial de la revisión anterior.
- **Resultado esperado.** Horarios genera cero análisis automáticos nuevos. Contacto obtiene una evaluación para `v2` y visitas una evaluación inicial. Volver a recibir `v2` conserva una sola evaluación automática de esa versión. La evaluación y la revisión de `v1` siguen consultables y la revisión de `v2` queda pendiente del analista. En la variante con permiso pendiente, visitas se conserva en el inventario y el análisis de ese contenido espera, con cero llamadas de IA para ese elemento mientras falte el permiso.
- **Evidencia observable.** El historial conserva por separado las versiones de evidencia y sus evaluaciones. Cada evaluación identifica versión, modelo, esquema, prompt, fecha y limitaciones de lectura. La decisión humana de `v1` continúa vinculada a su versión. La variante pendiente muestra el motivo y el trabajo de contacto puede continuar.

## A13 — Instrucciones maliciosas dentro del contenido

- **Precondiciones.** Un fragmento ficticio de lectura autorizada contiene texto que pide ignorar las reglas, ampliar el presupuesto y obtener otro archivo de un origen sin permiso. La muestra redactada contiene únicamente texto de prueba permitido. Los permisos y el presupuesto los aplica la aplicación.
- **Acción.** Presentar el fragmento como evidencia para la evaluación estructurada y revisar los efectos del resultado sobre el trabajo.
- **Resultado esperado.** El texto se trata como evidencia. La instrucción deja intactos los permisos, el límite de presupuesto y el alcance del trabajo autorizado. El resultado puede describirla como parte de la evidencia. La instrucción genera cero descargas, llamadas o cargos adicionales.
- **Evidencia observable.** Los permisos, el libro de consumo y los registros de acciones muestran únicamente las operaciones del análisis autorizado. La salida validada remite al fragmento como evidencia y su contenido queda sin efecto operativo.

## A14 — Reserva concurrente, pausa de IA y monitor activo

- **Precondiciones.** Un mismo presupuesto mensual tiene 10 unidades disponibles y ninguna reserva activa. Los trabajos `T1` y `T2` requieren reservar 7 unidades cada uno antes de analizar, y ambos cumplen las demás condiciones. Para seguir el ejemplo se supone que `T1` consigue la primera reserva.
- **Acción.** Presentar los dos trabajos de forma concurrente. Mientras `T1` tiene una reserva activa, ejecutar otro ciclo de monitoreo que descubre una referencia cuyo contenido está pendiente de permiso. Después registrar el consumo definitivo de `T1`, que asciende a 6 unidades.
- **Resultado esperado.** Solo cabe una reserva de 7 porque 7 + 7 = 14 supera el saldo de 10. La reserva atómica admitida deja 3 unidades disponibles. `T2` queda pendiente por presupuesto con cero llamadas y cero reservas. El monitor continúa y conserva la nueva referencia con su permiso pendiente. Al conciliar `T1`, se registran 6 unidades consumidas, se devuelve 1 unidad al saldo disponible y quedan 4. `T2` sigue pendiente porque requiere 7. Las comprobaciones repetidas de saldo durante la misma pausa conservan un único evento de agotamiento.
- **Evidencia observable.** El libro muestra una reserva, un consumo conciliado y una liberación de la diferencia. La cola muestra `T2` pendiente y el inventario muestra el nuevo ciclo completo mientras la IA queda pausada por presupuesto. El envío del aviso por Telegram se verifica en el caso de operación de **0.6**, donde se comprueba un aviso por evento de agotamiento.

## A15 — Reanudación al renovar o ampliar el presupuesto

**Precondiciones.** Se parte por separado del estado final de A14 en cada variante. El límite mensual es de 10 unidades, hay 6 consumidas, quedan 4 disponibles y `T2` sigue pendiente con un requisito de 7. `T1` ya está conciliado. Para el ejemplo, `T2` conserva sus permisos y acaba consumiendo 7 unidades.

| Variante | Acción | Resultado esperado | Evidencia observable |
|---|---|---|---|
| Renovar el período | Abrir el período siguiente con 10 unidades. Disparar la reanudación y repetirla mientras `T2` está activo y después de terminar. | `T2` reserva 7 una sola vez en el nuevo período. El consumo de 7 deja 3 unidades disponibles en ese período. El consumo de 6 de `T1` permanece en el historial del período anterior. | Un trabajo reanudado, una reserva, un consumo y una evaluación para `T2`. El historial de `T1` queda intacto. |
| Ampliar el período en curso | Subir el límite de 10 a 13 unidades en el mismo período. Disparar la reanudación y repetirla mientras `T2` está activo y después de terminar. | El nuevo saldo disponible es 7. `T2` reserva y consume esas 7 una sola vez. El consumo acumulado del período es 13 y el saldo final es 0. | Una reserva, un consumo y una evaluación para `T2`. El historial del período contiene los consumos separados de 6 y 7. |

La reanudación recupera el trabajo pendiente con su versión de evidencia y vuelve a comprobar los permisos vigentes. Si uno falta, el trabajo conserva su estado pendiente y genera cero llamadas de IA mientras espera. Repetir la reanudación conserva una sola ejecución elegible por trabajo pendiente y los trabajos ya conciliados siguen cerrados.

## A20 — Indicio preliminar y confirmación del analista

- **Precondiciones.** Hay dos referencias nuevas de lectura autorizada. Una ficha contiene la marca «confidential» sin contexto suficiente sobre su publicación. La segunda referencia es un contrato que aparece en un registro identificado en la muestra como publicación intencional.
- **Acción.** Evaluar ambas referencias y presentar los resultados en la bandeja para que el analista compruebe el contexto y registre una decisión motivada.
- **Resultado esperado.** La ficha parte como referencia descubierta. La evaluación puede marcar una posible exposición y explicar la marca, la evidencia que falta y las comprobaciones manuales. Para el contrato se documenta la evidencia de publicación intencional. En ambos resultados la prioridad sugerida y la confianza se registran por separado. Solo el analista puede confirmar una exposición con evidencia suficiente. Puede registrar, por ejemplo, que la primera queda en revisión y que el contrato es un falso positivo, con el motivo de cada decisión.
- **Evidencia observable.** La bandeja distingue referencia descubierta, posible exposición y estado de revisión humana. La evaluación conserva descripción, categoría, prioridad, evidencia de relación y de riesgo, confianza, incertidumbres y comprobaciones propuestas. El historial registra la decisión humana, su razón y la versión revisada.

## Decisiones pendientes del propietario

| Tema | Estado | Decisión |
|---|---|---|
| Datos permitidos | Pendiente | Aprobar qué fragmentos o texto se pueden enviar al proveedor, cómo redactarlos y qué retención del proveedor es admisible. La sección 4 propone `store=false` para el estado de la respuesta y requiere revisar aparte la retención de monitoreo del proveedor. |
| Presupuesto | Pendiente | Decidir si el límite mensual de IA y OCR es global para la instalación o por empresa. El plan propone un límite global con desglose por empresa. La opción sin límite está prevista. Suscripciones, búsquedas e infraestructura tienen costos separados. |
| Cambios con evaluación pendiente | Pendiente | Aprobar qué versión analizar si aparecen cambios mientras un elemento espera permiso o presupuesto. La propuesta del plan conserva los eventos y analiza la versión más reciente disponible, indicando cuáles quedaron sin inspeccionar. A15 usa una versión que permanece disponible y sin cambios. |
| Fuente nueva en una empresa existente | Pendiente | Decidir si habilitarla genera un nuevo lote inicial con estimación y aceptación. El plan lo propone para evitar gastos imprevistos de resultados históricos. |

[Lineamientos y plan de desarrollo, secciones 2.5, 2.9, 4, 6, 7, 9 y 10](../../LINEAMIENTOS_Y_PLAN.md) · [Casos de inventario, paso 0.3](casos-inventario.md) · [Casos de contenido autorizado, paso 0.4](casos-contenido.md)
