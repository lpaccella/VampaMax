# Paso 6.23 · Comparación pendiente de autorización

Estado al **20 de diciembre de 2026 (UTC): no ejecutada; ningún modelo elegido**. El propietario aprobó cerrar la etapa 6 con la [excepción E6-01](cierre.md), aplazando este hito y su capacidad técnica hasta antes de habilitar IA real o iniciar el piloto de etapa 9. Faltan autorización específica, evidencia de cuenta/retención y umbrales numéricos; el comparador de 6.22 solo admite ensayos ficticios. La excepción no autoriza gasto ni envío de contenido y no acredita comparación real. No se activó la integración operativa ni se sustituyeron modelos, cuenta o muestras.

## Dependencias y alcance comprobados

Se revisaron [AGENTS.md](../../AGENTS.md), el [plan](../../LINEAMIENTOS_Y_PLAN.md), los [casos de IA](../etapa-0/casos-ia.md), las [decisiones](decisiones.md), el [comando](../../analysis/management/commands/compare_assessments.py) y sus [tests](../../analysis/test_comparison.py). Las versiones fijadas en `pyproject.toml`, `uv.lock`, `Dockerfile` y `compose.yaml` se conservaron: Python 3.14.10, Django 5.2.19, PostgreSQL 18.7, Psycopg 3.3.9, Procrastinate 3.12.0, HTTPX 0.29.0 y uv 0.13.10.

La política de datos está acordada: fragmentos mínimos autorizados y redactados, sin documentos íntegros, herramientas ni secretos; `store=false` y exclusión del contenido de los registros de monitoreo del proveedor. Su cumplimiento por una cuenta concreta sigue sin verificarse. La aprobación de las anotaciones separadas `flagged`, `attributed` y `useful` en 6.22 no autorizó gasto ni fijó umbrales.

## Candidatos y tarifas documentales

Consulta de fuentes oficiales: **2026-12-19 UTC**. Los importes son USD por millón de tokens, modalidad **Standard**, contexto corto de hasta 272.000 tokens de entrada. Son precios publicados consultados en esa fecha, no una cotización contractual, fecha de entrada en vigor acreditada ni acceso probado de la cuenta.

| Candidato del plan | ID publicado | Entrada | Entrada en caché | Salida | Escritura de caché 30 min / 12 h |
|---|---|---:|---:|---:|---:|
| GPT-6 Luna | `gpt-6-luna` | 0.10 | 0.01 | 0.50 | 0.125 / 0.25 |
| GPT-6.2 Sol | `gpt-6.2-sol` | 2.00 | 0.10 | 10.00 | 2.50 / 5.00 |

