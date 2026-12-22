# Etapa 8 · Matriz inicial de aceptación

**8.1 · 2026-12-21 UTC.** Todas las pruebas de esta matriz son futuras y usan datos y transporte ficticios. Las rutas en código indican dónde se prevé guardar cada prueba. Los responsables se indican por función. El [registro de decisiones](decisiones.md) delimita la evidencia anterior, las autorizaciones y E6-01.

Los seis casos principales proceden de los [casos de inventario](../etapa-0/casos-inventario.md) y del [plan de consultas](../../LINEAMIENTOS_Y_PLAN.md#stage-8-query-management). A14 y A15 repiten los [casos de presupuesto](../etapa-0/casos-ia.md) con dos fuentes. Todas las fechas y horas de los ejemplos se expresan en UTC.

| Caso | Escenario | Dato ficticio | Resultado observable | Paso y prueba prevista | Evidencia requerida | Responsable | Estado |
|---|---|---|---|---|---|---|---|
| A01 | Atribuir una referencia de tercero y contrastar un homónimo | Una ficha de `taller-brisa` identifica a Bruma Nácar y enlaza `bruma-nacar.example`. Un club solo comparte el nombre. | La ficha externa queda asociada por el enlace y la mención. El publicador sigue siendo tercero. El club queda sin confirmar y la asociación no concede permiso. | 8.20 y 8.67 · `inventory/test_multisource_companies.py` | Detalle privado y registros de ambas referencias con publicador, empresa, indicios, confianza y decisión de permiso separados. | Backend y QA | Pendiente |
| A02 | Ejecutar literal y plantilla en inventario inicial y seguimiento | Google Dorks simulado, dos dominios y los textos exactos de [consultas](#consultas-y-consumo). | Literal intacta y expansión exacta sin añadir `site:`. Vista previa sin llamadas. Una entrada con dos procedencias en ambos ciclos. | 8.86–8.90 · `inventory/test_query_library_acceptance.py` | Cotejo de vista previa, original y efectivo en `SearchRunQuery` y texto recibido por el lector. Contadores y cálculo con tarifa conocida y desconocida. | Frontend, backend y QA | Pendiente |
| A03 | Aislar calendarios, consultas, credenciales y permisos | Bruma Nácar mensual con GitHub y GitLab. Orla Junco cada 24 h con GitHub y Postman. Plantilla compartida y dos credenciales ficticias distintas. | Interrumpir Bruma en febrero no frena a Orla. Solo Bruma tiene permiso revocable para `taller-brisa/fichas`. Editar o desactivar en Bruma conserva Orla y el historial. | 8.67 · `inventory/test_multisource_companies.py` y 8.90 · `inventory/test_query_library_acceptance.py` | [Calendario](#calendario-y-permisos), historial por empresa y fuente, permisos y activaciones. Cero lecturas de selecciones deshabilitadas o incompatibles. | Backend, frontend y QA | Pendiente |
| A07 | Repetir un hallazgo por otra fuente y por otra consulta | GitHub y Google Dorks devuelven la misma URL de la [ficha](#consultas-y-consumo), `Ficha-17`, revisión 2. Ya existe un aviso. Repetir la segunda entrega y variar la revisión. | Una entrada lógica, dos asociaciones fuente–consulta y cero avisos adicionales para la revisión equivalente. La revisión distinta conserva historia propia. | 8.68 · `inventory/test_multisource_provenance.py` y 8.90 · `inventory/test_query_library_acceptance.py` | Interfaz autenticada y ORM con ambas evidencias y textos. Comparar eventos y resumen antes y después de repetir. Repetir el conteo con dos consultas de una fuente. | Backend y QA | Pendiente |
| A18 | Recuperar una fuente sin detener otra ni perder inventario | Ciclo completo previo. Simular 503, 429 con espera de 120 s, cuota agotada, revocación, caída tras `Ficha-21` y final vacío válido por separado. | Reintento acotado del 503 y espera mínima de 120 s para 429. Cuota y revocación tienen causas distintas, sin llamadas en pausa. El vacío termina completo. La segunda fuente continúa. | 8.69 · `inventory/test_multisource_recovery.py` y 8.93 · `tools/check_stage8_restart.sh` | Reloj, intentos, motivos y cobertura. Verificar [avance y reanudación](#avance-y-reanudación) en PostgreSQL y el ensayo de reinicio por separado. | Integraciones, operaciones y QA | Pendiente |
| A21 | Contrastar captura histórica y ausencia posterior | Wayback Machine captura la ficha el 2026-11-12. Primera detección y observación por otra fuente el 2027-02-03. Esa consulta del 2027-02-04 termina completa sin la ficha o se interrumpe. | Publicación desconocida. Solo la consulta comparable completa registra ausencia en su fuente y ciclo. La parcial conserva el avance. Ambas mantienen la última observación sin concluir vigencia, retirada ni remediación. | 8.70 · `inbox/test_multisource.py` | Detalle autenticado de la versión elegida con fechas separadas, historial y cobertura de ambas variantes. Denegación del detalle de otra empresa. | Frontend y QA | Pendiente |
| A14 · Regresión | Disputar saldo y continuar el monitor durante la espera | Dos trabajos de fuentes distintas con 10 disponibles y 7 requeridos por cada uno. Variante concurrente de 8.91 con 6 por trabajo. | Una sola reserva. El segundo espera sin llamadas. Otro ciclo guarda referencias y se genera un único aviso por episodio pese a comprobaciones repetidas. | 8.91 · `analysis/test_multisource_budget.py` y 8.92 · `notifications/test_multisource_budget.py` | Dos conexiones PostgreSQL independientes sincronizadas, [libro de movimientos](#presupuesto-compartido), cola, inventario, bandeja y evento único. Cero envíos reales. | Backend y QA | Pendiente |
| A15 · Regresión | Reanudar al renovar o ampliar el presupuesto | Desde 6 consumidos de 10 y un trabajo pendiente de 7, renovar a 10 el mes UTC siguiente o ampliar a 13 en el mismo mes. | En cada variante se reanuda una sola vez la versión vigente y permitida. Renovar deja 3 y conserva los 6 históricos. Ampliar deja 0. Si se revoca el permiso, espera sin llamadas. | 8.92 · `notifications/test_multisource_budget.py` | Reloj controlado y disparos repetidos durante y después. Por variante elegible, una reserva, un cargo y una evaluación. Cotejar períodos, permisos y cola sin pérdidas ni duplicados. | Backend y QA | Pendiente |

## Consultas y consumo

Elegir `bruma-nacar.example` entre dos dominios de Bruma. Usar los siguientes textos en A02 y el resultado común en A07.

- Literal `"Bruma Nácar" "guía pública"`
- Plantilla `"{empresa}" "{dominio}" "guía pública"`
- Expansión `"Bruma Nácar" "bruma-nacar.example" "guía pública"`
- Resultado común `https://guias.taller-brisa.example/ficha`

En 8.86, con dos consultas, dos páginas por consulta y una operación por página, esperar 4 llamadas por ciclo. Cada 6 h durante 30 días son 480 llamadas, el 48 % de 1.000 y 4,80 USD ficticios a 0,01 USD por llamada sin franquicia. Repetir con cuota y tarifa desconocidas y comprobar que cada componente aparece como `Unknown` con motivo. En 8.90 contrastar dos fuentes de capacidades distintas y verificar que la vista previa deja transporte, cola y consumo en cero.

## Calendario y permisos

Bruma vence el 31 de enero, 28 de febrero y 31 de marzo de 2027 a las 09:00 UTC, incluso tras reanudar febrero. Orla vence cada día a las 15:00 UTC desde el 31 de enero. Cotejar las etiquetas ficticias `GitHub de Bruma` y `GitHub de Orla`. Exigir permiso propio para Orla y para otro repositorio del mismo publicador en Bruma.

## Avance y reanudación

Según el [contrato del conector](../etapa-3/contrato-conector.md), confirmar juntos la primera página y el cursor `pagina-2`. Verificar que la interrupción conserva el inventario y la fecha del último ciclo completo sin registrar ausencias. Tras reanudar desde el cursor, comprobar una sola instancia de `Ficha-21` y de `Ficha-22`, cobertura completa y cursor vacío.

## Lote inicial de una fuente nueva

**8.71 · Backend y QA · Pendiente.** En `analysis/test_new_source_batch.py`, añadir una segunda fuente con dos páginas a una empresa que ya aprobó la primera. Cotejar la estimación propia, el inventario consultable tras rechazar y cero llamadas, cargos o trabajos nuevos de análisis. Pedir otra estimación y comprobar versiones congeladas y encolado único de los elegibles al aceptar. Tras completar la línea de base, verificar una novedad incremental sin heredar permisos de otro origen.

## Presupuesto compartido

En A14, reservar 7 deja 3 disponibles. Liquidar 6 devuelve 1 y deja 4. En la variante independiente de 8.91, reservar 6 de 10 deja 4 **antes** de liquidar. Verificar cargo único pese a repetición, devolución del excedente, reversión antes del envío y retención ante envío incierto sin alterar la cuota de consultas. En 8.92 un nuevo episodio de agotamiento sí puede producir otro aviso.

## Evidencia para el cierre

En 8.72 registrar por fuente la revisión documental, simulación, acceso real, cobertura y coste o excepción aprobada. En 8.93–8.95 separar reinicio, Chrome local, aceptación focal, regresión general y procesador. Registrar por prueba fecha UTC, comando, resultado, código de retorno, omisiones y referencia depurada. En 8.96 revisar los enlaces y las aprobaciones. Ninguna simulación acredita acceso real ni resuelve E6-01.
