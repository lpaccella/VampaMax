# Etapa 1.12 · Presupuesto inicial y mensual

Tarifas documentales consultadas el 2026-11-29 y demanda simulada de 1.11. El inventario se calcula el 2026-11-30 y el seguimiento recurrente usa el último mes calendario completo de la ventana UTC (2026-12).

El subtotal calculable corresponde a una configuración de referencia antes de impuestos. Los importes sin precio o moneda confirmados y las opciones alternativas figuran aparte. Los ceros en USD y EUR corresponden a tarifas publicadas o consumo dentro de cuota en la hipótesis indicada. Cada moneda se conserva por separado.

Acceso o cobertura pendiente en las fichas actuales: google, github, gitlab, postman, shodan, urlscan, wayback. El cálculo usa documentos y escenarios locales. El consumo y los cargos reales quedan por medir en piloto.

## Supuestos del cálculo

- **Arranque.** Un mes de servidor y copias más el consumo del inventario. El lote inicial de IA y OCR se suma solo si se acepta. Ante rechazo, el inventario queda consultable y el gasto de análisis inicial es cero. El seguimiento de 2026-12 se presupuesta por separado.
- **Instalación de referencia.** Un Droplet Basic con Docker Compose sobre Linux y una suscripción a Spaces Standard para copias de PostgreSQL y configuración recuperable. Se usa el tope mensual del servidor y las cuotas mensuales completas como hipótesis. Falta definir alojamiento, retención, fecha de alta, prorrateo, e impuestos de la cuenta.
- **Fuentes.** El presupuesto base usa las modalidades gratuitas disponibles para el alcance de cada cuenta. El usuario puede añadir su propia cuenta de pago por fuente según su presupuesto. La carga de 1.11 sirve de referencia de demanda y también contempla operaciones de planes pagos. En GitLab Free la búsqueda básica de código se limita al proyecto. Quedan pendientes el acceso a Shodan para la lectura prevista y el mecanismo aplicable de búsqueda automatizada de Google.
- **Google.** La variante legada es solo para clientes existentes con acceso y facturación autorizada, hasta el 2027-01-01 (excluido). Se usa la cuota incluida por día y se estima el precio por millar de forma proporcional. El día del inventario se calcula como lote independiente. Quedan por confirmar las reglas de redondeo y el mecanismo de búsqueda para toda la web.
- **IA.** GPT-6 Luna, Responses API Standard global, texto y entradas sin caché. Del volumen deduplicado de 1.11, el 80 % redondeado hacia abajo se supone elegible; el resto queda pendiente de contenido o permiso. El rango usa de 2 000 a 3 000 tokens de entrada y de 350 a 600 de salida por intento, incluidos prompt, fragmentación y resúmenes intermedios. El extremo alto reserva un reintento completo por cada diez elementos elegibles, redondeado hacia arriba. El modelo y los datos permitidos se deciden en etapa 6. GPT-6.2 Sol queda como referencia para la comparación de calidad.
- **OCR.** Se estima que hasta uno de cada cinco elementos elegibles necesita 3 páginas, redondeando el número de elementos hacia arriba. Tesseract 5 local tiene costo de licencia cero. CPU, memoria y temporales se imputan a infraestructura. Las páginas y orígenes sujetos a aprobación siguen pendientes.
- **Copias y transferencia.** 5 GiB de copias por empresa, con 250 GiB incluidos en Spaces Standard. Se supone salida a Internet por empresa desde Droplet y desde Spaces de 1 / 0.25 GiB en inventario y 2 / 0.5 GiB en seguimiento. Los excesos son el consumo sobre la cuota de cada servicio y período.

[Supuestos y cuotas de 1.11](escenarios.json) · [Catálogo de 1.10](tarifas.json) · [Casos A04 y A05](../etapa-0/casos-ia.md) · [Decisiones de etapa 0](../etapa-0/decisiones.md)

## Costos fijos de referencia

