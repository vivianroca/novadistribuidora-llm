# F08-D2 — ejecución factorial interrumpida por conciliación de costo

Fecha: 2026-11-28. Estado: **incompleta; detener y no interpretar como comparación formal**.

## Congelamiento y preflight

- Rama `dev`, HEAD `6e4f14e6b9c29fb54f97fb8b0915b6cf4e5bf0d2`.
- Checkpoint producto/evaluador: `checkpoints/f08d2_preflight.tar.gz`, SHA-256 `c8a5b1149b130dd77612e39a7ace2a8498b8511eeddb9bdee8f489fc603fba5a`. Contiene código, configuración no secreta, pruebas y documentación; excluye `.env`, Parquet e insumos oficiales.
- Hash código/configuración congelado: `3de4a6417d480cbf45c13fc48a442920359475ada24291ea847368458897d88c`. Hash de configuración de ejecución: `8eb5573ba4b90ac7f7b128b6139a5a662bf678307ba769e29161290ae0fed2e8`.
- Hash oficial `ejemplos/mensajes_dev.jsonl`: `0726c2d4a8391b436f3a3dd4993484548f7d764ec42cd23569090ead8920a45f`; hash de casos propios: `1d2467d1d3a0d11b6f07454655a050aa40695359c39449e09686140995a8d1e5`. Los cinco Parquet y restantes hashes están en `checkpoints/f08d2_preflight.json`.
- Preflight: pytest 154 aprobadas, 0 fallidas, 2 omitidas; API y MLflow saludables; ambos modelos con disponibilidad, tools y salida estructurada verificadas. No se detectaron claves OpenRouter ni insumos oficiales rastreados en Git; `.env` está ignorado.
- Saldo de clave consultado antes: USD 4.968799894; crédito de cuenta: USD 9.968799894. Presupuesto configurado USD 3.00, reserva USD 0.02 por solicitud, reintentos 0. La actualización posterior dejó USD 4.916394724 en la clave.

## Alcance efectivamente ejecutado

Se cargaron 84 casos oficiales y 36 propios, en el orden determinista de semilla 20261128. Se completaron **76 de 480** solicitudes: 19 por configuración, sobre los mismos 19 casos (13 oficiales y 6 propios). Las configuraciones se rotaron por caso:

| ID | Configuración | Filas guardadas | Run MLflow |
|---|---|---:|---|
| E01 | DeepSeek + Chain | 19 | `a29d8230985943d69ac83db4b556329e` |
| E02 | DeepSeek + ReAct | 19 | `d4d2a082e1ac4ec495d30629cae40317` |
| E03 | Gemini + Chain | 19 | `c5f484b9d7484d4b8fcd76b69025a31a` |
| E04 | Gemini + ReAct | 19 | `c663c950a4e3476db2faecbea3cdc042` |

Los cuatro runs están dentro de `novadistribuidora-f08-factorial`, etiquetados `F08-D2-formal`, con modelo, arquitectura y configuración E01–E04. Incluyen métricas parciales globales, por origen y tipo, y artefactos de trazas. La matriz no está completa y los runs no representan resultados finales.

| Configuración | OEM | Latencia HTTP media | Tokens entrada/salida disponibles | Costo conciliado | Llamadas LLM | Herramientas |
|---|---:|---:|---:|---:|---:|---|
| E01 DeepSeek + Chain | 19/19 | 1987.119 ms | 78145 / 6710 | USD 0.007861411 | 19 | — |
| E02 DeepSeek + ReAct | 19/19 | 2747.567 ms | 72592 / 8461 | USD 0.008708376 | 37 | buscar_producto ×16; consultar_historial ×2 |
| E03 Gemini + Chain | 19/19 | 1233.219 ms | 56461 / 1714 | USD 0.021223300 | 19 | — |
| E04 Gemini + ReAct | 17/19 | 2207.201 ms | 25555 / 2725 | USD 0.014479000 | 41 | buscar_producto ×16; consultar_historial ×2; consultar_producto ×1 |
| **Total parcial** | **74/76** | **2043.776 ms** | **232753 / 19610** | **USD 0.052272087 conocidos** | **116** | buscar_producto ×32; consultar_historial ×4; consultar_producto ×1 |

Por origen: oficiales 52 filas (OEM 0.980769; costo disponible para 51); propios 24 (OEM 0.958333; un error de ejecución). Hay una ejecución con HTTP 503 que se contabiliza como error, no se reintentó:

- E013, ReAct + Gemini: HTTP 503, 2765.940 ms, 1588/58 tokens, USD 0.0006214, 4 llamadas; traza `tr-fbba7e7c26e3f20791b535849179966e`.

## Causa de la interrupción

En la fila 76, D069, ReAct + DeepSeek respondió HTTP 200 en 1483.823 ms, pero el evaluador no pudo recuperar tokens, costo ni llamadas del span raíz dentro del período de espera. El ID `tr-1398054833e2b37eb6a28b76f62c921b` quedó en el JSONL, pero `MlflowClient.get_trace` devolvió `INTERNAL_ERROR`; health de MLflow seguía en `OK`. La ejecución detuvo las nuevas solicitudes antes de iniciar otra, según la barrera de presupuesto.

El endpoint de saldo mostró una reducción de USD 0.052405170 durante el lote, mientras que las 75 solicitudes con costo conciliado suman USD 0.052272087. La diferencia de USD 0.000133083 no puede atribuirse con certeza a D069 frente a posible consumo concurrente; no se imputó ni se inventó un costo por fila. Con un uso no conciliado, no se reanudó el lote. Esta falta de atribución impide validar costos/tokens/calls por configuración para los casos no cubiertos y deja incompleta la comparación. No se modificó código del producto, prompts, herramientas, arquitecturas, scorers ni ground truth durante la corrida.

## Integridad y archivos preservados

- `f08d2_formal.jsonl`, `f08d2_formal.csv`, `f08d2_formal.json` y `f08d2_formal.summary.json` contienen únicamente las 76 solicitudes completadas; cada combinación caso/origen/configuración aparece una sola vez y cada una de las cuatro configuraciones tiene 19 filas.
- Se comprobó que el exportador escribió inicialmente JSON Lines dentro del archivo `.json` (JSON sintácticamente inválido como documento único). Sin alterar filas, después del stop se materializó ese artefacto como un array JSON válido desde el JSONL incremental. El evaluador requiere corrección de exportación antes de futuras corridas; los JSONL y CSV originales permanecen intactos.
- `f08d2_formal_cli.log` conserva el log de ejecución. Los runs y trazas formales parciales permanecen en MLflow; no se borraron runs ni trazas preliminares.
- No se ejecutó el resto de las 404 solicitudes. No se seleccionó champion. `F08-D2`, R27, R28 y R34 permanecen parciales; los resultados anteriores F08-C y F08-D1 continúan separados.
