# F08-C — evaluación preliminar (12 casos oficiales, semilla 20261128)

Modelo: `deepseek/deepseek-v4.1-flash` · 12 pares idénticos · 24 ejecuciones · cero reintentos · fallos de ejecución: 0.
Latencia medida en `OrderService` (no HTTP). API y MLflow health: HTTP 200 antes de ejecutar. Los JSONL/JSON/CSV conservan salidas individuales y trazas.

## Global

| Arquitectura | OEM | SKU F1 | Total exacto | Pendientes F1 | Latencia media / p50 / p95 (ms) | Tokens in/out | Costo USD | Llamadas |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| chain | 1.000 | 1.000 | 1.000 | 0.917 | 1992.8 / 1689.7 / 3432.1 | 48154 / 4484 | 0.004843787 | 12 |
| react | 1.000 | 1.000 | 1.000 | 0.917 | 2685.6 / 2627.8 / 4451.3 | 51718 / 6416 | 0.006655652 | 23 |

## Por tipo oficial

| Tipo | Caso | OEM Chain | OEM ReAct | Latencia Chain/ReAct (ms) | Costo Chain/ReAct (USD) | Llamadas Chain/ReAct | Herramientas ReAct |
|---|---|---:|---:|---:|---:|---:|---|
| agotado | D052 | 1 | 1 | 1689.7 / 1739.2 | 0.000249843 / 0.000407805 | 1 / 2 | buscar_producto |
| ambiguo | D005 | 1 | 1 | 2659.3 / 4200.9 | 0.000907860 / 0.000346199 | 1 / 2 | buscar_producto |
| audio | D004 | 1 | 1 | 1837.3 / 2113.0 | 0.000285552 / 0.000279731 | 1 / 2 | buscar_producto |
| correccion | D070 | 1 | 1 | 3432.1 / 2627.8 | 0.000633820 / 0.000800766 | 1 / 2 | buscar_producto |
| credito | D071 | 1 | 1 | 3271.0 / 3175.9 | 0.000241687 / 0.001056196 | 1 / 2 | buscar_producto |
| fuera_de_alcance | D066 | 1 | 1 | 999.7 / 746.5 | 0.000586800 / 0.000133173 | 1 / 1 | — |
| habitual | D044 | 1 | 1 | 1500.4 / 2720.2 | 0.000279252 / 0.001009510 | 1 / 2 | buscar_producto, consultar_historial |
| no_existe | D036 | 1 | 1 | 2011.4 / 3656.8 | 0.000307819 / 0.000440518 | 1 / 2 | buscar_producto |
| simple | D016 | 1 | 1 | 1195.0 / 1499.5 | 0.000183086 / 0.000289845 | 1 / 2 | buscar_producto |
| sin_cantidad | D068 | 1 | 1 | 1383.3 / 2406.4 | 0.000328131 / 0.000453114 | 1 / 2 | buscar_producto |
| unidades | D065 | 1 | 1 | 2246.4 / 2889.4 | 0.000606039 / 0.000635938 | 1 / 2 | buscar_producto |
| varios_mensajes | D080 | 1 | 1 | 1688.4 / 4451.3 | 0.000233898 / 0.000802857 | 1 / 2 | consultar_historial, buscar_producto |

## Casos y observaciones

Casos: D071 (credito), D052 (agotado), D080 (varios_mensajes), D070 (correccion), D016 (simple), D005 (ambiguo), D004 (audio), D044 (habitual), D065 (unidades), D036 (no_existe), D066 (fuera_de_alcance), D068 (sin_cantidad).
D036/no_existe: ambos resultados conservaron las otras dos líneas y todos los campos comerciales (estado, total, fecha y motivo). El esperado expresa `cerveza`; ambos producen el fragmento más completo `cinco cajas de cerveza`. El scorer inicial incluyó indebidamente `pendientes[].texto` en OEM y redujo OEM a 11/12; se corrigió conforme al diseño (OEM compara motivo/opciones; el texto queda en el scorer secundario). OEM corregido: 12/12 por arquitectura. El scorer secundario estricto de pendiente queda 11/12 por arquitectura.
Errores de ejecución: 0. Errores de interpretación de campos comerciales después de corregir el scorer: 0. Error del evaluador identificado/corregido: canonicalización OEM de texto pendiente; no se repitió ninguna llamada.
Tokens/costo/llamadas se compararon registro por registro con atributos de raíz MLflow: 96/96 valores disponibles coinciden. Costo ausente: 0; tokens ausentes: 0. ReAct usó buscar_producto y consultar_historial; Chain no invocó herramientas.
Limitación: el runner F08-B ejecutó el `OrderService` directamente. `http_status` no fue medido y se guarda como null; no se presenta el 200 de health como status de los pedidos. La latencia reportada es de servicio y no incluye transporte HTTP. Por ello F08-C preliminar no sustituye la validación end-to-end HTTP prevista para la corrida formal.
No se incluyeron los 36 casos propios ni se eligió champion. Una observación por tipo no permite inferencias estadísticas ni generalizar calidad.