| Partida | Cantidad facturable o prevista | Importe estimado | ID de tarifa |
|---|---:|---:|---|
| Fuentes · GitHub Free | 1 | 0 USD | `github-free` |
| Fuentes · GitLab.com Free | 1 | 0 USD | `gitlab-free` |
| Fuentes · Postman Free | 1 | 0 USD | `postman-free` |
| Fuentes · GrayHatWarfare Registered | 1 | 0 EUR | `grayhatwarfare-registered` |
| Fuentes · urlscan.io Free | 1 | 0 USD | `urlscan-free` |
| Fuentes · acceso público Wayback | 1 | 0 sin cargo | `wayback-cdx-publico` |
| Infraestructura · un Droplet Basic | 1 | 24 USD | `infra-digitalocean-basic` |
| Copias · una suscripción a Spaces Standard | 1 | 5 USD | `copias-digitalocean-spaces-base` |

**Subtotal fijo de arranque y mensual** · 0 EUR · 29 USD. Las fuentes gratuitas incluidas aportan 0 de suscripción. El importe en USD corresponde al servidor y las copias de referencia.

## Decisiones y partidas pendientes

- Aprobar cuenta, cobertura y gasto por fuente. Confirmar plan y moneda de Shodan. Resolver los excesos de tasa y créditos de 1.11 antes de fijar cadencia o cambiar de plan.
- Elegir equipo local o servidor, política de copias y acceso privado. Confirmar capacidad, consumo, transferencia, fiscalidad y cualquier servicio adicional. Costos locales de equipo y energía pendientes.
- Aceptar o rechazar el lote inicial. Aprobar los datos enviados a IA y elegir proveedor, modelo y techo mensual de IA/OCR, global o por empresa, o decidir operar sin ese límite. Confirmar techos separados para fuentes y operación.

| Partida con precio pendiente | Motivo registrado |
|---|---|
| Google · Solución de búsqueda de toda la web | Pendiente. Falta una oferta oficial aplicable, confirmar cobertura y autorizar el gasto. |
| GitHub · Acceso API de alto volumen | Pendiente. Falta determinar si se requiere la modalidad de alto volumen y obtener su tarifa si corresponde. |
| GitLab · GitLab Ultimate | Pendiente. Falta decidir si se requiere Ultimate, pedir cotización y autorizar el gasto. |
| Postman · Enterprise | Pendiente. Falta confirmar si hace falta Enterprise, obtener su cotización y autorizar el gasto. |
| Shodan · Enterprise | Pendiente. Falta decidir si se requiere Enterprise, obtener cotización y autorizar el gasto. |

## Planes de pago opcionales

Cada partida se evalúa por separado y se añade al presupuesto al optar por esa cuenta. El catálogo incluye otras opciones y sus condiciones. Si el usuario elige GitLab Premium, presupuestar 348 USD por usuario y año de facturación.

| Proveedor y plan | Unidad de cobro | Importe o decisión pendiente |
|---|---|---|
| GitLab · GitLab Premium | usuario al mes | 29 USD como referencia. Falta confirmar la instancia y el alcance útil del plan, y autorizar el gasto. |
| Postman · Solo | mes de suscripción individual | 9 USD como referencia. Falta confirmar cuenta, región, cuota de búsqueda y cobertura de recursos públicos de terceros. Falta autorización de gasto. |
| Shodan · Membership | pago único | Pendiente. Importe publicado 49. Shodan muestra el símbolo $ en la tabla. Falta confirmar el código de moneda en facturación. |
| Shodan · Freelancer | mes de suscripción | Pendiente. Importe publicado 69. Shodan muestra el símbolo $ en la tabla. Falta confirmar el código de moneda en facturación. |
| GrayHatWarfare · Premium | mes de suscripción | 25 EUR como referencia. Falta seleccionar el plan, confirmar su cuota efectiva y autorizar el gasto si aplica. |
| urlscan.io · Automate | año de suscripción | 5000 USD como referencia. Falta confirmar cuenta, ventana histórica y cuotas disponibles para las lecturas previstas. Falta autorización de gasto. |
| Tailscale · Standard | usuario al mes | 8 USD como referencia. Falta elegir la modalidad de acceso privado, el plan y autorizar el gasto. |

