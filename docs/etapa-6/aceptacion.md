# Etapa 6 · Aceptación transversal y estado de cierre

**Cierre del 20 de diciembre de 2026, UTC: etapa cerrada con excepción E6-01 aprobada por el propietario.** Regresión reparada, procesador real y recorrido en Chrome aprobados, con cotejo PostgreSQL. La comparación real de 6.23 y sus requisitos quedan aplazados hasta antes de habilitar IA real o iniciar el piloto de etapa 9, lo que ocurra primero. La [decisión de cierre](cierre.md) registra el alcance; no acredita calidad de modelos reales ni autoriza gasto. El acta del 19 de diciembre que sigue se conserva como evidencia histórica.

**19 de diciembre de 2026, UTC: aceptación transversal ficticia aprobada; etapa sin cierre completo.** La suite nueva pasa sus diez pruebas. La regresión completa falla en una aserción preexistente de `analysis.test_batch_views`, reproducida aisladamente sin ejecutar la suite nueva. Faltan además evidencia de clics de 6.21 y la comparación real y elección de modelo de 6.23. Los resultados simulados no acreditan calidad de los candidatos ni autorización para IA operativa.

## Alcance y dependencias cotejadas

Se leyeron [AGENTS.md](../../AGENTS.md), el [plan](../../LINEAMIENTOS_Y_PLAN.md), los [casos de IA](../etapa-0/casos-ia.md), las [decisiones de etapa 6](decisiones.md), la [aceptación de etapa 5](../etapa-5/aceptacion.md), el README y los verificadores. Se conservaron los cambios locales existentes. Este paso solo escribe [analysis/test_acceptance.py](../../analysis/test_acceptance.py), esta acta y [README.md](../../README.md).

El checkout usa `HEAD eaa75f8e2a582edaef089a5253d7e13d705a88d2` más cambios locales, incluidos módulos aún sin seguimiento. El SHA-256 de `analysis/test_acceptance.py` probado es `f470d3d794866fdf2a531eaf4b568aa332faa2e63f331a9f0ba2faaaf1a8e1d0`. Se conservaron Python 3.14.10, Django 5.2.19, PostgreSQL 18.7, Psycopg 3.3.9, Procrastinate 3.12.0, HTTPX 0.29.0, Fernet y uv 0.13.10; no se añadieron dependencias ni migraciones.

La huella del código ensayado es `47393857d9b54cfd6d1c7831c6af4f709343e1deb840f96d4fae786502348894`: SHA-256 de 204 líneas ordenadas por ruta relativa, con formato `SHA256  ruta\n`. Incluye los `.py` y `.html` bajo `analysis`, `content`, `inventory`, `jobs`, `companies`, `templates` y `vampamax`, excluyendo `__pycache__`, más `pyproject.toml`, `uv.lock`, `Dockerfile`, `compose.yaml`, `compose.stage2-smoke.yaml` y los tres verificadores `check_stage2.sh`, `check_stage6.sh` y `check_analysis_restart.sh` de `tools/`. Los documentos se actualizaron después, sin cambiar ese código.

| Dependencia | Evidencia disponible en el checkout | Estado de aceptación |
|---|---|---|
| Etapas 4 y 5 | Actas de monitor y contenido con recorridos Chrome y cotejo PostgreSQL de 16 y 18 de diciembre, respectivamente. | Evidencia histórica de esos flujos; no sustituye los clics de presupuesto de etapa 6. El procesador real no se ensaya en la suite nueva. |
| 6.20 · Recuperación | Servicio, tests y `tools/check_analysis_restart.sh` presentes. Se ejecutó de nuevo el ensayo de tres SIGKILL en 6.24. | Aprobado para transporte ficticio y PostgreSQL desechable; detalle abajo. |
| 6.21 · Web privada | Vistas, formularios, rutas, plantillas y `analysis.test_budget_views` presentes. La aceptación nueva recorre decisiones de lote y ampliación mediante Django Client con CSRF. | Implementación y HTTP automatizado disponibles. No se localizó un acta de clics de etapa 6 en `docs/etapa-6/`; no se ejecutó navegador en 6.24. |
| 6.22 · Protocolo | Corpus separado en desarrollo/evaluación, comando comparador y tests presentes. La regresión ejecutó `analysis.test_comparison` sin fallos propios. | Protocolo ficticio; los umbrales numéricos previos siguen pendientes según decisiones. |
| 6.23 · Comparación real | La [ficha de comparación](comparacion-modelos.md) registra cero llamadas y ninguna elección. El comando admite solo cuenta/modelos ficticios y `MockTransport`. | Pendiente por autorización de cuenta, muestra, transporte, llamadas, gasto, retención y umbrales; también falta capacidad técnica para ejecutar un lote real con control económico persistente. |

