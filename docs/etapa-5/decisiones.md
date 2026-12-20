# Etapa 5 · Decisiones del propietario

La etapa parte del inventario con su procedencia y del monitor por empresa. El [plan, §§ 2.6–2.8](../../LINEAMIENTOS_Y_PLAN.md), los [casos de contenido](../etapa-0/casos-contenido.md) y el [registro de decisiones](../etapa-0/decisiones.md) establecen los criterios de partida. La [matriz de aceptación](aceptacion.md) indica dónde se comprobarán.

**Decisiones 1–12 aprobadas por delegación.** El propietario delegó la elección con «lo que consideres mejor». Codex adoptó los criterios siguientes. Registro en UTC: 2026-12-16T15:46:29Z.

| Nº | Decisión adoptada | Paso condicionado |
|---|---|---|
| 1 | El propietario confirma cada servidor por nombre exacto y registra evidencia de control por la empresa. Cada alias requiere validación propia y destino documentado. Una coincidencia de sufijo o CNAME por sí sola deja el origen pendiente. | 5.3 clasifica servidores y alias; 5.7 vuelve a comprobar el destino. |
| 2 | El permiso permanente se limita a empresa, investigación, proveedor y bucket, repositorio o espacio concreto. Si el espacio es incierto, solo cabe un permiso único para la URL exacta. | 5.3–5.5 resuelven, guardan y muestran el alcance. |
| 3 | Registrar y consumir el permiso único de forma atómica inmediatamente antes del contacto. Un fallo anterior conserva el permiso. Un corte, fallo o reinicio después del registro exige otro permiso para reintentar, incluso si se desconoce si el destino recibió la solicitud. | 5.4 consumo; 5.7, 5.12 y 5.17 revalidación. |
| 4 | Admitir PDF, PNG y JPEG. Registrar los documentos cifrados o protegidos como tales y los archivos comprimidos como formato no admitido. En ambos casos registrar cero páginas leídas y limpiar el temporal, sin pedir claves ni descomprimir archivos. | 5.11 detección y extracción; 5.13 OCR; 5.15 presentación. |
| 5 | El límite ordinario es 100.000.000 bytes inclusive. Desde 100.000.001 hasta 200.000.000 bytes inclusive se exige excepción individual. Superar el máximo absoluto termina el intento y elimina el parcial. | 5.8 mide el flujo y elimina parciales; 5.14 coordina la espera. |
| 6 | Por intento, 10 s para conectar, 60 s totales de descarga incluidos conexión y saltos, y 120 s de procesamiento. El OCR dispone de hasta 30 s por página dentro del tiempo restante. | 5.6, 5.8 y 5.9 configuran tiempos; 5.13 limita el OCR. |
| 7 | Por documento, conservar hasta 100.000 caracteres Unicode y 25.000 tokens estimados, también en formatos sin páginas. Estimar tokens dividiendo los bytes UTF-8 entre cuatro y redondeando hacia arriba. Si queda texto fuera de alguno de los límites, truncar en un carácter completo y registrar cobertura parcial. | 5.11 mide texto, 5.12 estima y 5.15 muestra el límite alcanzado. |
| 8 | Un intento simultáneo por procesador con cuota de 1 CPU, 512 MiB de memoria y 512 MiB de almacenamiento temporal compartidos entre original, imágenes y texto. Registrar la causa de interrupción por tiempo, memoria o espacio y limpiar los temporales. | 5.9 aislamiento, 5.10 intercambio y 5.16 limpieza. |
| 9 | OCR local en español e inglés (spa y eng). Por página, marcar calidad baja cuando la media de confianza de las palabras con puntuación sea inferior a 60/100. Si hay palabras pero ninguna tiene puntuación, registrar calidad desconocida. Sin palabras legibles, registrar página ilegible y excluirla de las páginas leídas. | 5.9 paquetes de idiomas; 5.13 calidad y cobertura; 5.15 detalle visible. |

## Dependencias aprobadas

La incorporación y fijación de versiones compatibles corresponde al paso 5.9. La instalación y la verificación con muestras quedan pendientes.

| Nº | Componente y finalidad | Estado | Paso condicionado |
|---|---|---|---|
| 10 | pypdf, biblioteca Python para contar páginas PDF y extraer texto nativo | Aprobada su incorporación al procesador aislado. | 5.9 prepara el entorno y 5.11 verifica recuento y extracción. |
| 11 | Poppler, utilidades de sistema para rasterizar páginas PDF autorizadas | Aprobada su incorporación al procesador aislado. | 5.9 imagen y 5.13 rasterización. |
| 12 | Tesseract 5, motor local de OCR con datos de los idiomas elegidos | Aprobada su incorporación al procesador aislado junto con spa y eng. | 5.9 imagen y 5.13 reconocimiento. |