## 1 empresa · intervalo 1 mes

| Período | Subtotal conocido de variables | Subtotal calculable con fijos |
|---|---:|---:|
| Arranque sin análisis inicial | 0 USD | 0 EUR · 29 USD |
| Arranque si se acepta el análisis inicial | 0.006 a 0.0108 USD | 0 EUR · 29.006 a 29.0108 USD |
| Seguimiento mensual con análisis elegible | 0.000375 a 0.0012 USD | 0 EUR · 29.000375 a 29.0012 USD |

Inventario de 20 hallazgos, 16 elegibles y 4 pendientes de contenido o permiso. Seguimiento de 2 novedades estimadas, con 1 en la estimación y 1 a la espera de contenido o permiso.

La carga de referencia de Shodan estima 4 créditos de inventario y 2 en seguimiento mensual, frente a 100 créditos mensuales de la opción Membership. El alcance gratuito para esta carga queda pendiente.

### Arranque · consumo

| Partida | Cantidad facturable o prevista | Importe estimado | ID de tarifa |
|---|---:|---:|---|
| Copias · GiB almacenados sobre 250 incluidos (uso 5) | 0 | 0 USD | `copias-digitalocean-spaces-exceso` |
| Transferencia · droplet, GiB de salida sobre 4000 incluidos (uso 1) | 0 | 0 USD | `transferencia-digitalocean-droplet-exceso` |
| Transferencia · spaces, GiB de salida sobre 1024 incluidos (uso 0.25) | 0 | 0 USD | `transferencia-digitalocean-spaces-exceso` |

### Arranque · análisis solo si se acepta

| Partida | Cantidad facturable o prevista | Importe estimado | ID de tarifa |
|---|---:|---:|---|
| IA · tokens de entrada sin caché | 32000 a 54000 | 0.0032 a 0.0054 USD | `openai-gpt-6-luna-entrada` |
| IA · tokens de salida | 5600 a 10800 | 0.0028 a 0.0054 USD | `openai-gpt-6-luna-salida` |
| OCR local · páginas | 12 | 0 sin cargo | `ocr-tesseract-5` |

### Seguimiento mensual · consumo

| Partida | Cantidad facturable o prevista | Importe estimado | ID de tarifa |
|---|---:|---:|---|
| Copias · GiB almacenados sobre 250 incluidos (uso 5) | 0 | 0 USD | `copias-digitalocean-spaces-exceso` |
| Transferencia · droplet, GiB de salida sobre 4000 incluidos (uso 2) | 0 | 0 USD | `transferencia-digitalocean-droplet-exceso` |
| Transferencia · spaces, GiB de salida sobre 1024 incluidos (uso 0.5) | 0 | 0 USD | `transferencia-digitalocean-spaces-exceso` |
| IA · tokens de entrada sin caché | 2000 a 6000 | 0.0002 a 0.0006 USD | `openai-gpt-6-luna-entrada` |
| IA · tokens de salida | 350 a 1200 | 0.000175 a 0.0006 USD | `openai-gpt-6-luna-salida` |
| OCR local · páginas | 3 | 0 sin cargo | `ocr-tesseract-5` |

### Búsqueda legada de Google si se autoriza

- **Arranque.** 0 consultas excedentes. 0 USD adicionales al subtotal. Se aplica `google-custom-search-adicional`.
- **Seguimiento mensual.** 0 consultas excedentes. 0 USD adicionales al subtotal. Se aplica `google-custom-search-adicional`.

## 5 empresas · intervalo 24 horas