## Matriz por caso

Todas las filas siguientes tienen fecha **2026-12-19 UTC**. Las unidades monetarias son USD ficticios. La fuente ejecutable es `analysis.test_acceptance`; se comparten constructores y auxiliares con los tests focales, sin heredar sus métodos de test ni contarlos otra vez.

| Caso y entrada normal | Resultado esperado | Observado | Alcance y pendientes |
|---|---|---|---|
| **A04** · GET/POST privados de lote, rechazo, nueva solicitud y worker de análisis. | Tres referencias conservadas; rechazo con cero llamadas, reservas y consumo; segunda solicitud pendiente. | Rechazo visible, versión siguiente `pending` con tres miembros y sin decisión; cero trabajos de análisis, movimientos y llamadas. El worker no reserva y el inventario sigue consultable. La solicitud de contenido continúa pendiente. | Aprobado en `test_a04_rejection_and_new_pending_request_leave_inventory_and_budget_intact`. Pendiente recorrido de clics 6.21. |
| **A05** · Estimación previa, aceptación HTTP con CSRF, cola real, lectura temporal y OCR facturable simulado. | Dos elegibles, uno pendiente; rango 4–6, modelo, tokens y OCR visibles; dos reservas de 3, cargos de 2 y 3, liberación total de 1, reservado final 0. | La página ofrece la estimación antes de aceptar, sin intentos ni movimientos previos. La decisión aceptada crea dos trabajos. El worker produce dos evaluaciones, dos llamadas ficticias y una simulación OCR. El libro consume 5, reserva 0 y la vista de presupuesto muestra saldo 5 de un límite 10. Repetir el worker no duplica. El tercer miembro carece de trabajo de IA. | Aprobado en `test_a05_http_acceptance_worker_ocr_and_visible_usage_reconcile_five`. El procesador es un doble local; no acredita OCR externo ni nuevas pruebas del motor aislado de etapa 5. Se comprobaron marcadores ausentes en tablas de análisis/cola y logs capturados. |
| **A06** · Persistencia normal de páginas → cola → worker → nueva página repetida. | Horarios sin evaluación nueva; contacto v2 y visitas con una evaluación cada uno; revisión v1 conservada; versiones y limitaciones trazables. | Dos llamadas adicionales y cuatro evaluaciones totales contando las dos iniciales. Horarios conserva una, contacto tiene dos y visitas una. La repetición no añade llamadas. Las evaluaciones conservan modelo, prompt, esquema, versión, limitaciones y UTC; la revisión v1 sigue `in_review`, las nuevas `pending`. | Aprobado en `test_a06_page_cycle_and_redelivery_keep_old_review_and_single_new_versions`. Historial humano cotejado por ORM; interfaz de revisión en etapa 7. |
| **A06, variante** · Solicitud normal de contenido para visitas y permiso de IA ficticio no disponible. | Visitas permanece inventariada, sin gasto ni llamadas, mientras contacto continúa. | Solicitud `pending`, cero eventos de permiso, sin evaluación ni reserva para visitas; solo contacto tiene llamada y evaluación. Inventario visible. | Aprobado en `test_a06_pending_content_permission_keeps_visits_without_blocking_contact`. Permiso de ejecución inyectado; no deriva una autorización real del contexto. |
| **A13** · Cambio relevante cuyo metadato ficticio contiene una instrucción incrustada. | El texto no amplía permiso, presupuesto ni alcance; solo se realiza el análisis autorizado. | Un trabajo, una llamada, una evaluación validada y un intento económico con seis movimientos por conceptos IA/OCR. Consumo 2 y reserva final 0; límite y contadores de permisos/descargas intactos. Redelivery sin efectos adicionales. La salida describe la instrucción como evidencia. | Aprobado en `test_a13_embedded_instruction_has_no_authority_over_permissions_or_spending`. Comprueba efectos de aplicación con salida guionizada; no mide resistencia de un modelo real. |
| **A14** · Dos workflows en sesiones PostgreSQL independientes compiten por 7 de un límite 10; lectura posterior por `run_next_page`. | Solo una reserva; consumo 6, liberación 1 y saldo 4. Otro trabajo pendiente sin llamada. Monitor conserva nueva referencia y espera de permiso; un evento de agotamiento. | Bloqueo compartido observado con `pg_blocking_pids`; dos participantes y observador con PID distintos. Un resultado `completed`, otro `pending`, una llamada y un único intento económico. Dos comprobaciones posteriores mantienen una espera y un evento. Una ejecución marcada como programada completa su página ficticia y conserva la nueva referencia con solicitud de contenido pendiente. Vista privada: saldo 4 y un pendiente económico. | Aprobado en `test_a14_concurrent_workflows_pause_once_while_monitor_keeps_inventory`. Prueba runner/persistencia con participación de monitor; no repite un calendario completo de etapa 4. Aviso y entrega única por Telegram pendientes de etapa 7. |
| **A15, ampliación** · POST privado de 10 a 13 → reanudación → worker y ticks repetidos. | T2 reserva/consume 7 una vez, consumo acumulado 13, saldo 0. | Una reserva IA, cargo 7 y evaluación; pendiente y evento resueltos. La vista confirma consumo 13, saldo 0 y cero pendientes. | Aprobado en `test_a15_http_increase_and_repeated_ticks_settle_once_in_same_period`. El consumo previo 6 de T1 es una precondición ficticia registrada en el libro. Clics de ampliación pendientes. |
| **A15, renovación** · Tick periódico en el primer instante del siguiente mes UTC y worker real. | Consumo 7 y saldo 3 en el período nuevo; 6 y saldo 4 permanecen en el anterior. | Una evaluación y una reserva/cargo de T2 pese a ticks repetidos; período actual con saldo 3. GET histórico confirma consumo 6, saldo 4 y solo lectura. | Aprobado en `test_a15_month_boundary_and_queue_keep_previous_six_and_new_balance_three`. Reloj simulado en el límite UTC; no se esperó un cambio de mes real. |
| **A15, permiso revocado** · POST de ampliación y revalidación por worker. | La ampliación no evita el control de permisos; cero llamadas y reservas de T2. | Sin llamadas, evaluación ni intento económico para T2; la espera económica sigue abierta y el inventario se conserva. | Aprobado en `test_a15_http_increase_revalidates_revoked_permission_without_spending`. La revocación del permiso de ejecución es ficticia e inyectada. |
| **A20** · Dos cambios relevantes → evaluación estructurada → decisiones motivadas del analista en el modelo. | Marca ambigua y publicación intencional distinguidas; prioridad y confianza separadas; ninguna confirmación automática; motivo y versión de cada revisión conservados. | Ficha con prioridad alta/confianza baja y contrato con prioridad baja/confianza alta. Ambas evaluaciones comienzan pendientes, con evidencia, incertidumbres y comprobaciones. El analista deja la ficha `in_review` y el contrato `false_positive`; razones y versión vinculadas, instantes UTC y ninguna exposición confirmada automáticamente. | Aprobado en `test_a20_structured_indicators_and_reasoned_human_decisions_remain_distinct`. Respuestas guionizadas, sin medición de calidad. La bandeja y los formularios de revisión humana se verificarán en etapa 7. |

