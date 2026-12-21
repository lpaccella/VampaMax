# 7.29 · Enlace privado de Telegram a H-17

**21 de diciembre de 2026 UTC · 7.29 verificado.** Un envío real de un hallazgo ficticio, un recibo, apertura desde Telegram en el iPhone, revisión persistida en PostgreSQL y retirada comprobada. Las autorizaciones de [D7-12 y D7-13](decisiones.md) se limitaron a esta prueba. El ID quedó consumido. [E6-01](../etapa-6/cierre.md) sigue vigente para la IA.

## Plan de acceso y reversión

1. **Ensayo local.** Usar un proyecto Compose nuevo, secretos aleatorios y PostgreSQL por socket Unix. Mantener todos los servicios sin red y sin puertos. Ejecutar el emisor una vez por caso con transporte HTTPX simulado. No arrancar el worker periódico ni publicar la web.
2. **Otra sesión, solo tras autorización.** Confirmar primero las evidencias de reinicio de 7.27 y navegador de 7.28. Identificar equipo, teléfono y red privada común. Revisar quién puede acceder, el certificado y la configuración previa de Serve. Reservar un puerto libre de loopback y una ruta exclusiva que pueda retirarse sin afectar a otras aplicaciones. Si falta algún requisito, quedarse en el ensayo.
3. **Durante la ventana autorizada.** Usar Tailscale Serve privado por HTTPS hacia la web desechable en `127.0.0.1` y el puerto acordado. Mantener PostgreSQL sin puerto publicado. Sin Funnel, túneles públicos ni excepciones de certificado. El propietario verifica la ruta en el móvil y se autentica antes del único intento. El script no instala Tailscale ni modifica Serve.
4. **Salida normal, fallo o interrupción.** Retirar solo la ruta temporal, cotejar Serve con el estado anterior y verificar que el móvil ya no llega a la web de prueba. El script elimina su proyecto, volúmenes y temporales. Si se interrumpió la limpieza, identificar los recursos por proyecto y volumen antes de intervenir. Desmontar el token, retirar el acceso de prueba y conservar el registro de consumos fuera de Compose. No restaurar un registro anterior ni reintentar un envío incierto.

## Permisos y alcance de esta sesión

| Aspecto | Estado |
|---|---|
| Mecanismo | Aprobado por el propietario. Ficha privada fuera del checkout, identificada por SHA-256, y registro persistente de un solo uso por ID en el mismo equipo. |
| D7-12 · preparación | El propietario autorizó conectar únicamente el Mac y el iPhone a la red privada para preparar la prueba. Se verificaron la firma y la notarización del instalador de Tailscale. El propietario confirmó la instalación en ambos equipos. A las 14:56 UTC el Mac estaba conectado, con la extensión activa y un dispositivo iOS en línea bajo la misma cuenta. No había otros pares visibles. |
| D7-12 · acceso web | La consulta local mostró DNS privado disponible, sin dominio de certificado anunciado y Serve vacío. El propietario revisó localmente el nombre y autorizó su uso para HTTPS, incluido el registro público del nombre, y la ruta privada temporal hacia loopback con retirada posterior. Aceptó hasta 30 minutos adicionales si hacían falta. |
| Preparación del bot | El propietario confirmó que inició el bot y autorizó expresamente la entrada oculta del token en el Mac, su almacenamiento privado y una consulta adicional a la preparación original. A las 14:58 UTC, una consulta real a `getUpdates` recibió respuesta de Telegram pero no permitió aislar un único chat privado mediante `/start`. Sin repetición automática. |
| Identificación del chat | A las 14:59 UTC el propietario autorizó por separado una segunda y última consulta tras enviar una frase de prueba al bot. Coincidió un único chat privado con remitente humano e identificadores de remitente y chat iguales. Se guardó la ficha privada desactivada. Estas consultas no son entregas. |
| D7-13 | El propietario revisó y aprobó en el Mac la ficha exacta del bot, destinatario, texto de H-17, equipo, móvil, URL privada y HTTPS. Ventana del 21 de diciembre de 2026 de 15:02 a 15:36 UTC. Un único intento sin reenvíos, condicionado al acceso previo desde el iPhone. Huella y ficha fuera del repositorio. |
| Preparación real | Se inició `--run-approved` con la huella registrada. Web desechable en loopback, sin publicar PostgreSQL. Se comprobó Serve temporal sin Funnel. El Mac validó el certificado y el nombre del servidor al consultar la IP privada de Tailscale y recibió HTTP 200 con la página de login. Sin IA, lecturas externas de inventario ni gasto. |