| Período | Subtotal conocido de variables | Subtotal calculable con fijos |
|---|---:|---:|
| Arranque sin análisis inicial | 0 USD | 0 EUR · 29 USD |
| Arranque si se acepta el análisis inicial | 0.045 a 0.0792 USD | 0 EUR · 29.045 a 29.0792 USD |
| Seguimiento mensual con análisis elegible | 0.006 a 0.0108 USD | 0 EUR · 29.006 a 29.0108 USD |

Inventario de 150 hallazgos, 120 elegibles y 30 pendientes de contenido o permiso. Seguimiento de 20 novedades estimadas, con 16 en la estimación y 4 a la espera de contenido o permiso.

La carga de referencia de Shodan estima 20 créditos de inventario y 310 en seguimiento mensual, frente a 100 créditos mensuales de la opción Membership. El alcance gratuito para esta carga queda pendiente.

### Arranque · consumo

| Partida | Cantidad facturable o prevista | Importe estimado | ID de tarifa |
|---|---:|---:|---|
| Copias · GiB almacenados sobre 250 incluidos (uso 25) | 0 | 0 USD | `copias-digitalocean-spaces-exceso` |
| Transferencia · droplet, GiB de salida sobre 4000 incluidos (uso 5) | 0 | 0 USD | `transferencia-digitalocean-droplet-exceso` |
| Transferencia · spaces, GiB de salida sobre 1024 incluidos (uso 1.25) | 0 | 0 USD | `transferencia-digitalocean-spaces-exceso` |

### Arranque · análisis solo si se acepta

| Partida | Cantidad facturable o prevista | Importe estimado | ID de tarifa |
|---|---:|---:|---|
| IA · tokens de entrada sin caché | 240000 a 396000 | 0.024 a 0.0396 USD | `openai-gpt-6-luna-entrada` |
| IA · tokens de salida | 42000 a 79200 | 0.021 a 0.0396 USD | `openai-gpt-6-luna-salida` |
| OCR local · páginas | 72 | 0 sin cargo | `ocr-tesseract-5` |

### Seguimiento mensual · consumo

| Partida | Cantidad facturable o prevista | Importe estimado | ID de tarifa |
|---|---:|---:|---|
| Copias · GiB almacenados sobre 250 incluidos (uso 25) | 0 | 0 USD | `copias-digitalocean-spaces-exceso` |
| Transferencia · droplet, GiB de salida sobre 4000 incluidos (uso 10) | 0 | 0 USD | `transferencia-digitalocean-droplet-exceso` |
| Transferencia · spaces, GiB de salida sobre 1024 incluidos (uso 2.5) | 0 | 0 USD | `transferencia-digitalocean-spaces-exceso` |
| IA · tokens de entrada sin caché | 32000 a 54000 | 0.0032 a 0.0054 USD | `openai-gpt-6-luna-entrada` |
| IA · tokens de salida | 5600 a 10800 | 0.0028 a 0.0054 USD | `openai-gpt-6-luna-salida` |
| OCR local · páginas | 12 | 0 sin cargo | `ocr-tesseract-5` |

### Búsqueda legada de Google si se autoriza

- **Arranque.** 0 consultas excedentes. 0 USD adicionales al subtotal. Se aplica `google-custom-search-adicional`.
- **Seguimiento mensual.** 0 consultas excedentes. 0 USD adicionales al subtotal. Se aplica `google-custom-search-adicional`.

## 20 empresas · intervalo 6 horas

| Período | Subtotal conocido de variables | Subtotal calculable con fijos |
|---|---:|---:|
| Arranque sin análisis inicial | 0 USD | 0 EUR · 29 USD |
| Arranque si se acepta el análisis inicial | 0.24 a 0.4224 USD | 0 EUR · 29.24 a 29.4224 USD |
| Seguimiento mensual con análisis elegible | 0.036 a 0.0636 USD | 0 EUR · 29.036 a 29.0636 USD |

