# Alcance de la primera entrega de VampaMax

VampaMax es una aplicación privada de monitoreo y revisión de posibles exposiciones de información de empresas. Este alcance sigue los [Lineamientos y plan de desarrollo](../../LINEAMIENTOS_Y_PLAN.md), versión 1.2.

## Usuario y datos mínimos

Una única cuenta autenticada por instalación gestiona varias empresas o investigaciones. Para crear una empresa se exige **el nombre de la empresa y al menos un dominio conocido**. Cada empresa configura sus fuentes, consultas habilitadas, intervalo de monitoreo y permisos de descarga de forma independiente. El usuario aporta las credenciales requeridas por las fuentes, que se guardan como secretos y se excluyen del análisis de IA, los registros y las notificaciones. (A03)

El dominio inicial sirve como referencia de identidad. La búsqueda también abarca marcas, otros dominios y publicaciones de terceros relacionadas con la empresa. El inventario conserva por separado el publicador, la empresa relacionada, la evidencia de relación y la confianza de la atribución. Una mención o un nombre similar se conserva como indicio. Cuando la atribución del origen es incierta, se aplican los permisos de descarga de terceros. (A01)

## Recorrido

1. **Inventario inicial y seguimiento.** Ejecutar las consultas habilitadas, guardar fuente y consulta de origen, deduplicar recursos conservando sus procedencias, y registrar cobertura y progreso para reanudar ejecuciones parciales. Separar fecha de publicación, primera detección local, última observación y último cambio relevante. Cada empresa elige entre 1, 6, 12, 24 o 48 horas, 1 semana, 15 días o 1 mes calendario. Una captura histórica, una ausencia en resultados o una ejecución incompleta se muestran con su contexto y requieren evidencia adicional para concluir que una exposición sigue vigente, se corrigió o se eliminó. (A03, A07, A18, A21)
2. **Decisión de análisis.** Una vez reunido el inventario inicial, mostrar la estimación de tokens, OCR y costo antes de pedir la aceptación del usuario. Si se rechaza o pospone, el inventario queda disponible para revisión manual y se puede solicitar el análisis más adelante. En el seguimiento, analizar novedades y cambios relevantes sujetos a permisos, límites y presupuesto. Conservar evaluaciones anteriores y dejar los recursos sin cambios fuera de nuevos análisis automáticos. Reservar el costo estimado de cada trabajo de forma atómica y registrar el consumo. Si se agota el presupuesto, el monitor sigue recolectando y deja los análisis pendientes para reanudarlos al renovar el período o ampliar el saldo. (A04, A05, A06, A14, A15)
3. **Evidencia, permisos y extracción.** Examinar primero la información indexada. Si hace falta descargar contenido de un tercero o de un origen incierto, pedir una decisión previa para autorizar una vez, autorizar de forma revocable para ese origen dentro de la investigación o rechazar. Una redirección a otro origen exige comprobar sus permisos. Se pueden procesar automáticamente documentos de hasta 9 páginas y archivos de hasta 100 MB cuando se cumplen los demás requisitos. A partir de 10 páginas se requiere una decisión antes del análisis completo o del OCR. Los archivos de más de 100 MB quedan pendientes de decisión. Extraer primero texto nativo, aplicar OCR cuando haga falta y esté autorizado, y mostrar la cobertura o los fallos de lectura. Eliminar archivos y texto extraído al terminar o fallar, y limpiar temporales abandonados al reiniciar. (A08, A09, A10, A11, A12, A19)
4. **Evaluación y revisión humana.** Distinguir tres estados de evidencia en la bandeja.

   | Estado | Qué acredita |
   |---|---|
   | Referencia descubierta | Una fuente devolvió un recurso relacionado o candidato a estar relacionado con la empresa. Se guarda su procedencia y la evidencia de atribución disponible. |
   | Posible exposición | La evaluación preliminar identifica indicios de riesgo y documenta categoría, prioridad sugerida, confianza, incertidumbres y comprobaciones para el analista. El contenido encontrado se trata como evidencia. |
   | Confirmación humana | El analista examina la evidencia y registra una decisión motivada. Solo su revisión puede confirmar el hallazgo. |

   La bandeja reúne el inventario, las evaluaciones y versiones, los permisos y el historial. Los estados de revisión son pendiente, en revisión, confirmado, falso positivo, descartado o resuelto. Una marca de confidencialidad o un contrato público son indicios que requieren contexto. (A13, A20)
5. **Telegram.** Es el único canal externo acordado. Envía una alerta inmediata tras detectar y analizar un hallazgo de alto riesgo. Un enlace autenticado permite al analista abrir la bandeja desde el móvil. El resumen diario se envía solo si hay novedades e indica cuáles ya se alertaron. El aviso de presupuesto se emite una vez por evento de agotamiento. Los mensajes son breves y excluyen secretos y documentos completos. Una entrega incierta queda visible para gestionar los reintentos y prevenir avisos duplicados. (A14, A16, A17)

