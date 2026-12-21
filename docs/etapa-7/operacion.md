# Etapa 7 · Guía de operación privada

## Instalación y configuración

Seguir la [instalación del README](../../README.md#install-and-sign-in) con el proyecto, puerto libre de loopback y directorio de secretos elegidos para esa instalación. Conservar la clave Fernet y la contraseña de PostgreSQL junto con sus respaldos protegidos y aplicar las migraciones antes de arrancar web y worker. Consultar [operación del worker](../etapa-2/operacion.md) y [decisiones de etapa 7](decisiones.md).

Abrir `/companies/` y acceder a **Inbox** desde la empresa. Usar sus filtros UTC, abrir el detalle de la evaluación y comprobar versiones, procedencia, incertidumbres y permisos pendientes. Guardar la revisión con motivo saneado sobre la evaluación exacta. Cada evaluación nueva empieza pendiente. Las solicitudes de contenido siguen sus controles de origen, tamaño y páginas aunque exista una evaluación.

En **Notifications** (`/notifications/settings/`), conservar desmarcada la activación durante la preparación. El valor adoptado es 18:00 `Europe/Paris` (17:00 UTC en invierno y 16:00 UTC en verano). Elegir las cinco políticas aprobadas: alta/crítica, lote inicial solo en resumen, permisos y errores solo en la bandeja, presupuesto una vez por episodio. Las doce combinaciones de prioridad/confianza incremental nueva entran en el resumen; seis también producen alerta. Los días sin novedades se omiten. El historial conserva miembros del resumen y marca una alerta previa cuando existe recibo al cerrar el corte.

Para una futura habilitación autorizada, el propietario verifica por separado la identidad del bot y del chat privado. El formulario no configura el destinatario. El [modelo](../../notifications/models.py) proporciona `NotificationPreferences.set_recipient(chat_id)` y `confirm_owner_chat(chat_id=..., chat_type="private")`; la segunda operación registra una confirmación comprobada por el operador. La preparación requiere un contexto administrativo privado y una entrada protegida, con la preferencia desactivada. No hay comando de producción específico para alta del chat. El cambio de destinatario invalida confirmación y activación; los eventos anteriores quedan ligados a su destino original.

La [configuración Compose](../../compose.yaml) admite las siguientes variables en un contexto autorizado. Mantener el valor de habilitación en `0` hasta confirmar alcance y ruta.

| Variable | Configuración |
|---|---|
| `VAMPAMAX_TELEGRAM_REAL_ENABLED` | `0` por defecto. `1` permite transporte real en el worker cuando se cumplen las demás condiciones. |
| `VAMPAMAX_TELEGRAM_PRIVATE_ORIGIN` | Origen HTTPS privado autorizado, sin ruta ni parámetros. |
| `VAMPAMAX_TELEGRAM_ALLOWED_HOST` | Nombre DNS autorizado que coincide exactamente con el origen. |
| `VAMPAMAX_TELEGRAM_TOKEN_FILE` | Ruta absoluta de archivo secreto externo al checkout, protegido en el host y legible por el worker. Compose lo monta en `/run/secrets/telegram_token`. |

El worker recibe `VAMPAMAX_TELEGRAM_SENDER=1` de Compose. La web carece del token y muestra el estado de su propio proceso. Guardar preferencias no verifica el transporte ni autoriza llamadas. El worker exige origen válido, destino confirmado y coincidencia con el evento persistido. Mantener web en loopback y PostgreSQL sin publicar puerto. La opción de diseño para móviles es Tailscale Serve privado con HTTPS y sesión Django; consultar el procedimiento y reversión en [7.29](telegram.md). La autorización consumida de ese ensayo no permite otro envío ni una configuración permanente. Antes de habilitar tráfico, acordar nuevamente cuenta, destino, alcance, ventana y ruta privada. La IA real sigue sujeta a E6-01. La configuración Django normal admite únicamente `localhost` y `127.0.0.1`. El verificador de 7.29 aplicó ajustes temporales de `ALLOWED_HOSTS`, cookies seguras y `CSRF_TRUSTED_ORIGINS` en su proceso web de ensayo. Antes de una instalación móvil permanente, operaciones debe preparar y verificar esos ajustes para el host privado autorizado, incluida la configuración del proxy y TLS. Las variables del emisor por sí solas no configuran ese acceso.

## Desactivación y diagnóstico

1. En **Notification preferences**, desmarcar **Enable notification preferences** y guardar. Para retirar el transporte, detener el worker, fijar `VAMPAMAX_TELEGRAM_REAL_ENABLED=0` en la configuración efectiva, retirar el archivo de token de la configuración de Compose y recrear el worker (`docker compose up -d --wait --force-recreate worker`). Verificar los resultados de `docker compose ps`. Un intento ya iniciado puede haber llegado al proveedor; comprobar su historial y aplicar la resolución incierta.
2. Si se había autorizado una ruta temporal privada, retirar únicamente esa ruta y verificar que se ha restaurado la configuración previa y que el móvil ya no accede. Mantener los datos, claves e historial; la parada temporal de un worker también suspende sus tareas de monitorización hasta que se reinicia.
3. En **Delivery history** (`/notifications/history/`), filtrar por tipo, fechas UTC y estado. Cotejar el identificador de evento, referencia de versión, destinatario enmascarado, instantes, intentos, códigos saneados, siguiente reintento y recibo. Usar `docker compose ps` y, en un terminal privado, `docker compose logs --tail 100 worker` para investigar fallos. Excluir credenciales, URL del bot, texto completo y datos privados de cualquier informe.
4. Para ausencia de avisos, comprobar preferencias y destino confirmado, habilitación efectiva en worker, corte local, novedades elegibles, estado de evaluación, evento y cola. Ante espera de presupuesto, revisar el saldo y permisos de ejecución; el monitor puede continuar. Los permisos pendientes y errores se consultan en vistas privadas. Reproducir anomalías en proyectos ficticios aislados.

## Entrega incierta (A17)

El resultado `accepted` con recibo identifica aceptación del proveedor. Un timeout tras una posible salida deja `uncertain` sin recibo. El reinicio recupera entregas según el estado persistido. Solo se programan reintentos de fallos inequívocamente reintentables sin posible entrega, hasta tres intentos totales y respetando `Retry-After`.

En el historial abrir **Review N-…** del evento incierto. Comprobar el chat autorizado con el propietario, el instante y la referencia. Si falta evidencia, dejar pendiente. Si procede cerrar la investigación, indicar **Reason for closing** y **What did you check?** con texto saneado y pulsar **Close review without resending**. Recargar y cotejar autor, fecha UTC, motivo y comprobación. El cierre humano permanece separado de `uncertain`, sin emitir recibo ni reenvío. Si otra sesión ya cerró la revisión, volver a consultar el historial. Conservar los registros de intentos y la autorización consumida; no editar estados ni borrar filas de entrega para volver a intentar.

## Reproducción y recuperación

Desde la raíz, los siguientes comandos usan instalaciones desechables y datos ficticios. El de Chrome publica únicamente su web temporal en loopback. El verificador Telegram sin red requiere imágenes locales compatibles, según [7.29](telegram.md#reproducción-sin-red).

```sh
bash tools/check_stage6.sh inbox notifications analysis.test_acceptance
bash tools/check_stage2.sh
bash tools/check_stage5.sh
bash tools/check_notifications_restart.sh
bash tools/check_inbox_browser.sh
python3 -B tools/check_telegram_delivery.py --dry-run
```

La restauración completa A22 sigue pendiente de etapa 9. Antes de la prueba de restauración, identificar origen, proyecto desechable y claves respaldadas; mantener emisor y lecturas externas desactivados. Comparar permisos, revocaciones, revisiones exactas, calendarios, cursores, presupuesto y avisos antes de permitir cualquier recuperación de cola. Confirmar que entregas confirmadas e inciertas conservan sus estados y que ninguna se duplica. Resolver antes la política de retención, borrado y reaplicación del borrado tras restaurar. Consultar [A22](../etapa-0/casos-operacion.md#a22--reinstalación-restauración-y-continuidad-de-avisos) y [cierre de etapa 6](../etapa-6/cierre.md).
