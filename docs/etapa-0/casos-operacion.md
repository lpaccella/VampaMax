# Casos de aceptación de Telegram y operación

Los mensajes, enlaces, horarios y registros son ficticios. Las horas del resumen y el criterio de alto riesgo usados en los ejemplos son supuestos de prueba. Telegram es el único canal externo acordado. Tailscale Serve es una opción de acceso privado desde el móvil y su elección queda pendiente.

El stack de referencia incluye Python 3.14, Django 5.2 LTS con plantillas, PostgreSQL 18 con Psycopg 3, Procrastinate 3.x y Docker Compose sobre Linux. Los casos de avisos corresponden a la etapa 7 y el de restauración al piloto de la etapa 9.

## A16 — Alerta de alto riesgo, resumen y día sin novedades

**Precondiciones.** La cuenta de prueba tiene un destinatario de Telegram configurado. En un ciclo posterior al lote inicial, Bruma Nácar registra dos novedades. `H-17` alcanza el criterio de alto riesgo supuesto para la prueba al finalizar su evaluación preliminar. `H-18` queda por debajo de ese criterio. Un recurso anterior sigue sin cambios. Para el ejemplo, el resumen se programa a las 18:00 en `Europe/Paris`.

| Variante | Acción | Resultado esperado | Evidencia observable |
|---|---|---|---|
| Alerta de alto riesgo | Finalizar la evaluación de `H-17` antes de la hora del resumen. | Se envía la alerta inmediatamente después de detectar y analizar el hallazgo. La revisión humana queda pendiente. | La hora del evento se coteja con la finalización del análisis. El mensaje de prueba dice «Bruma Nácar · H-17 · Posible exposición de alto riesgo. Revisar en VampaMax» e incluye un enlace privado. |
| Resumen con novedades | Llegar a las 18:00 con las dos novedades y con la alerta de `H-17` ya enviada. | Se envía un resumen diario que identifica `H-17` como ya alertado e incluye `H-18` como novedad. El recurso anterior sin cambios queda fuera. | El mensaje de prueba dice «Bruma Nácar · 2 novedades. H-17: ya alertado. H-18: novedad. Abrir bandeja» e incluye un enlace privado. El historial distingue el resumen de la alerta inmediata. |
| Día sin novedades | Completar los ciclos del día siguiente sin altas ni cambios relevantes y llegar a la hora del resumen. El presupuesto permite continuar. | Se guarda silencio. Hay cero alertas y cero resúmenes. La excepción acordada para un evento de agotamiento se verifica en A14. | Ejecuciones completas sin novedades y cero eventos de alerta o resumen para ese día. |
| Enlace desde el móvil | Abrir el enlace de `H-17` desde un móvil con acceso al entorno privado. Probar con una sesión válida de Django y con la sesión cerrada o vencida. | La sesión válida abre la vista de `H-17` y su versión en la bandeja. Con la sesión cerrada o vencida, se exige autenticación antes de mostrar la evidencia. Tras autenticarse, se puede abrir el mismo hallazgo y guardar la decisión de revisión. | Se puede cotejar el identificador de la vista con el aviso y verificar que los datos solo aparecen después de autenticar la cuenta. La bandeja conserva la revisión y su motivo. Si se elige Tailscale Serve, el recorrido se comprueba desde el móvil unido a la red privada, con HTTPS y sesión de Django. |

El contenido de Telegram se limita a los datos breves del aviso y al enlace autenticado, sin secretos ni documentos completos. La evidencia se consulta en la bandeja bajo los permisos y las reglas de retención aplicables.

## A17 — Envío de Telegram con resultado incierto

- **Precondiciones.** El evento de aviso `N-17` está registrado para `H-17` y su destinatario. El transporte de prueba permite simular que la solicitud salió, pero la respuesta se pierde por un timeout. Se desconoce si Telegram la procesó.
- **Acción.** Procesar el intento, comprobar el estado que se muestra al operador y repetir el procesamiento del mismo evento después de reiniciar el trabajo.
- **Resultado esperado.** El evento queda visible con estado **entrega incierta** y conserva el intento registrado. Sin confirmación del proveedor queda pendiente de resolución. Repetir el trabajo conserva el mismo evento y el estado incierto, con cero reenvíos a ciegas.
- **Evidencia observable.** El historial muestra `N-17`, el destinatario configurado, la hora y el timeout. El estado visible es «entrega incierta» y el recibo de entrega está ausente. El registro de transporte muestra un intento y cero solicitudes de envío adicionales al repetir el trabajo.

## A14 — Aviso único de presupuesto con el monitor activo