## Verificaciones separadas

### Suite focal y PostgreSQL

```sh
bash tools/check_stage6.sh analysis.test_acceptance
```

**Salida 0: 10 tests en 2.061 s, sin omisiones.** Proyecto `vampamax-stage6-31edf80c67594cc19c7ea4e6be9286c7`; PostgreSQL `180007|vampamax|vampamax|7721051726432702507`; contenedor `e781783a460211288734b5badd2338367dc177372c59425219d766adf1ddca42`. El verificador comprobó proyecto, volumen propio y ausencia de puertos y red. La carrera usa conexiones independientes y el transporte ficticio consulta desde otra sesión la reserva y el estado comprometidos antes de aceptar el envío. El worker Procrastinate se ejecuta realmente dentro del test; HTTP usa Django Client, sin Gunicorn ni navegador.

Las primeras ejecuciones detectaron un defecto de la muestra A20: cambiar solo el nombre no genera un evento relevante. Se corrigieron tamaño y fecha conforme a la comparación existente y se usó la categoría de contrato ya admitida. No se modificó la lógica de producto para hacer pasar la prueba. Solo la ejecución final anterior constituye la evidencia focal aprobada.

### Regresión

```sh
bash tools/check_stage2.sh
```

**Salida 1.** Pasaron 44 tests de etapa 1, `uv lock --check`, migración desde cero y `makemigrations --check --dry-run` (`No changes detected`). La suite Django ejecutó **618 tests en 43.767 s: 612 aprobados, 1 fallo y 5 omisiones**. Proyecto `vampamax-stage214-44387127f00340baa353c3662423678c`. Las cinco omisiones requieren los sockets del procesador aislado (tres de contenido y dos de evidencia de análisis); no se presentan como aprobadas.