Inventario de 800 hallazgos, 640 elegibles y 160 pendientes de contenido o permiso. Seguimiento de 120 novedades estimadas, con 96 en la estimación y 24 a la espera de contenido o permiso.

La carga de referencia de Shodan estima 80 créditos de inventario y 4960 en seguimiento mensual, frente a 100 créditos mensuales de la opción Membership. El alcance gratuito para esta carga queda pendiente.

### Arranque · consumo

| Partida | Cantidad facturable o prevista | Importe estimado | ID de tarifa |
|---|---:|---:|---|
| Copias · GiB almacenados sobre 250 incluidos (uso 100) | 0 | 0 USD | `copias-digitalocean-spaces-exceso` |
| Transferencia · droplet, GiB de salida sobre 4000 incluidos (uso 20) | 0 | 0 USD | `transferencia-digitalocean-droplet-exceso` |
| Transferencia · spaces, GiB de salida sobre 1024 incluidos (uso 5) | 0 | 0 USD | `transferencia-digitalocean-spaces-exceso` |

### Arranque · análisis solo si se acepta

| Partida | Cantidad facturable o prevista | Importe estimado | ID de tarifa |
|---|---:|---:|---|
| IA · tokens de entrada sin caché | 1280000 a 2112000 | 0.128 a 0.2112 USD | `openai-gpt-6-luna-entrada` |
| IA · tokens de salida | 224000 a 422400 | 0.112 a 0.2112 USD | `openai-gpt-6-luna-salida` |
| OCR local · páginas | 384 | 0 sin cargo | `ocr-tesseract-5` |

### Seguimiento mensual · consumo

| Partida | Cantidad facturable o prevista | Importe estimado | ID de tarifa |
|---|---:|---:|---|
| Copias · GiB almacenados sobre 250 incluidos (uso 100) | 0 | 0 USD | `copias-digitalocean-spaces-exceso` |
| Transferencia · droplet, GiB de salida sobre 4000 incluidos (uso 40) | 0 | 0 USD | `transferencia-digitalocean-droplet-exceso` |
| Transferencia · spaces, GiB de salida sobre 1024 incluidos (uso 10) | 0 | 0 USD | `transferencia-digitalocean-spaces-exceso` |
| IA · tokens de entrada sin caché | 192000 a 318000 | 0.0192 a 0.0318 USD | `openai-gpt-6-luna-entrada` |
| IA · tokens de salida | 33600 a 63600 | 0.0168 a 0.0318 USD | `openai-gpt-6-luna-salida` |
| OCR local · páginas | 60 | 0 sin cargo | `ocr-tesseract-5` |

### Búsqueda legada de Google si se autoriza

- **Arranque.** 140 consultas excedentes. 0.7 USD adicionales al subtotal. Se aplica `google-custom-search-adicional`.
- **Seguimiento mensual.** 16740 consultas excedentes. 83.7 USD adicionales al subtotal. Se aplica `google-custom-search-adicional`.

## Tarifas de referencia

