# Etapa 7 · Acta de aceptación

Fecha de revisión del checkout: **2026-12-21 UTC**, inicio 15:29 UTC. Base `2f6d0f5a320d6c656fb8fc10e9157b4895214b6d` con cambios locales de etapa 7, incluidas las aplicaciones `inbox` y `notifications`, plantillas, scripts y documentación sin seguimiento. Se conservan todos los cambios previos, incluido el plan de etapa 8.

Se cotejaron [AGENTS.md](../../AGENTS.md), el [plan](../../LINEAMIENTOS_Y_PLAN.md), [casos de operación](../etapa-0/casos-operacion.md), [decisiones](decisiones.md), [modelos de análisis](../../analysis/models.py), [aceptación](../etapa-6/aceptacion.md) y [cierre de etapa 6](../etapa-6/cierre.md), README y verificadores. Versiones conservadas: Python 3.14.10, Django 5.2.19, PostgreSQL 18.7, Psycopg 3.3.9, Procrastinate 3.12.0, HTTPX 0.29.0, Fernet y uv 0.13.10.

Huella del checkout técnico: `f9064641e8fa8565e1858cecaa0f2f0aa894213e163b8c6503f780297f8afc35`. SHA-256 de 316 líneas ordenadas `SHA256  ruta\n`, considerando rutas existentes de `git ls-files --cached --others --exclude-standard` con extensiones `.py`, `.html`, `.mjs`, `.sh`, `.yaml`, `.toml`, `.lock`, además de `Dockerfile`, `.python-version` y `processor/Dockerfile`, excluidos `docs/` y `output/`. El paso 7.30 solo cambia documentación.

## Dependencias y evidencia anterior