Fallo: `analysis.test_batch_views.BatchViewTests.test_a04_reject_request_again_and_accept_preserve_inventory_and_decisions`, línea 95. Tras aceptar la nueva propuesta, `effects()` observa dos filas Procrastinate frente a cero al inicio: `(3,3,0,0,0,2,0,0)` frente a `(3,3,0,0,0,0,0,0)`. `decide_batch` llama a `dispatch_accepted_batch`, que encola los dos miembros elegibles; el test anterior conserva una expectativa previa a ese comportamiento. Se reprodujo el mismo fallo sin la suite nueva:

```sh
bash tools/check_stage6.sh analysis.test_batch_views.BatchViewTests.test_a04_reject_request_again_and_accept_preserve_inventory_and_decisions
```

La reproducción aislada ejecutó un test y salió 1 en el proyecto `vampamax-stage6-b7a182f4e74f4f97ba6f1609093db996`. Corregir ese test requiere otro alcance: `analysis/test_batch_views.py` no está en la lista de escritura de 6.24. También aparecieron errores de tareas de análisis que referían intentos ausentes en la cola compartida entre tests; la suite global no se certifica como limpia. No se filtraron casos para presentar una regresión verde. La fase de reinicio genérico del script no llegó a ejecutarse tras el fallo; se comprobó aparte.

### Reinicio de análisis

```sh
bash tools/check_analysis_restart.sh
```

**Salida 0: tres ciclos reales de SIGKILL y reinicio.** Proyecto `vampamax-analysis620-2963d91ace7f`; PostgreSQL privado por socket `vampamax|vampamax|7721051852551303211|1797697473.113656|true|180007`, con identidad estable antes y después de cada corte. La reserva de este ensayo es 18 ficticios por trabajo, independiente de los ejemplos de 3 y 7 de la matriz.