## Reproducción sin red

Desde la raíz, con Docker local por socket Unix, Compose y las imágenes ya disponibles, ejecutar

```bash
python3 -B tools/check_telegram_delivery.py --dry-run
```

El [verificador](../../tools/check_telegram_delivery.py) requiere la imagen PostgreSQL fijada en [Compose](../../compose.yaml) y una imagen web local de VampaMax generada con Compose, con etiqueta de servicio `web`, nombre `vampamax*-web:latest` y huellas coincidentes de `pyproject.toml` y `uv.lock`. No construye ni descarga imágenes. Monta en solo lectura el código actual y las plantillas. Usa el [aislamiento del proyecto](../../compose.stage2-smoke.yaml), sin leer el archivo de entorno de la instalación ni su directorio de secretos.

Se verifican el proyecto, los volúmenes, el contenedor, el clúster PostgreSQL 18.7 y la conexión por socket. El emisor comprueba el runtime, la ausencia de rutas IPv4 e interfaces activas externas y bloquea la resolución DNS y las conexiones IP desde Python. Las preferencias y el archivo de token son ficticios. La habilitación del adaptador se limita al proceso y al contexto de prueba con transporte simulado. La entrega recorre [configuración](../../notifications/config.py), [mensaje](../../notifications/messages.py), [enlace](../../notifications/links.py), [entrega transaccional](../../notifications/delivery.py) y [adaptador](../../notifications/telegram.py).

## Datos ficticios de la comprobación

La base nueva contiene Bruma Nácar, H-16 estable y H-17 con cambio de tamaño y fecha. Cotejar estos datos ficticios en el móvil.

| Campo | Valor esperado |
|---|---|
| Alerta y ruta | Prioridad alta, confianza baja, vista previa desactivada. `/companies/1/inbox/2/assessments/1/` |
| Versión histórica | H-17.pdf · evaluación 1 · `beed989c64ea4770bb896bf29c18c159cb99bccb99bdf3ebf652f0e255a1c170` |
| Versión actual | Evaluación 2 · `63039f9b355a88b8a2cf36f34b50095518cd185dfc538cca49f89fb9780f10c5` · pendiente |
| Usuario desechable | `mobile-owner`, contraseña nueva de prueba entregada por vía privada |
| Revisión de v1 | `In review` con motivo `Check the fictional publication context.` |

### Ficha para una nueva autorización privada

Esta plantilla está desactivada. Cada nueva entrega requiere otra autorización específica. Conservar los consumos anteriores. Directorio fijo `~/.vampamax/telegram-729/` del usuario del sistema y subdirectorio persistente `spent/` con modo 0700. Archivos regulares del propietario, modo 0600, sin enlaces. No incluir identificadores privados en esta documentación, capturas, logs o chat.

```json
{
  "d7_12": false,
  "d7_13": false,
  "bot_id": null,
  "private_owner_chat": null,
  "machine": "",
  "mobile": "",
  "origin": "",
  "tls": "tailscale-serve-https",
  "port": null,
  "start": "",
  "end": "",
  "maximum": 1,
  "text_sha256": ""
}
```

