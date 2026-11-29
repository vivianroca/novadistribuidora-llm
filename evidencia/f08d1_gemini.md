# F08-D1 — Gemini smoke factorial y evidencia

Fecha: 2026-11-28. Experimento MLflow: `novadistribuidora-f08-factorial` (ID 6). Esta ejecución verifica la ruta del evaluador; no constituye comparación estadística ni evaluación formal.

## Catálogo OpenRouter

Consulta directa autenticada de catálogo/endpoints, sin completar prompts:

| Slug exacto | Disponibilidad en endpoints | Parámetros relevantes | Precio listado USD / millón |
|---|---|---|---|
| `google/gemini-3.5-flash-lite` | Sí; Google y Google AI Studio | `tools`, `tool_choice`, `response_format`, `structured_outputs` | entrada 0.30; salida 2.50 |
| `deepseek/deepseek-v4.1-flash` | Sí; endpoints de proveedor listados | `tools`, `tool_choice`, `response_format`, `structured_outputs` | entrada 0.051; salida 0.567 según API de catálogo consultada |

Los precios de Gemini son la tarifa estándar publicada el 2026-11-28, no una cotización garantizada. Gemini: [página de modelo OpenRouter](https://openrouter.ai/google/gemini-3.5-flash-lite). La página expone tools/function calling y salida JSON Schema. Los endpoints listados confirman rutas configuradas, no garantizan qué proveedor atendió una solicitud individual. La API del catálogo para DeepSeek y su página pública muestran precios distintos por proveedor/ruta; su precio no se usó para calcular este smoke Gemini.

## Configuración y selección

- Casos oficiales idénticos entre arquitecturas: D016 (simple) y D005 (ambiguo). Hash del archivo oficial: `0726c2d4a8391b436f3a3dd4993484548f7d764ec42cd23569090ead8920a45f`.
- Dos arquitecturas × un modelo en este smoke: cuatro pedidos reales en total. Reintentos OpenRouter `0`; límite acumulado USD `0.20`; reserva USD `0.05` por pedido; gasto observado USD `0.0034862`.
- API y MLflow comprobaron health saludable antes del lote. La ruta de pedido fue el `POST /v1/pedidos/interpretar` de FastAPI mediante `TestClient`; HTTP status y reloj monotónico se midieron hasta respuesta, incluyendo validación, servicio y serialización. No incluye transporte TCP. El preflight confirmó los servicios publicados.
- Dataset/reanudación usa SHA-256 de los bytes del JSONL; el hash de entrada, modelo, arquitectura y versión identifican una fila completada. La ejecución se reanudó después de conciliar trazas ya emitidas; no se repitieron solicitudes completadas.
- Params/tags MLflow guardan slug, arquitectura, versión del dataset, parámetros no secretos y estrategia de salida. `model.effective` identifica Gemini. El proveedor efectivo no estuvo disponible en el metadata root; el campo se deja vacío. MLflow/LangChain informó `openai` como integración de protocolo, que no identifica el proveedor de inferencia real.

## Resultados por solicitud

| Caso / arquitectura | Esperado | Obtenido | HTTP | Latencia total | Tokens entrada/salida | Costo USD | Llamadas LLM | Herramientas | Estado OEM | Trace ID |
|---|---|---|---:|---:|---:|---:|---:|---|---|---|
| D016 / Chain | confirmado; B07 × 3; total Q180; entrega 2026-12-04 | Igual; salida estructurada conforme al esquema Chain | 200 | 1252.432 ms | 2963 / 63 | 0.0010464 | 1 | ninguna | exacto | `tr-4b5228bcfed6d0d46f91c8585f8a93e7` |
| D016 / ReAct | confirmado; B07 × 3; total Q180; entrega 2026-12-04 | Igual; salida `ToolStrategy`; `buscar_producto` ejecutada | 200 | 2355.868 ms | 1082 / 87 | 0.0005421 | 2 | `buscar_producto` | exacto | `tr-e1822b27fc43f5c320038143d5f3c357` |
| D005 / Chain | requiere_revision; A14 × 10; total Q1497.60; pendiente ambigua L04/L05 | Igual; se preservaron L04 y L05 | 200 | 1220.267 ms | 2971 / 108 | 0.0011613 | 1 | ninguna | exacto | `tr-a816da24f45b2d72ed22d83d88fa3a5e` |
| D005 / ReAct | requiere_revision; A14 × 10; total Q1497.60; pendiente ambigua L04/L05 | Igual; se preservaron L04 y L05; herramientas ejecutadas | 200 | 2253.884 ms | 1213 / 149 | 0.0007364 | 2 | `buscar_producto` | exacto | `tr-58eaaa290c33798fef070f07b6835811` |

La estructura completa obtenida por solicitud está en `f08d1_gemini.jsonl` (predicciones, métricas, parámetros, IDs y uso); tablas exportables en `.json` y `.csv`, y agregados en `.summary.json`. Los IDs de entrada/esperados permanecen en el JSONL oficial original sin modificaciones.

## Agregados observados

| Configuración | Solicitudes | HTTP 200 | OEM | Latencia media HTTP | Tokens entrada/salida | Costo USD | Llamadas LLM | Tools |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| Chain + Gemini | 2 | 2 | 2/2 | 1236.350 ms | 5934 / 171 | 0.0022077 | 2 | 0 |
| ReAct + Gemini | 2 | 2 | 2/2 | 2304.876 ms | 2295 / 236 | 0.0012785 | 4 | 2 `buscar_producto` |
| Total | 4 | 4 | 4/4 | 1770.613 ms | 8229 / 407 | 0.0034862 | 6 | 2 |

Se inspeccionaron las cuatro trazas persistidas: cada una contiene un span raíz de solicitud, span(s) de modelo y span `deterministic_order_engine`; las dos trazas ReAct incluyen llamada(s) a `buscar_producto`. Tokens, costo y llamadas en el JSONL coinciden con atributos root; no se sumaron spans hijos ni se registraron como métricas de run. El proveedor efectivo no aparece en las respuestas ni en el root, por lo que se informa como no disponible, no se infiere de la lista de endpoints.

Runs finales completos:

- Chain/Gemini: `4909e380691f460a8e6220ce0f83cbc8`.
- ReAct/Gemini: `c17d8d52db484ced97c0c5ca9d7e26a5`.

Al comenzar la ejecución, MLflow tardó en hacer indexables los traces tras la respuesta HTTP. El evaluador detuvo nuevas solicitudes cuando faltó el costo, preservó las respuestas ya terminadas y reanudó solo los pares incompletos después de conciliar sus roots; no repitió casos completados. Se aumentó la espera acotada de consulta (fuera de la medición HTTP) y se agregó prueba de regresión. Tres runs intermedios se conservaron con tag `evaluation.status=superseded_trace_index_delay`; los dos runs arriba son los finales completos. Gasto dentro del límite y cuatro pedidos en total.

## Archivos reproducibles

- `f08d1_gemini.jsonl`, `f08d1_gemini.json`, `f08d1_gemini.csv`, `f08d1_gemini.summary.json`.
- Los artefactos `trace_links` enlazan los cuatro trace IDs con el run por arquitectura/modelo.
- Ver decisiones D27 y suite: 151 aprobadas, 0 fallidas, 2 omitidas.

La muestra sólo verifica compatibilidad, salida estructurada, herramientas, trazas, presupuesto y camino HTTP. No se utilizaron los 36 casos propios, no se ejecutaron los 480 pedidos (120 casos × cuatro configuraciones), no se ajustaron arquitecturas y no se eligió champion.