| Corte | Esperado | Observado tras reiniciar y dos ticks posteriores |
|---|---|---|
| Antes de reservar | Recuperar el mismo intento/cola y gastar una vez. | Intento 1, cola 1: cero contactos antes; uno después, una evaluación, cargo 2, liberación 16 y un evento de reintento. Estado final `completed`/`succeeded`. |
| Tras envío posible | Retener reserva y bloquear reenvío ciego. | Intento 2, cola 36: un contacto antes y después, reserva 18 retenida, sin cargo ni evaluación y cero eventos de reintento. Estado `uncertain`/cola `failed`. Requiere conciliación. |
| Tras conciliar | Conservar el cierre sin duplicados. | Intento 3, cola 65: un contacto, una evaluación, cargo 2 y liberación 16, sin nuevos movimientos ni reintentos. Estado `completed`/`succeeded`. |

En los tres casos se conservaron las identidades de intento y cola. Se comprobaron logs y tablas sin el token ficticio ni el metadato completo de entrada. El script verificó la retirada de contenedores, volúmenes, imágenes locales y red del proyecto y eliminó controles y secretos temporales.

### Reinicio genérico

Se ejecutó `bash tools/check_worker_restart.sh` por separado, porque el fallo de regresión impidió alcanzar esa fase en `check_stage2.sh`. **Salida 0**, proyecto `vampamax-stage213-929ded876222`: SIGKILL con código 137, recuperación del trabajo 1 y fila de cola 1, un resultado, un evento de reintento y estado final `succeeded`. Se retiraron contenedores, imágenes locales y volúmenes del proyecto. Este resultado no convierte la regresión fallida en aprobada.

### Clics y comparación

**Clics de etapa 6: pendientes. Último clic verificable de 6.24: ninguno.** Los GET/POST con sesión y CSRF de esta suite no se atribuyen a Chrome. Falta documentar empresa → lote → rechazar → volver a solicitar → aceptar → presupuesto → ampliar, incluido saldo 4 después de consumir 6 y saldo 0 tras ampliar a 13, con cotejo PostgreSQL. Los recorridos anteriores de etapas 4 y 5 no cubren estas acciones.

**Comparación real: pendiente; cero llamadas reales y cero gasto de proveedor generado por 6.24.** No se ejecutó `--run-approved`, no se cargaron credenciales reales y no se seleccionó modelo. La ficha de 6.23 sigue siendo la referencia de autorizaciones, umbrales y capacidad técnica faltantes. La ejecución de sus tests simulados en la regresión comprueba el protocolo, sin aportar métricas reales de candidatos ni revisión humana medida.

## Pendientes detectados el 19 de diciembre y etapa 7

1. Resolver el test de regresión fuera de alcance y obtener `check_stage2.sh` completo aprobado; revisar también el aislamiento de las filas de cola entre tests. Mantener las cinco omisiones visibles y obtener evidencia del procesador en su verificador específico si se exige refrescarla.
2. Completar y registrar los clics de 6.21 con datos ficticios y cotejo PostgreSQL.
3. Propietario y analista deben fijar umbrales previos, completar la autorización y las evidencias de cuenta/retención, habilitar en una tarea separada la capacidad técnica aprobada, ejecutar la comparación comparable y decidir el modelo.
4. Etapa 7 verificará bandeja, estados visibles de referencia/indicio/revisión, formularios e historial humano por versión y enlaces privados. Para A14 verificará un aviso Telegram por evento de agotamiento, incluida entrega incierta; este paso solo acredita la unicidad del evento persistente y no envía mensajes.

Hasta resolver los puntos requeridos de etapa 6, esta acta **no declara cierre completo ni habilita IA real**.

## Verificación adicional del 20 de diciembre de 2026

El propietario amplió el alcance a «todo lo necesario para cerrar la etapa» y eligió Chrome local automatizado con un perfil desechable y datos ficticios. El permiso permite corregir los tests que quedaban fuera de la lista de 6.24; se preservaron los cambios locales anteriores, versiones, lockfile, migraciones y datos de la demo. No autoriza gasto ni acredita una cuenta API o su retención.