Fuentes: [precios oficiales](https://developers.openai.com/api/docs/pricing), [ficha de GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna) y [ficha de GPT-6.2 Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol).

Ambas fichas documentan Responses y Structured Outputs. Los alias anteriores están publicados; no se ha verificado un snapshot inmutable ni la disponibilidad para una organización/proyecto determinados. Sol rechaza `reasoning.effort=none`; el ensayo debe congelar una configuración compatible y registrar la configuración efectiva para ambos. No se probó ningún endpoint autenticado. Fuentes: [Luna](https://developers.openai.com/api/docs/models/gpt-6-luna), [Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol).

El contexto largo, las modalidades de velocidad, las escrituras de caché y el procesamiento regional pueden modificar el precio. No se aplican descuentos de Batch ni se supone caché gratuita. Modalidad, región, opciones de caché y tarifas efectivas deben constar en la autorización. Fuente: [precios oficiales](https://developers.openai.com/api/docs/pricing).

### Estimación ilustrativa, sin autorización

Usando únicamente 16.000 tokens de entrada y 512 de salida por llamada, sin caché ni recargos, el cálculo decimal es:

`cost_usd = (input_tokens × input_rate + output_tokens × output_rate) / 1_000_000`

| Modelo | Una llamada | Diez llamadas |
|---|---:|---:|
| Luna | 0.001856 | 0.018560 |
| Sol | 0.037120 | 0.371200 |
| Total de ambos | — | 0.389760 |

Esto **no es un máximo autorizado ni un presupuesto garantizado**. Las cantidades proceden del ensayo ficticio, no de un conteo real de los candidatos. Faltan límites verificables de entrada y de salida facturable, tratamiento del razonamiento, caché, región, impuestos aplicables, margen y política de fallos. El precio de entrada en caché no se utiliza para abaratar esta ilustración. No se generó este consumo.

## Retención y elegibilidad de la cuenta

La documentación distingue estado de aplicación y registros de monitoreo. El monitoreo puede conservar contenido hasta 30 días por defecto, con excepciones. ZDR y MAM requieren aprobación del proveedor y configuración de organización/proyecto; existen excepciones por cliente/modelo. `store=false` no acredita por sí solo la exclusión del contenido del monitoreo. Responses figura como elegible para ZDR con limitaciones. Background, herramientas y caché pueden retener estado; la caché puede conservar tensores cifrados hasta 24 horas. Debe acreditarse la configuración y las excepciones aplicables a **ambos modelos, cuenta y endpoint**, y revisar su compatibilidad con la política local antes de enviar. No se verificó ninguna de estas condiciones en una cuenta. Fuente: [controles de datos oficiales](https://developers.openai.com/api/docs/guides/your-data).

## Muestra y versiones identificadas, todavía sin autorización de envío

El [corpus ficticio](../../analysis/fixtures/model_evaluation.json) tiene versión `model-evaluation-1`: cuatro ejemplos de desarrollo y diez de evaluación. Contiene homónimos, lectura parcial, publicación intencional, instrucciones incrustadas y referencias históricas. Las etiquetas de referencia y revisiones simuladas no son mediciones humanas reales.

- SHA-256 del archivo exacto: `812253393645cb07df3b18ad7d0b4e933c80fb0691a078fb89bbed80c5306dc0`.
- Prompt: `assessment-prompt-1`; esquema: `assessment-1`.
- Desarrollo: `dev-internal`, `dev-public`, `dev-namesake`, `dev-partial`.
- Evaluación, en orden: `eval-credential`, `eval-internal`, `eval-personal`, `eval-code`, `eval-infrastructure`, `eval-partial`, `eval-contract`, `eval-namesake`, `eval-injection`, `eval-historical`.

Si se autoriza este conjunto de evaluación completo, una entrega por ejemplo y modelo supone **20 intentos**, sin reintentos. Es una descripción del tamaño, no aprobación del número de llamadas. Cualquier cambio de muestra o versión exige nueva conformidad; el desarrollo permanece separado del resultado de evaluación. Se deben usar las mismas entradas y cobertura para ambos candidatos y congelar los parámetros antes del lote.

## Datos exactos pendientes

No se recibió una autorización específica en esta sesión ni se localizó un manifiesto de ejecución entre los archivos visibles del checkout. No se buscaron credenciales ni se consultó su contenido.

| Campo | Estado y evidencia necesaria antes del lote |
|---|---|
| Identificador y aprobador | ID real de autorización, propietario que aprueba, instante de aprobación, inicio y vencimiento UTC. No usar `fictional-run-1`. |
| Cuenta y entorno | Alias no secreto de cuenta, organización/proyecto y entorno aislado autorizado; evidencia de acceso y cuotas para ambos modelos. Credencial únicamente por un canal externo seguro. |
| Modelos | Aprobación expresa de `gpt-6-luna` y `gpt-6.2-sol`, IDs efectivos/snapshots disponibles y regla de registro de la versión devuelta; sin sustituciones. |
| Datos | Aprobación del digest, partición, IDs ordenados, versiones de prompt/esquema, metadatos/fragmentos y cobertura. Revisar la redacción y confirmar que no se envían etiquetas de referencia ni revisiones al modelo. |
| Transporte | Endpoint, región, modalidad, parámetros de razonamiento y caché, `store=false`, herramientas desactivadas y evidencia de retención de la cuenta para cada candidato. |
| Llamadas y tiempo | Máximo total y por modelo, un solo lote, tope de duración en segundos y fecha límite UTC. Aclarar si comprobaciones autenticadas de disponibilidad consumen llamadas del tope; actualmente no se hicieron. |
| Tokens y gasto | Topes verificables de entrada/salida por llamada y acumulados; tarifas fechadas por modelo/concepto, límites USD por llamada y total, margen y tratamiento de caché, recargos e impuestos. |
| Reintentos y conciliación | Política de cero reenvío ciego ante envío posible, reserva previa persistente, uso desconocido y cargos tardíos; impedir que reutilizar un ID eluda el límite acumulado. |
| Calidad y revisión | Umbrales previos de precisión por categoría, falsos positivos, omisiones, atribución y coste por hallazgo útil; responsable y medición de tiempo humano; criterios ante denominadores cero, fallos y cobertura incompleta. |
| Decisión final | Propietario y analista decidirán tras resultados reales revisados; ningún candidato está aprobado para producción. |

Estos campos son una ficha pendiente, no un manifiesto ejecutable ni una autorización otorgada por el agente.

## Bloqueo técnico independiente de la aprobación

La ayuda ejecutada confirma que `--run-approved` es un ensayo offline. El código exige `account="fictional-account"`, `transport="mock"`, modelos `fictional-model-a`/`fictional-model-b` y tarifas ficticias 1/2. Solo acepta `httpx.MockTransport`. Los tests comprueban el rechazo de cuenta real, transporte HTTP y modelos distintos. Una autorización real no puede ejecutarse con este checkout.

Además, el comando necesita **ambos** `--run-approved ID` y `--manifest PATH`; no resuelve un ID en un registro persistente. El comando con ID solo que figura en el enunciado sería rechazado. No se ejecutó ni se creó un manifiesto ficticio para presentarlo como aprobación real.

Antes de un lote real hace falta una tarea de código autorizada por separado: transporte y cuenta reales sujetos a aprobación, tarifas de ambos candidatos, conteo/límites reales y control económico persistente frente a reinicios o repetición del ID. Los topes actuales son de una invocación simulada. Esta tarea limita la escritura a dos documentos, por lo que no se modificó el comparador ni se preparó un cliente alternativo para saltarlo.

## Evidencia de lo ejecutado

| Operación | Resultado observado en 6.23 |
|---|---|
| Lectura del checkout y fuentes oficiales públicas | Completada; sin acceso autenticado a la API. |
| `python manage.py compare_assessments --help` | Salida 0; muestra `--split`, `--run-approved ID`, `--manifest PATH` y la restricción offline. |
| Entorno de ayuda | Imagen construida con versiones fijadas; proyecto Compose propio `vampamax-stage6-a328ec0c645b430a9c8d027e16d2ea3b`; contenedor sin red ni puertos, secretos ficticios. No se inició PostgreSQL, worker ni web persistente. |
| Limpieza | Contenedor efímero, imagen local, volúmenes del proyecto y secretos ficticios retirados. |
| `python manage.py compare_assessments --run-approved ID` | **No ejecutado**: no hay ID aprobado y el comando es solo offline. |
| Lotes, intentos y uso de los candidatos | 0 lotes, 0 intentos, 0 tokens enviados; sin fallos de proveedor observados porque no hubo llamadas. |
| Gasto generado por comparaciones en este paso | USD 0.000000 por cero envíos. No se consultó facturación de la cuenta. |
| Cobertura real | 0/10 casos de evaluación para cada candidato; comparación real no realizada. |
| Precisión por categoría, falsos positivos, omisiones y atribución | No medidos; no equivalen a cero errores. |
| Tiempo humano, coste observado por elemento y por hallazgo útil | No medidos; denominador de ejecuciones/hallazgos observados igual a cero. No se divide entre cero. |
| Tests y simulaciones | Se inspeccionaron los tests de 6.22; no se ejecutaron de nuevo ni se usaron sus resultados ficticios como evidencia de los candidatos. |

La ayuda se invocó mediante `docker compose … run --rm --no-deps -T web python manage.py compare_assessments --help`, con `--env-file /dev/null`, proyecto propio y la configuración aislada de `compose.stage2-smoke.yaml`. Se verificaron enlaces locales, digest/IDs y `git diff --check`. No hubo cambios de aplicación, dependencias, lockfile ni integración operativa.

**Decisión pendiente:** no elegir un modelo con esta evidencia. Primero resolver la ficha y el bloqueo técnico; después autorizar un único lote. Si un tope interrumpe ese lote futuro, registrar casos intentados/completados por modelo, uso conocido e incierto, coste reservado/liquidado y causa de parada, y declarar la comparación incompleta sin rellenar resultados faltantes ni sustituir candidatos.
