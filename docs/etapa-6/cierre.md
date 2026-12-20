# Etapa 6 · Decisión de cierre

**2026-12-20 UTC. Estado: etapa cerrada con excepción E6-01 aprobada por el propietario.** Tras revisar los resultados y el alcance de la excepción, el propietario respondió: «Apruebo cerrar la etapa 6 con la excepción E6-01 y continuar la etapa 7 con datos ficticios». La decisión se registró a las **00:55 UTC**.

El propietario autorizó Chrome local automatizado con perfil desechable y datos ficticios. Sobre cuenta API y retención respondió «No sé»; se registra como **configuración desconocida**, sin inferir que existe o falta una cuenta ni reutilizar credenciales de esta conversación.

## Trabajo técnico

El detalle verificable está en la [aceptación](aceptacion.md). Se corrigió el test antiguo para distinguir el rechazo sin trabajos de la aceptación que encola dos miembros elegibles. Los tests de inventario limpian sus filas derivadas de la cola, que Django no gestiona al vaciar tablas. Se conserva cualquier fila anterior al test. El texto de aceptación de lote explica el encolado actual y la revalidación por el worker.

El recorrido [Chrome reproducible](../../tools/check_analysis_browser.sh) usa un proyecto nuevo, PostgreSQL por socket privado, worker sin red y web solo en loopback. Comprueba rechazo, nueva solicitud, aceptación, consumo de 6 sobre límite 10, saldo 4, ampliación a 13 y consumo final 13 con saldo 0. Se conservan por separado la evidencia de navegador, PostgreSQL, suite focal, regresión y procesador real. La interfaz de revisión y Telegram pertenecen a etapa 7.

## Hito aplazado por E6-01

El plan original exige comparar modelos reales y decidir uno. Las [decisiones](decisiones.md) requieren autorización específica y retención del contenido verificada por cuenta/modelo/endpoint. El [comparador actual](../../analysis/management/commands/compare_assessments.py) es deliberadamente ficticio; carece de transporte real y límites económicos persistentes entre invocaciones. Los tests aprobados no satisfacen ese hito ni autorizan convertirlo en operativo.

La documentación oficial, revisada de nuevo el 20 de diciembre, mantiene los candidatos y tarifas documentados. También mantiene que `store=false` no acredita exclusión del contenido de los registros de abuso y que ZDR/MAM requieren aprobación y configuración. Fuentes: [Luna](https://developers.openai.com/api/docs/models/gpt-6-luna), [Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol), [precios](https://developers.openai.com/api/docs/pricing), [controles de datos](https://developers.openai.com/api/docs/guides/your-data). No se verificó una cuenta concreta ni se hicieron solicitudes autenticadas.

## Criterio original y decisión adoptada

### A · Criterio original, conservado para completar 6.23

Sin la excepción, el cierre exigía resolver 6.23. Ese trabajo sigue siendo obligatorio antes de IA real o del piloto: primero identificar la cuenta/proyecto y acreditar retención y acceso sin compartir claves en el chat. Después, propietario y analista fijan umbrales numéricos antes de observar resultados. La implementación debe añadir transporte real y registro persistente de autorización, intentos, topes y conciliación, y probarse con transporte ficticio antes del lote real. Las claves quedan en secretos externos al checkout.

La muestra prevista es el corpus ficticio existente: diez ejemplos de evaluación por modelo, veinte intentos en un único lote, sin reintentos ciegos, con prompt/esquema y digest congelados. La ilustración de USD 0.389760 de la ficha solo supone 16.000 tokens de entrada, 512 de salida y tarifas Standard sin recargos; **no es un máximo garantizado ni autorizado**. Los límites finales dependen del conteo real, configuración, tarifas y retención verificadas. No se propone aprobar gasto con datos de cuenta desconocidos.

Tras ejecutar el lote completo se registra cobertura, calidad revisada, atribución, falsos positivos, tiempo humano y coste; el propietario decide el modelo. Sin evidencia suficiente, no se elige un ganador.

### B · Excepción E6-01 aprobada: cierre con alcance limitado

**Alcance aprobado:** se acepta la implementación local verificada con datos y transporte ficticios. Se aplazan la comparación real de 6.23, su transporte y control económico persistente, los umbrales de selección y la elección del modelo. Deben completarse y aceptarse antes de habilitar IA real o iniciar el piloto de etapa 9, lo que ocurra primero. La etapa 7 puede verificarse con muestras ficticias; esta excepción no autoriza envío de contenido, gasto, cambio de retención ni elección automática de modelo.

El estado es **cerrada con excepción E6-01**; no acredita aceptación de IA real. La decisión figura en esta ficha, las decisiones, el plan y el README. El propietario conserva la responsabilidad de cuenta, autorizaciones y aprobación final; propietario y analista, la de umbrales y revisión; implementación y QA, la de transporte, límites persistentes y pruebas. El gate no puede darse por cumplido mediante simulaciones.