| ID | Fecha | Unidad de cobro | Referencia oficial |
|---|---|---|---|
| `google-custom-search-cuota` | 2026-11-29 | consulta incluida | [Google](https://developers.google.com/custom-search/v1/overview#pricing) |
| `google-custom-search-adicional` | 2026-11-29 | 1 000 consultas adicionales | [Google](https://developers.google.com/custom-search/v1/overview#pricing) |
| `google-toda-la-web` | 2026-11-29 | Pendiente | [Google](https://developers.google.com/custom-search/v1/overview#pricing) |
| `github-free` | 2026-11-29 | suscripción | [GitHub](https://github.com/pricing) |
| `github-alto-volumen` | 2026-11-29 | Pendiente | [GitHub](https://docs.github.com/en/site-policy/github-terms/github-terms-of-service#h-api-terms) |
| `gitlab-free` | 2026-11-29 | usuario al mes | [GitLab](https://about.gitlab.com/pricing/) |
| `gitlab-premium` | 2026-11-29 | usuario al mes | [GitLab](https://about.gitlab.com/pricing/) |
| `gitlab-ultimate` | 2026-11-29 | Pendiente | [GitLab](https://about.gitlab.com/pricing/) |
| `postman-free` | 2026-11-29 | mes de suscripción | [Postman](https://www.postman.com/pricing/) |
| `postman-solo` | 2026-11-29 | mes de suscripción individual | [Postman](https://www.postman.com/pricing/) |
| `postman-enterprise` | 2026-11-29 | Pendiente | [Postman](https://www.postman.com/pricing/) |
| `shodan-membership` | 2026-11-29 | pago único | [Shodan](https://account.shodan.io/billing) |
| `shodan-freelancer` | 2026-11-29 | mes de suscripción | [Shodan](https://account.shodan.io/billing) |
| `shodan-membership-cuota` | 2026-11-29 | crédito de consulta incluido | [Shodan](https://account.shodan.io/billing) |
| `shodan-enterprise` | 2026-11-29 | Pendiente | [Shodan](https://account.shodan.io/billing) |
| `grayhatwarfare-registered` | 2026-11-29 | suscripción | [GrayHatWarfare](https://buckets.grayhatwarfare.com/packages) |
| `grayhatwarfare-premium` | 2026-11-29 | mes de suscripción | [GrayHatWarfare](https://buckets.grayhatwarfare.com/packages) |
| `urlscan-free` | 2026-11-29 | mes de suscripción | [urlscan.io](https://urlscan.io/pricing) |
| `urlscan-automate` | 2026-11-29 | año de suscripción | [urlscan.io](https://urlscan.io/pricing) |
| `wayback-cdx-publico` | 2026-11-29 | acceso público | [Internet Archive](https://help.archive.org/help/wayback-machine-general-information/) |
| `openai-gpt-6-luna-entrada` | 2026-11-29 | 1 000 000 de tokens de entrada sin caché | [OpenAI](https://developers.openai.com/api/docs/models/gpt-6-luna) |
| `openai-gpt-6-luna-salida` | 2026-11-29 | 1 000 000 de tokens de salida | [OpenAI](https://developers.openai.com/api/docs/models/gpt-6-luna) |
| `ocr-tesseract-5` | 2026-11-29 | licencia de software | [Proyecto Tesseract OCR](https://tesseract-ocr.github.io/tessdoc/) |
| `infra-digitalocean-basic` | 2026-11-29 | mes por servidor, tope del plan | [DigitalOcean](https://www.digitalocean.com/pricing/droplets) |
| `infra-tailscale-standard` | 2026-11-29 | usuario al mes | [Tailscale](https://tailscale.com/pricing) |
| `copias-digitalocean-spaces-base` | 2026-11-29 | mes por suscripción | [DigitalOcean](https://docs.digitalocean.com/products/spaces/details/pricing/) |
| `copias-digitalocean-spaces-exceso` | 2026-11-29 | GiB de almacenamiento excedente al mes | [DigitalOcean](https://docs.digitalocean.com/products/spaces/details/pricing/) |
| `transferencia-digitalocean-droplet-cuota` | 2026-11-29 | GiB de salida incluido | [DigitalOcean](https://www.digitalocean.com/pricing/droplets) |
| `transferencia-digitalocean-droplet-exceso` | 2026-11-29 | GiB de salida excedente | [DigitalOcean](https://docs.digitalocean.com/platform/billing/bandwidth/) |
| `transferencia-digitalocean-spaces-cuota` | 2026-11-29 | GiB de salida incluido | [DigitalOcean](https://docs.digitalocean.com/products/spaces/details/pricing/) |
| `transferencia-digitalocean-spaces-exceso` | 2026-11-29 | GiB de salida excedente | [DigitalOcean](https://docs.digitalocean.com/platform/billing/bandwidth/) |
