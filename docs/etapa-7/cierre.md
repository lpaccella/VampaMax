# Etapa 7 · Dictamen de cierre

**2026-12-21 UTC. Etapa 7 cerrada para el alcance de aceptación acordado.** Los requisitos de A14, A16 y A17 se cumplen con los niveles de evidencia definidos en [decisiones](decisiones.md). El [acta](aceptacion.md) registra la regresión actual y la evidencia anterior de reinicio, Chrome, entrega y móvil. La [guía de operación](operacion.md) documenta instalación, configuración, desactivación, diagnóstico y cierre de entregas inciertas.

La regresión focal de 292 tests, la suite general (44 de etapa 1 y 901 Django con cinco omisiones dependientes del procesador) y las comprobaciones del procesador (83 de contenido y 23 de procesador) terminaron con salida 0. Se conservó el stack y los cambios locales previos. Los ensayos de reinicio de los avisos y Chrome de 7.27 y 7.28 se cotejaron con el registro del 21 de diciembre previo a 7.29.

D7-01 a D7-11 siguen las decisiones adoptadas por delegación. Para D7-12 y D7-13, el propietario aprobó y ejecutó un ensayo específico de un mensaje ficticio H-17, con ruta privada HTTPS. A las 15:06:53 UTC quedó acreditada la aceptación por Telegram de un intento con recibo. El propietario confirmó desde el iPhone el acceso a v1, autenticación tras cierre y expiración y guardado de la revisión. SQL y ORM acreditaron a las 15:12:48 UTC una revisión de v1 con autor, motivo y estado previstos, v2 pendiente y un solo intento. La ruta temporal fue retirada. El registro de autorización se conserva consumido. Estas verificaciones satisfacen el recorrido A16 de acceso, autenticación, versión y persistencia de revisión. La recarga visual del historial tras el guardado efectivo en el iPhone quedó sin comprobar; el historial y la persistencia se verificaron localmente y en PostgreSQL. [Evidencia de 7.29](telegram.md#evidencia-de-a16-y-a17).

El cierre acredita el flujo de la etapa con muestras ficticias y una entrega real acotada. La configuración permanente para el piloto y las autorizaciones de tráfico reales requieren trabajo posterior. Se mantiene la instalación normal con Telegram desactivado; 7.30 no realizó llamadas a Telegram, IA ni proveedores de inventario, ni cambió la exposición de red.

## Pendientes, propietarios y siguiente comprobación

| Pendiente | Responsable | Siguiente comprobación / plazo |
|---|---|---|
| E6-01 · comparación real 6.23, política de la cuenta, umbrales, transporte autorizado con límites persistentes y elección de modelo. | Propietario, analista, implementación y QA | Cumplir la [excepción aprobada](../etapa-6/cierre.md) antes de habilitar IA real o iniciar el piloto de etapa 9, lo que ocurra primero. |
| Entorno privado permanente y operación del emisor. El ensayo D7-12/D7-13 está consumido. | Propietario y operaciones | Antes de habilitar envíos en la instalación: confirmar host/HTTPS, ajustes Django y proxy, sesión, destinatario y autorización aplicable. Comprobar recarga visual del historial tras revisión en el móvil durante el piloto autorizado. |
| Política definitiva de retención, borrado y copias. | Propietario, seguridad y operaciones | Resolver categorías, plazos y reaplicación del borrado antes de cualquier purga o de A22. |
| A22 · restauración de instalación, cola y avisos. | Operaciones y QA, con propietario | Etapa 9: ensayo en destino aislado, cotejo previo y posterior, reactivación controlada y cero envíos duplicados para confirmados e inciertos. [Caso A22](../etapa-0/casos-operacion.md#a22--reinstalación-restauración-y-continuidad-de-avisos). |

El paso 7.30 termina con el acta, guía y dictamen. No se inicia trabajo de etapa 8.