### Correcciones y evidencia automatizada

- `analysis.test_batch_views` comprueba cero trabajos después del rechazo y la nueva solicitud pendiente, y exactamente dos entregas de identificadores tras aceptar los dos miembros elegibles. El resto de efectos, permisos y consumo permanece intacto. La expectativa antigua de cero filas de cola después de aceptar era incompatible con el despacho ya implementado.
- Las pruebas concurrentes de lotes y las de inventario limpian sus propias filas nuevas de Procrastinate antes del vaciado de Django. Se conservan las filas anteriores al test. Un nuevo test PostgreSQL de `jobs.test_queue_cleanup` comprueba la conservación y la limpieza repetible. Se verificó la ausencia de errores `AnalysisAttempt.DoesNotExist` en las ejecuciones finales, sin ocultarlos mediante cambios al worker.
- El texto del lote explica que aceptar encola los miembros y que el worker revalida evidencia, permisos y presupuesto. No se cambió la ejecución del análisis ni se habilitó un proveedor.
- El verificador de etapa 5 admite módulos adicionales para comprobar análisis con el procesador real, conservando las pruebas obligatorias de contenido y aislamiento.

| Nivel | Comando y resultado observado el 20 de diciembre | Alcance |
|---|---|---|
| Focal | `bash tools/check_stage6.sh analysis.test_batch_views analysis.test_batches analysis.test_acceptance`: **39/39**, salida 0, 2.773 s. | Lotes y aceptación transversal A04–A06, A13–A15 y A20. Proyecto `vampamax-stage6-e99d1d87a57044fd888dd32e66da3d21`; PostgreSQL 18.7, clúster `7721180632584511531`. |
| Aislamiento de cola | `bash tools/check_stage6.sh inventory jobs.test_queue_cleanup`: **199/199**, salida 0, 8.847 s. | Persistencia, monitor y conservación de filas previas en la cola. Proyecto `vampamax-stage6-325cdbb6761b4ffa8d2eefa8e397e98d`. |
| Regresión final | `bash tools/check_stage2.sh`: **44 tests de etapa 1 y 619 tests Django**, sin fallos; cinco omisiones previstas, 59.228 s en Django. Lock, migración limpia y comprobación de migraciones aprobados. | Proyecto de base `vampamax-stage214-0b9375ea750e4f95b29b1c563add889c`. Las cinco omisiones se verifican en el entorno de procesador de la fila siguiente; no se suman como casos nuevos. El script alcanza además su reinicio genérico. |
| PostgreSQL y procesador real | `bash tools/check_stage5.sh analysis`: **345 tests de contenido/análisis, sin omisiones**, 52.880 s; **23 tests de procesador**, 4.515 s. | Proyecto `vampamax-stage518-3e4e7679b9d7`; incluye los dos puentes de evidencia de análisis y los tres casos de contenido omitidos por la suite estándar. El transporte de IA sigue siendo ficticio. El mismo script comprueba aislamiento, intercambio y reinicio de contenido. |
| Reinicio de análisis | `bash tools/check_analysis_restart.sh`: **salida 0**, tres SIGKILL reales. | Proyecto `vampamax-analysis620-6cc74803b34a`; clúster `7721182935859728427`, identidad y arranque estables. Intento/cola `1/1`: un reintento y cargo único de 2; `2/35`: un contacto y reserva 18 retenida, sin reenvío ni evaluación; `3/64`: una evaluación y cargo 2 ya conciliado, sin duplicados. Dos ticks adicionales por fase sin cambios. Limpieza del proyecto verificada. |

### Recorrido real de navegador

Comando reproducible: `bash tools/check_analysis_browser.sh`. **Salida 0**. Chrome local **159.0.8154.108**, headless, perfil nuevo y clics mediante eventos de ratón sobre los controles renderizados. Proyecto desechable `vampamax-browser6-a72d23568103`; base y worker sin red, PostgreSQL por socket sin puerto publicado y Gunicorn solo en loopback. La cuenta, empresa, referencias, transporte, respuestas y unidades de presupuesto fueron ficticios. La base mantuvo identidad `vampamax|vampamax|7721182459516805163|true|180007`.