## Fuentes previstas

| Fuente | Cobertura prevista |
|---|---|
| GreyHatWarfare | Referencias indexadas de almacenamiento y archivos públicos, según el acceso contratado. |
| Shodan | Información ya indexada de infraestructura y servicios. |
| GitHub | Referencias y contenido público, incluidos resultados de cuentas de terceros y fuera de los releases. |
| GitLab | Proyectos y contenido público dentro de la cobertura comprobada. |
| Google Dorks | Consultas completas y plantillas introducidas manualmente por el usuario. |
| Postman | Recursos públicos relacionados con la empresa, incluidos los de terceros. |
| urlscan.io | Escaneos existentes. |
| Wayback Machine | Referencias y capturas históricas existentes. |

El descubrimiento usa datos existentes. Para Google Dorks se conserva intacta la consulta literal y se registra la consulta que resulta de expandir `{empresa}` y `{dominio}` en una plantilla. Cada fuente requiere comprobar acceso automatizado, cobertura, paginación, cuotas, condiciones y costos con la cuenta prevista. (A02, A07, A18, A21)

## Entrega

- **Primer inventario, etapa 3.** Una búsqueda autorizada con una fuente real deja un inventario navegable, conserva la procedencia al repetir la búsqueda y permite reanudar una lectura interrumpida.
- **Primer flujo de extremo a extremo, etapa 7.** Con esa fuente, un hallazgo autorizado recorre inventario, monitoreo, permisos, extracción cuando corresponde, análisis con presupuesto y revisión humana por enlace autenticado desde Telegram. Se verifican alerta, resumen, día sin novedades, aviso de presupuesto y estado de entrega incierta.
- **Cobertura acordada, etapa 8.** Tras verificar ese flujo, se incorporan las fuentes restantes de una en una. Cada incorporación exige una prueba real de acceso y cobertura con la cuenta prevista.
- **Primera entrega funcional, etapa 10.** Las ocho fuentes previstas son configurables y operativas con las cuentas elegidas, con cualquier excepción aprobada por el propietario, registrada y visible. El piloto de la etapa 9 verifica los casos aplicables de **A01–A22**, ciclos con y sin novedades, reanudación, costos medidos y restauración sin duplicar notificaciones (A22). El propietario puede instalar o reinstalar el producto de forma reproducible en el entorno privado, configurar una empresa, obtener el inventario, decidir sobre IA, revisar un cambio y recibir Telegram. La aceptación exige guías de instalación, operación y recuperación, copias de seguridad probadas y ningún defecto crítico abierto de seguridad, pérdida de datos, presupuesto o permisos.

**Ampliaciones posteriores.** Censys y PublicWWW quedan para después de la primera entrega completa.

El stack recomendado se toma como referencia documental. Incluye Python 3.14, Django 5.2 LTS con plantillas, PostgreSQL 18 con Psycopg 3, Procrastinate 3.x y Docker Compose sobre Linux.

## Decisiones pendientes del propietario

| Antes de | Decisión pendiente |
|---|---|
| Pruebas de fuentes y costos (etapa 1) | Aprobar cuentas, muestras y gastos. Resolver el acceso y la cobertura por fuente, incluido el mecanismo de Google Dorks. Elegir la primera fuente con evidencia de acceso, cobertura útil y costo aceptado. Registrar excepciones de alcance. |
| Diseño y base (etapa 2) | Confirmar stack, versiones exactas, acceso privado y reglas de retención de metadatos, borrado de empresas e historial y copias de seguridad. |
| Descarga, extracción e IA (etapas 5–6) | Acordar evidencia de origen confirmado y validación de alias, formatos y límites, contenido permitido hacia IA, redacción, retención del proveedor, modelo y alcance del presupuesto. Resolver cómo analizar cambios pendientes y si habilitar una fuente nueva requiere estimar y aprobar un nuevo lote inicial. |
| Avisos (etapa 7) | Definir alta prioridad, hora y zona del resumen, tratamiento del primer lote, canal de solicitudes y errores, y acceso privado desde el móvil. |
| Piloto (etapa 9) | Confirmar el entorno siempre encendido, la cobertura y las excepciones aprobadas, y los umbrales de calidad y costo. |
| Nomenclatura del plan | Confirmar la ruta de referencia, ya que la sección 1 cita `~/Luciano/Codex/VampaMax` y el espacio de trabajo actual es `/Users/luciano/Codex/VampaMax`. Unificar `GreyHatWarfare` en la sección 2.2 y `GrayHatWarfare` en la secuencia de la etapa 1. La lista de este documento usa la grafía de la sección 2.2. |