- `approval.json` debe identificar el bot y el chat privado del propietario con enteros positivos, el equipo mediante `os.uname().nodename`, el teléfono y el origen canónico `https://<equipo>.<red>.ts.net` sin barra final. Puerto local entero entre 1024 y 65535. Ventana de hasta 45 minutos en formato `YYYY-MM-DDTHH:MM:SSZ`, inicio incluido y fin excluido. Reservar tiempo para la reversión.
- Revisar con el propietario las cinco líneas exactas de `expected_text(origin)` en el verificador con el origen definitivo. `text_sha256` corresponde a sus bytes UTF-8 con saltos LF y sin salto final. Solo tras recibir ambas aprobaciones específicas fijar ambos indicadores en `true`. Guardar la ficha definitiva en UTF-8. El ID es el SHA-256 hexadecimal en minúsculas de los bytes exactos del archivo, incluido cualquier salto final.
- El propietario registra por separado esa huella en `approved.sha256`. El comando coteja ID, registro local y ficha. La confianza reside en la cuenta local del propietario y en su confirmación presencial. Una huella por sí sola no acredita autoría, conectividad, propiedad del chat ni validez del certificado.
- Reservar `mobile_password` para una contraseña desechable de al menos 24 caracteres y `telegram_token` para el secreto externo del bot autorizado. Nunca pedirlos por chat. Solo el contenedor emisor del intento autorizado monta el archivo del bot en lectura exclusiva. El prefijo numérico debe coincidir con la ficha. Sin consultas auxiliares al proveedor.
- La rama autorizada exige una imagen local de confianza `vampamax-web:latest` con las dependencias fijadas y una terminal atendida. El comando previsto es `python3 -B tools/check_telegram_delivery.py --run-approved ID`, sustituyendo ID por la huella aprobada. No ejecutarlo con la plantilla.

El emisor valida el destinatario, compara el texto generado y consume el único intento mediante creación exclusiva de `spent/ID` y sincronización del archivo y directorio antes de llamar a la entrega. Verifica de nuevo ventana, URL del adaptador, parámetros y texto en el límite HTTPX. El registro conserva instantes UTC, estado y presencia de recibo. Un archivo vacío o incompleto también bloquea el ID. Ante fallo, timeout o interrupción, conciliar sin reenvío. El emisor puntual no ejecuta la cola de reintentos. La protección depende de conservar el mismo registro local, también al cambiar de checkout.

## Evidencia de A16 y A17

Antes de la prueba real se repitieron [7.27](../../tools/check_notifications_restart.sh) y [7.28](../../tools/check_inbox_browser.sh) con salida 0 y limpieza verificada. El worker conservó un intento por caso tras el reinicio, incluido el caso incierto sin recibo. El [recorrido en Chrome](../../tools/inbox_browser.mjs) cubrió escritorio y ventana móvil con datos ficticios. La imagen para el emisor se construyó con las capas de dependencias de la caché normal de Docker tras fallar una construcción aislada que no disponía de esa caché.

| Comprobación | Resultado local del ensayo · salida 0 | Evidencia física o externa |
|---|---|---|
| Autorización y credencial | Ausencia de credencial, ficha alterada, ventana vencida y alcance inválido dejaron cero solicitudes. | Ficha y huella verificadas. Token montado solo para el emisor puntual. |
| Límite | Dos procesos, un consumo. Repetición bloqueada tras interrupción y en un contenedor nuevo para ambos resultados. | Se verificó el registro persistente después de retirar Compose. La comprobación de autorización rechazó el mismo ID por consumido, sin contactar Telegram. Cero reenvíos. |
| Recibo | Una solicitud simulada aceptada, un recibo ficticio. Otro caso con un timeout, estado `uncertain`, cero recibos y cero reenvíos. | 15:06:53 UTC. PostgreSQL confirmó un intento, evento `sent`, resultado `accepted`, recibo presente y sin reintento programado. |
| Enlace y versión | El texto y el enlace de la solicitud coinciden con la ruta histórica y las dos versiones fijadas. | El emisor verificó el texto exacto y el enlace. La consulta independiente confirmó empresa, recurso y versión histórica del evento. El propietario recibió el mensaje. |
| Autenticación | Cliente Django con CSRF. Sesión válida abre v1. Cerrada y vencida ocultan la evidencia y vuelven a v1 tras login. | TLS comprobado desde el Mac. El propietario confirmó el acceso sin avisos en el iPhone y los tres recorridos descritos abajo. |
| Decisión | POST y cotejo ORM del autor, motivo, estado y hora UTC de v1. V2 pendiente. | Una revisión de v1 guardada desde el móvil. SQL y ORM confirmaron versión, autor, motivo y estado. V2 quedó pendiente. |
| Limpieza | Proyecto sin contenedores, redes ni volúmenes restantes. Registro ficticio temporal retirado. | Serve vacío, sin Funnel, puerto de loopback cerrado y enlace inaccesible en el teléfono. Verificador autorizado con salida 0. |