- **Precondiciones.** Se usa el saldo de 0.5. Un presupuesto ficticio de 10 unidades admite una reserva de 7 y deja el trabajo `T2` pendiente. Al conciliar un consumo de 6, quedan 4 unidades disponibles y `T2` sigue necesitando 7. Para el caso de operación, el monitor completa el día sin novedades y Telegram devuelve un recibo para el primer aviso.
- **Acción.** Registrar el agotamiento para el siguiente trabajo, procesar el aviso y volver a comprobar el saldo varias veces durante la misma pausa. Llegar después a la hora del resumen del día sin novedades.
- **Resultado esperado.** Se registra un único evento de agotamiento y se envía un aviso de Telegram. El monitor continúa, `T2` queda pendiente y el día termina sin resumen. Las comprobaciones repetidas durante la misma pausa generan cero avisos adicionales.
- **Evidencia observable.** Hay un evento con su recibo, un ciclo completo del monitor y cero resúmenes para ese día. El mensaje de prueba dice «Presupuesto de análisis insuficiente. Hay análisis pendientes y el monitoreo sigue activo. Abrir VampaMax» e incluye un enlace privado.

## A22 — Reinstalación, restauración y continuidad de avisos

- **Precondiciones.** Se dispone de una copia de la base de datos y de la configuración necesaria para recuperarla en una instalación privada. La copia de prueba contiene dos empresas y un inventario con procedencias, versiones, evaluaciones, revisiones y permisos, incluido uno revocado. Bruma Nácar tiene calendario mensual con ancla en el día 31 y próximo vencimiento el 28 de febrero de 2027 a las 09:00 UTC. Orla Junco tiene un intervalo de 24 horas y próximo vencimiento ese día a las 15:00 UTC. El historial incluye `N-22A` con entrega confirmada, `N-22B` con entrega incierta y un trabajo de monitor pendiente con cursor persistido.
- **Acción.** En el piloto, reinstalar siguiendo la guía y restaurar la copia y la configuración recuperable. Comparar el estado con el registrado al tomar la copia. Abrir la bandeja con la cuenta privada, recuperar el trabajo pendiente y volver a procesar los mismos eventos de aviso tras arrancar los procesos de fondo. Para el evento incierto, repetir con la misma información de entrega que había en la copia.
- **Resultado esperado.** Se recuperan la cuenta privada, las empresas, la configuración de fuentes y consultas, el inventario con sus estados, los permisos con su alcance y revocación, las evaluaciones y las revisiones versionadas. Se recuperan el presupuesto, los trabajos pendientes y el historial de avisos con sus estados y recibos. El monitor retoma el cursor guardado. Se conservan los intervalos, los próximos vencimientos y la zona configurada. Después del 28 de febrero, el calendario de Bruma Nácar vuelve al 31 de marzo a las 09:00 UTC por su ancla y Orla Junco sigue con su intervalo propio. `N-22A` conserva su recibo y `N-22B` sigue visible como incierto. Reprocesar ambos genera cero envíos adicionales.
- **Evidencia observable.** Comparación antes y después de restaurar de empresas, fuentes, procedencias, versiones, permisos, revisiones, presupuesto, cursores, horarios y estados de aviso. El listado de la copia y la instalación recuperada excluye descargas completas y parciales, imágenes rasterizadas y texto extraído temporal. Se conserva la configuración recuperable y, si se usa el cifrado propuesto en el plan, la clave maestra se recupera desde su respaldo separado de la base. Para detectar duplicados, comparar los registros de eventos y los intentos de transporte por destinatario, tipo de aviso y referencia correspondiente (hallazgo y versión, día del resumen o evento de agotamiento). Un nuevo intento tras restaurar para `N-22A` o `N-22B`, incluso si aparece con otro identificador, hace fallar esta comprobación.

## Decisiones pendientes del propietario

| Tema | Estado | Decisión |
|---|---|---|
| Hora y zona del resumen | Pendiente | Elegir la hora diaria y la zona horaria que delimita el día del resumen. |
| Alta prioridad | Pendiente | Fijar qué criterio dispara una alerta inmediata tras el análisis. |
| Primer lote analizado | Pendiente | Aprobar el tratamiento de los avisos del inventario inicial. El plan propone un resumen inicial sin alertas individuales retroactivas. |
| Errores operativos y entrega incierta | Pendiente | Elegir el canal para errores operativos y precisar cómo se resuelve un envío incierto antes de admitir un reintento. |
| Solicitudes de permiso | Pendiente | Decidir el canal para avisar de solicitudes pendientes. La decisión sobre descargar conserva el alcance por empresa y origen. |
| Acceso privado | Pendiente | Elegir el entorno y el acceso desde el móvil, incluida la opción Tailscale Serve. |
| Retención y copias | Pendiente | Fijar la retención de metadatos e historial, el borrado de empresas y la política de copias. Se mantiene la regla acordada de eliminar los temporales tras el procesamiento y excluirlos de las copias. |

[Lineamientos y plan de desarrollo, secciones 2.8–2.10, 4–7, 10 y 11](../../LINEAMIENTOS_Y_PLAN.md) · [Alcance, paso 0.1](alcance.md) · [Casos de IA y presupuesto, paso 0.5](casos-ia.md)
