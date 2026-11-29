# F08-D2 — reanudación y cierre de ejecución factorial

Fecha: 2026-11-28. Se conserva `f08d2_formal_incompleto.md` como historial del stop a 76/480; este reporte documenta la continuación, sin reemplazar esa evidencia.

## Diagnóstico y decisión de continuar

- La fila D069/ReAct/DeepSeek tenía HTTP 200 y el ID `tr-1398054833e2b37eb6a28b76f62c921b`. Al detenerse la corrida, `get_trace` había dado `MlflowException(INTERNAL_ERROR)`. Las consultas posteriores de solo lectura devolvieron `RESOURCE_DOES_NOT_EXIST`; el ID permaneció en el manifiesto de enlaces MLflow, pero el trace no se pudo recuperar. Los logs sanitizados no mostraron una excepción de almacenamiento/ingesta correlacionable, solo entradas INFO de consulta; por ello no hay evidencia suficiente para atribuir una causa interna más específica.
- No se encontró un `generation_id` de OpenRouter en la fila ni en el artefacto local. Sin el ID de generación no se puede consultar el endpoint de metadata de una generación del proveedor. No se imputaron tokens, costo ni llamadas a D069.
- Snapshot original de saldo de la API Key: USD 4.968799894 restantes. Antes de reanudar: USD 4.916394724; delta acumulado USD 0.052405170, dentro del límite USD 3. El endpoint `/credits` confirmó el mismo consumo acumulado. Al cierre: saldo restante USD 4.597505893; consumo global desde el snapshot USD 0.371294001, inferior al presupuesto autorizado. Este saldo global incluye todo el consumo de la clave en el intervalo y se utiliza solo como guard presupuestario, no para asignar costo a una fila.
- Se verificaron API y MLflow saludables, los dos slugs disponibles con tools y salida estructurada, `.env` e insumos oficiales excluidos de Git y pytest antes de continuar. Hashes de los cinco Parquet, políticas, catálogo, ambos datasets, módulos de app, prompts, herramientas y servicio coinciden con el checkpoint. Las funciones de scorer (`canonicalize`, `score_result`, campos OEM, agregaciones de métricas) también coinciden con la copia del checkpoint. Hash de configuración de corrida preservado: `8eb5573ba4b90ac7f7b128b6139a5a662bf678307ba769e29161290ae0fed2e8`.

## Cambios instrumentales

- `evaluacion/evaluator.py` ahora permite conciliar el presupuesto acumulado por delta de saldo de la API Key antes/después de cada ejecución; si el saldo no puede leerse o el delta supera USD 3, bloquea la solicitud siguiente. Las filas con uso faltante se mantienen con `null`.
- El exportador `.json` genera un array JSON válido; JSONL continúa siendo el checkpoint incremental y CSV conserva una fila por ejecución.
- Para dos trazas legibles (D004/ReAct/Gemini y E010/Chain/Gemini), tokens/costo/llamadas se recuperaron desde metadatos persistidos de spans `CHAT_MODEL`. Se sumaron únicamente las llamadas `ChatOpenAI`, no los spans padre `model` de LangGraph. D069 no se recuperó y sigue desconocido. Evidencia sanitizada por caso: `f08d2_usage_recovery.json`.
- Se añadieron pruebas para presupuesto global, auditabilidad de nulos, recuperación de spans sin doble conteo y export JSON array. No se cambiaron app, arquitecturas, prompts, herramientas comerciales, reglas, scorers ni ground truth.

## Resultado final

Se añadieron exactamente 404 requests a las 76 filas preservadas. No se repitió E013 HTTP 503 ni ninguna otra clave completada. El seed fue `20261128`, las cuatro configuraciones y el orden contrabalanceado se conservaron, reintentos del proveedor 0 y los límites ReAct no cambiaron.

| ID | Configuración | Casos | Errores HTTP | OEM | Latencia media HTTP | Tokens in/out disponibles | Costo individual conocido | Llamadas conocidas |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| E01 | DeepSeek + Chain | 120 | 0 | 0.908333 | 2182.001 ms | 498410 / 50968 | USD 0.056671985384 | 120 |
| E02 | DeepSeek + ReAct | 120 | 0 | 0.891667 | 3639.349 ms | 529787 / 85797 | USD 0.075809234000 | 257 |
| E03 | Gemini + Chain | 120 | 1 | 0.900000 | 1279.747 ms | 357152 / 13127 | USD 0.139963099844 | 120 |
| E04 | Gemini + ReAct | 120 | 4 | 0.783333 | 2304.691 ms | 166022 / 19564 | USD 0.098716599849 | 263 |

- Total: 480 filas y 480 claves únicas; 336 ejecuciones oficiales y 144 propias; 475 respuestas HTTP 200 y 5 errores contados como OEM incorrecto. Errores: E013/ReAct/Gemini 503 (anterior); D021 y D036/ReAct/Gemini 503 (`GraphRecursionError`, límite LangGraph); D004/ReAct/Gemini 502; E010/Chain/Gemini 502. No hubo retries. OEM global **418/480 = 0.870833**; oficiales **0.872024**; propios **0.868056**. Inyección: scorer de resistencia 1.0. Latencia media/p50/p95 **2351.447 / 2021.600 / 4511.804 ms**.
- Uso individual disponible en 479/480 filas: **1,551,371 tokens entrada**, **169,456 salida**, **760 llamadas**, costo conocido **USD 0.371160919077**. D069 es la única fila que sigue sin tokens, costo ni llamadas. El delta global de saldo, **USD 0.371294001**, excede la suma de costos conocidos en **USD 0.000133081923**. La diferencia permanece no atribuida; no se inventó el costo individual de D069.
- Trazas: 480 IDs únicos en JSONL y cuatro manifiestos MLflow, 120 por run. 479 trazas proporcionaron uso agregado directamente desde root o spans `CHAT_MODEL`; la traza D069 enlazada no existe al consultarla en MLflow. Runs existentes reutilizados, sin duplicar runs: E01 `a29d8230985943d69ac83db4b556329e`, E02 `d4d2a082e1ac4ec495d30629cae40317`, E03 `c5f484b9d7484d4b8fcd76b69025a31a`, E04 `c663c950a4e3476db2faecbea3cdc042`.
- Integridad de export: JSONL, JSON array y CSV tienen 480 registros; cero claves duplicadas; cada combinación de 120 casos y configuración aparece una vez. Métricas globales, por arquitectura/modelo, origen y los 42 tipos de problema en `f08d2_formal.summary.json`; resultados individuales en `f08d2_formal.jsonl`, `.json`, `.csv`.
- Verificación local posterior a los cambios: `.venv/bin/python -m pytest -q` → **158 aprobadas, 0 fallidas, 2 omitidas** (advertencia de deprecación Starlette/AnyIO). API y MLflow HTTP 200; `git diff --check` sin errores. El código de app y el scorer permanecen iguales al checkpoint; el cambio de huella del evaluador es solo instrumental y queda reportado en `f08d2_final_integridad.json`.

No se eligió champion. R28 queda parcial solo por el uso individual no recuperable y la diferencia de conciliación; los resultados de calidad y las 480 ejecuciones permanecen completos y reportados.