### Clics físicos

**Observados directamente por QA** — Ninguno. Los siguientes resultados del teléfono proceden del propietario, con comprobaciones del servidor separadas.

- **15:06 UTC.** El propietario confirmó el acceso inicial desde Safari sin avisos de certificado. Antes del envío se comprobó una sesión activa, cero intentos y cero revisiones.
- **15:07 UTC.** El propietario abrió el enlace recibido y vio el login incluso en Safari. Había una sesión activa en el servidor. Esta observación por sí sola no acredita una apertura autenticada ni explica qué cookies presentó el navegador.
- **15:08 UTC.** Tras autenticarse desde el enlace y volver a abrirlo en el mismo navegador, el propietario confirmó la apertura directa de H-17, evaluación histórica 1. Se contabilizaron dos sesiones activas. Al cerrar sesión y reabrir el enlace, el propietario confirmó que solo vio el login, sin evidencia.
- **15:09 UTC.** Quedaba una sesión activa tras el cierre. Se venció en la misma base desechable mediante la acción de expiración del verificador, comprobando la identidad del clúster y del usuario. Resultado previo al siguiente login, cero activas y una vencida.
- **15:10 UTC.** El propietario confirmó el retorno directo a H-17, evaluación histórica 1, después de autenticarse desde la sesión cerrada. La base mostraba una sesión activa y una vencida. El verificador venció la única activa en el servidor. Se contaron cero activas, dos vencidas, cero revisiones y un intento de entrega.

- **15:11–15:12 UTC.** El propietario indicó que la sesión vencida exigió login sin evidencia y que volvió a H-17, evaluación 1. La primera confirmación de guardado fue prematura. SQL aún contaba cero revisiones. El propietario aclaró que acababa de volver a entrar. Se comprobó que Serve apuntaba al contenedor correcto y que el ORM usaba el mismo clúster.
- **15:12:48 UTC.** Tras las instrucciones de guardado, el propietario confirmó que terminó. SQL comprobó exactamente una revisión con el autor, versión, motivo y estado esperados, cero revisiones de v2 y un solo intento de entrega. El ORM del verificador confirmó la revisión de v1 y v2 pendiente. La persistencia se probó en la base desechable antes de eliminarla. No se volvió a observar directamente la recarga del historial tras el guardado efectivo.
- **15:13–15:14 UTC.** Se cerró el proceso temporal de Serve y se verificó la limpieza del proyecto Compose. El propietario confirmó que el enlace ya no abría al recargar desde el iPhone. Pidió conservar la opción HTTPS de Tailscale habilitada con la ruta cerrada. La emisión del certificado deja el nombre DNS en el registro público de certificados. No se publicó la aplicación en Internet.

Se retiraron la contraseña desechable y el instalador temporal. El token, la ficha, la huella y los registros de consumo se conservan en el directorio privado del propietario fuera del repositorio. La instalación normal no recibió el token ni queda habilitada para envíos. No se autorizó otra entrega.

### Procedimiento para una prueba futura

Registrar por separado la hora UTC, quién observó o confirmó cada paso y el resultado. No registrar el cuerpo del mensaje, secretos, identificadores privados ni el origen real.

1. Desde el navegador que abrirá Telegram, comprobar el certificado y entrar con la cuenta desechable. Mantener una única sesión activa. Confirmar el acceso privado antes de permitir el intento.
2. Cotejar el recibo del proveedor por separado. Abrir el enlace recibido con sesión válida y verificar H-17 histórico y la huella de v1.
3. Cerrar sesión y volver a abrir el mismo enlace. Comprobar que no se muestra evidencia antes del login y que se retorna a v1.
4. Tras la confirmación, el verificador vence la sesión en PostgreSQL. Reabrir desde Telegram, comprobar de nuevo la privacidad y el retorno, guardar la revisión acordada y recargar el historial. Confirmar el cotejo ORM y que v2 sigue pendiente.
5. Completar la reversión y documentar el resultado. Si falta un paso, conservarlo pendiente. Un recibo no acredita clics ni revisión humana.

[Casos de operación](../etapa-0/casos-operacion.md) · [Criterios de la etapa](decisiones.md) · [Plan](../../LINEAMIENTOS_Y_PLAN.md)