| Paso | Entrada comprobada | Evidencia y alcance |
|---|---|---|
| 7.26 | [Aceptación de bandeja](../../inbox/test_acceptance.py), [avisos](../../notifications/test_acceptance.py) y [análisis](../../analysis/test_acceptance.py) | Suites presentes y repetidas conjuntamente en 7.30. Los casos con PostgreSQL usan datos ficticios. |
| 7.27 | [Verificador de reinicio](../../tools/check_notifications_restart.sh) | [Registro de 7.29](telegram.md#evidencia-de-a16-y-a17) indica repetición el 21 de diciembre UTC, salida 0 y limpieza. |
| 7.28 | [Verificador Chrome](../../tools/check_inbox_browser.sh), [recorrido](../../tools/inbox_browser.mjs) | Repetición el 21 de diciembre UTC antes del envío real, salida 0 y limpieza según el registro de 7.29. |
| 7.29 | [Ensayo y acta](telegram.md), [verificador](../../tools/check_telegram_delivery.py) | Ensayo sin red aprobado; autorización de un solo intento consumida, recibo real y confirmaciones del propietario desde iPhone con cotejo independiente en PostgreSQL. Ruta temporal retirada. |

Los estados de D7-12 y D7-13 inicialmente pendientes en la matriz de decisiones se resolvieron para el ensayo identificado en `telegram.md`; cualquier nueva entrega o cambio de ruta requiere su propia autorización. No se repiten llamadas reales ni se modifica la exposición en 7.30.

## Resultados de 7.30

Las tres comprobaciones se ejecutaron sobre proyectos Compose independientes con secretos ficticios, bases desechables y sin transporte externo de la aplicación. PostgreSQL 18.7 (180007) comprobado. El acceso inicial al socket Docker desde el sandbox fue denegado; se ejecutaron los verificadores con acceso aprobado a Docker. Los tres finalizaron con código 0 y limpieza de sus proyectos.

| Fecha e intervalo UTC | Comando | Resultado esperado | Observado / cobertura |
|---|---|---|---|
| 2026-12-21 15:29:07–15:30:08 | `bash tools/check_stage6.sh inbox notifications analysis.test_acceptance` | Suites focales, migraciones y PostgreSQL aislado. | **292 tests OK, cero omitidos**, 45.176 s. Clúster `7721779755795730475`, base y usuario `vampamax`, red `none`, volumen exclusivo. Datos y transportes ficticios. |
| 2026-12-21 15:29:07–15:31:19 | `bash tools/check_stage2.sh` | Lock, migración limpia, ausencia de cambios de esquema, regresión y recuperación. | **44 tests etapa 1 OK; 901 Django, 5 omitidos, 896 aprobados**, 88.964 s para Django. `uv lock --check` correcto, PostgreSQL 18.7, `No changes detected`. Worker SIGKILL código 137, misma tarea y fila de cola recuperadas con un resultado y un evento de reintento. Los cinco omitidos requieren el procesador. |
| 2026-12-21 15:29:06–15:32:31 | `bash tools/check_stage5.sh` | Contenido, procesador real aislado, traspaso y recuperación de interrupción. | **83 tests Django de contenido y 23 de procesador OK**, sin omitidos. PDF ficticio, rasterización y OCR local (`spa`, `eng`); aislamiento y límite real de 120.05 s con terminación 137. Recibos concurrentes, aislamiento de intentos, cancelación, limpieza y reinicio de contenido aprobados. Cero OCR externo facturado. |

Resultado focal: todos los casos funcionales de la siguiente tabla pasan, sin bloqueos de regresión. Las pruebas de procesador complementan la regresión estándar y no acreditan servicios externos de IA u OCR.

## Casos funcionales

Fecha de la regresión local: **2026-12-21 UTC**. Comando común `bash tools/check_stage6.sh inbox notifications analysis.test_acceptance`. Las filas describen las aserciones ejecutables; su resultado global figura arriba. Los importes, fuentes, modelos y transporte son ficticios.

| Caso | Esperado y cobertura comprobada por los tests | Fuente |
|---|---|---|
| A04 | Rechazo con inventario disponible y nueva solicitud posible, cero llamadas, reservas y alertas de análisis. | `inbox.test_acceptance` y `analysis.test_acceptance` |
| A06 | Alta y cambio relevante generan una evaluación por versión elegible, repetición sin efectos; revisión v1 preservada, v2 pendiente. | Ambos módulos anteriores |
| A14 | Dos transacciones PostgreSQL compiten por 7 de 10; una reserva, consumo 6, saldo 4, T2 espera. Monitor completa ciclo y único agotamiento con aviso y recibo simulado; cero resúmenes en día sin novedades. | `analysis.test_acceptance`, `notifications.test_acceptance` |
| A15 | Ampliación a 13 o renovación UTC, reanudación única y cargo 7, sin duplicar aviso previo. Revocación sigue bloqueando. | Ambos módulos anteriores |
| A16 | H-17 alta/baja genera alerta y queda pendiente; H-18 media/alta entra en resumen. Un resumen con marca de recibo de H-17, recurso intacto omitido; día siguiente sin alertas ni resumen. | `notifications.test_acceptance`, `inbox.test_acceptance` |
| A17 | Respuesta perdida tras posible salida, un intento, `uncertain`, ningún recibo, cero reenvíos al repetir entrega y ticks. | `notifications.test_acceptance` |
| A20 | Indicios ambiguos y contrato público conservan incertidumbre, razón y evaluación exacta al decidir. | `inbox.test_acceptance`, `analysis.test_acceptance` |
| A21 | Captura histórica y ausencia posterior preservan procedencia y fechas, sin inferir vigencia, borrado o resolución. | `inbox.test_acceptance` |
| A05 y A13 | Regresión de estimación, OCR simulado y conciliación; instrucción incrustada no amplía permiso, saldo ni alcance. | `analysis.test_acceptance` |

## Niveles anteriores independientes

| Fecha UTC | Caso y comando o acción | Resultado esperado | Observado / cobertura y límites |
|---|---|---|---|
| 2026-12-21 15:01:30 | A17 · `bash tools/check_notifications_restart.sh` | Worker interrumpido y recuperado sobre mismo clúster; cero duplicados de entregas confirmadas o inciertas. | Salida 0 y limpieza registrada en 7.29. Un intento por caso, incierto sin recibo; transporte ficticio, PostgreSQL y worker reales. |
| 2026-12-21 14:25:34 | A16 · `bash tools/check_inbox_browser.sh` | Escritorio y ventana móvil, autenticación, sesión vencida, versión histórica, revisión y cotejo PostgreSQL. | Salida 0 y limpieza registrada en 7.29. Chrome local con datos ficticios; no es prueba de dispositivo físico. |
| 2026-12-21, antes de 15:02 | A16/A17 · `python3 -B tools/check_telegram_delivery.py --dry-run` | Autorización inválida bloqueada, consumo único persistente, recibo o estado incierto, replays bloqueados. | Salida 0 según 7.29, una solicitud simulada por escenario y cero reenvíos; ensayo sin red con HTTPX simulado. |
| 2026-12-21 15:06:53 | A16 · `check_telegram_delivery.py --run-approved` con ficha privada autorizada | Único intento para H-17, recibo válido, enlace a v1. | Telegram aceptó y PostgreSQL constató `sent`, `accepted`, recibo y un intento sin reintento. El propietario confirmó recepción. Entrega real de hallazgo ficticio. |
| 2026-12-21 15:06–15:12:48 | A16 · apertura desde Telegram en iPhone, login, cierre, expiración y POST de revisión | Acceso privado HTTPS, evidencia protegida hasta login, retorno a H-17 v1, motivo guardado, v2 pendiente. | Confirmaciones del propietario; QA comprobó TLS desde Mac, sesiones en servidor y SQL/ORM de una revisión v1 y cero v2. Primer aviso de guardado fue prematuro; la segunda comprobación acreditó persistencia. Sin observación directa de clics por QA ni recarga del historial tras guardado efectivo en el iPhone. |
| 2026-12-21 15:13–15:14 | Reversión de 7.29 | Ruta retirada, base desechable eliminada y registro de consumo preservado. | Serve vacío, sin Funnel, loopback cerrado, enlace inaccesible según propietario, salida 0. HTTPS de Tailscale quedó habilitado por petición del propietario; la aplicación quedó inaccesible por esa ruta. |
| Pendiente, etapa 9 | A22 · restauración según [casos de operación](../etapa-0/casos-operacion.md) | Reinstalación y cotejo integral, incluidos avisos y cero duplicados. | Sin ensayo de restauración en etapa 7. Política definitiva de retención y borrado pendiente. |

La evidencia original de entrega, dispositivo y retirada se conserva en [telegram.md](telegram.md). El ID de autorización está consumido. No se ha reproducido la entrega real en 7.30.

## Verificación documental

`git diff --check` y `git diff --no-index --check /dev/null` sobre cada uno de los tres documentos nuevos, sin errores de espacios. Se comprobaron 65 enlaces relativos y sus anclas en los seis archivos autorizados; se corrigió el ancla histórica de etapa 6 en README. La huella técnica se recalculó al terminar y permaneció idéntica.