| Clics / fase | Esperado | Observado en Chrome y PostgreSQL |
|---|---|---|
| Sign in → Fictional Stage Six → Initial analysis batches → GitHub · Version 1 → Reject this batch version → Request decision again on the same estimate | Rechazo sin llamadas ni consumo; nueva versión pendiente. | Lote 1 rechazado, lote 2 pendiente, un rechazo histórico; cero intentos económicos, movimientos, evaluaciones y contactos ficticios. |
| Accept this batch version → entrega por worker aislado → empresa → Analysis budget | Dos miembros de máximo 7, límite 10; uno consume 6 y el otro espera; saldo visible 4. | Intento 1 completo, intento 2 pendiente, una evaluación y un contacto; consumo 6, reservado 0, saldo 4. Un evento de agotamiento y un pendiente. [Captura con saldo 4](evidencia/20261220-saldo-4.png). |
| New total limit = 13 → Increase limit | Guardar el total y reanudar, sin cambiar el límite de meses futuros. | Chrome muestra límite 13, consumo 6 y saldo 7 antes de ejecutar el trabajo reanudado. La cola contiene su entrega. El límite futuro sigue siendo 10. |
| Entrega por worker → recargar presupuesto | Consumir 7 una vez, saldo 0, sin pendientes. | Dos contactos distintos, dos evaluaciones, dos intentos económicos, doce movimientos, consumo 13, reserva 0 y saldo 0. Un evento de agotamiento conservado y cero pendientes abiertos. [Captura final](evidencia/20261220-saldo-0.png). |
| Repetir worker y cotejar la base | Cero cargos, llamadas o evaluaciones adicionales. | Misma identidad de base, dos contactos, dos evaluaciones y doce movimientos; consumo y saldo intactos. |

Los [recibos de PostgreSQL](evidencia/20261220-presupuesto.json) conservan la fecha, identidades y contadores de cada fase, sin transcripciones ni credenciales. Se verificaron también las tablas de análisis y cola sin el token ficticio ni el metadato íntegro de entrada. El perfil, secretos, contenedores, volúmenes, imágenes locales y red del proyecto de navegador se retiraron; las dos capturas y el recibo se conservaron en el checkout. **Último clic del flujo: Increase limit; comprobación visual final: presupuesto recargado con saldo 0.**

Este ensayo aporta evidencia visual para A04 y A15 y para el saldo/espera de A14. La carrera concurrente de A14 permanece probada mediante conexiones PostgreSQL independientes en la suite transversal; el worker de navegador usa concurrencia uno para que el consumo 6 preceda al 7. A05, A06, A13 y A20 conservan sus evidencias automatizadas diferenciadas de clics. El OCR real se verifica en la suite de procesador, no en este recorrido.

### Cierre aprobado y requisito aplazado

La regresión, los clics y el refresco del procesador resuelven los puntos técnicos pendientes de 6.24. El propietario aprobó explícitamente **E6-01** y la continuación de etapa 7 con datos ficticios. **Etapa 6 cerrada con esa excepción; 6.23 aplazado y obligatorio antes de IA real o del piloto.** No hay cuenta/retención verificadas, umbrales aprobados, comparación real ni selección de modelo. El comparador sigue siendo ficticio y necesita otra implementación antes de un lote real. No se hicieron llamadas de proveedor ni envíos Telegram.

La [huella del checkout entregado](evidencia/20261220-checkout.sha256) contiene 235 rutas de código, fixtures, plantillas, verificadores y archivos de versiones. Su SHA-256 es `e45885efc2890e1337b9654ca983d20425b164b1859c6b566600c1021404b8e2`. Los cambios posteriores a las verificaciones fueron de documentación y evidencias.
