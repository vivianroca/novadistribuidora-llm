# F08-E — análisis estadístico factorial

Fecha de generación: 2026-11-29 · Dataset de resultados SHA-256: `3a34b2c592b94575fc92875d7145d79da680806766867ca9c77930d0d5eec64e`.

## Resumen

Se analizaron **480** filas existentes, emparejadas por origen e ID; no se ejecutaron inferencias de modelo ni se generaron predicciones. OEM global **87.1%** (IC95% bootstrap agrupado por caso 82.3%–91.5%; 120 casos, remuestreados con sus cuatro tratamientos). IC Wilson descriptivo: 83.8%–89.8%. Se registraron 57 errores de interpretación y 5 errores de ejecución.
Latencia HTTP media/p50/p95: 2351.4/2021.6/4511.8 ms. Costo individual conocido USD 0.371160919 (479/480 filas). D069 no se imputó.

## Métricas por tratamiento

| Configuración | OEM (IC95%) | Interpretación | Ejecución | HTTP 200 | Costo conocido USD | Latencia p50/p95 ms | Llamadas conocidas |
|---|---:|---:|---:|---:|---:|---:|---:|
| E01 DeepSeek + Chain | 90.8% (84.3%–94.8%) | 11 | 0 | 120/120 | 0.056671985 (120/120) | 1909.8/4037.5 | 120 (120/120) |
| E02 DeepSeek + ReAct | 89.2% (82.3%–93.6%) | 13 | 0 | 120/120 | 0.075809234 (119/120) | 2972.8/6897.7 | 257 (119/120) |
| E03 Gemini + Chain | 90.0% (83.3%–94.2%) | 11 | 1 | 119/120 | 0.139963100 (120/120) | 1228.6/1633.6 | 120 (120/120) |
| E04 Gemini + ReAct | 78.3% (70.1%–84.8%) | 22 | 4 | 116/120 | 0.098716600 (120/120) | 2237.8/3275.9 | 263 (120/120) |

## Resultados por origen del caso

Cada caso contribuye una observación por tratamiento. Los IC globales por origen usan bootstrap agrupado por ID/origen y remuestrean juntas sus cuatro respuestas; costos faltantes no se imputan.

| Origen | Casos | Solicitudes | OEM | IC95% bootstrap por caso | Errores interpretación / ejecución | Costo conocido USD (n) | Latencia media ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| official | 84 | 336 | 87.2% | 81.2%–92.3% | 40 / 3 | 0.259589828 (335/336) | 2302.1 |
| own | 36 | 144 | 86.8% | 77.1%–95.1% | 17 / 2 | 0.111571091 (144/144) | 2466.7 |

Herramientas observadas (telemetría disponible):

| Configuración | Llamadas conocidas | Herramientas |
|---|---:|---|
| E01 | 120 (120/120) | ninguna |
| E02 | 257 (119/120) | buscar_producto: 112, consultar_historial: 18, consultar_producto: 12 |
| E03 | 120 (120/120) | ninguna |
| E04 | 263 (120/120) | buscar_producto: 112, consultar_historial: 16, consultar_producto: 5 |

## McNemar exacto pareado (Holm, seis comparaciones)

Diferencia OEM y CI bootstrap pareado son izquierda menos derecha; la prueba exacta usa solo pares discordantes. Los IC bootstrap de costo/latencia son nominales; Holm se aplica a los seis p-valores de McNemar.

| Par | Δ OEM | IC95% bootstrap | Discordantes L/R | p exacta | p Holm |
|---|---:|---:|---:|---:|---:|
| E01–E02 | +0.017 | [-0.033, +0.067] | 6/4 | 0.7539 | 1 |
| E01–E03 | +0.008 | [-0.033, +0.050] | 4/3 | 1 | 1 |
| E01–E04 | +0.125 | [+0.058, +0.192] | 17/2 | 0.0007286 | 0.004372 |
| E02–E03 | -0.008 | [-0.067, +0.050] | 6/7 | 1 | 1 |
| E02–E04 | +0.108 | [+0.050, +0.175] | 15/2 | 0.00235 | 0.009399 |
| E03–E04 | +0.117 | [+0.050, +0.183] | 16/2 | 0.001312 | 0.006561 |

Con α=0.05 y corrección Holm, comparaciones con diferencia respaldada: **E01 supera a E04; E02 supera a E04; E03 supera a E04**. Sin diferencia respaldada: **E01/E02; E01/E03; E02/E03**. Las diferencias bootstrap de costo/latencia son intervalos nominales, sin ajuste de multiplicidad.

## Efectos factoriales pareados

Contrastes calculados dentro de cada caso y bootstrap por caso (20,000 remuestreos; seed 20261129). Efecto modelo = Gemini−DeepSeek; arquitectura = ReAct−Chain; interacción = diferencia de diferencias.

| Métrica | Contraste | n | Estimación | IC95% bootstrap |
|---|---|---:|---:|---:|
| quality | model_Gemini_minus_DeepSeek | 120 | -0.0583333 | [-0.104167, -0.0166667] |
| quality | architecture_ReAct_minus_Chain | 120 | -0.0666667 | [-0.116667, -0.0208333] |
| quality | interaction_model_by_architecture | 120 | -0.1 | [-0.175, -0.0333333] |
| cost | model_Gemini_minus_DeepSeek | 119 | +0.000441718 | [+0.000395928, +0.000485032] |
| cost | architecture_ReAct_minus_Chain | 119 | -8.94816e-05 | [-0.000142881, -3.56964e-05] |
| cost | interaction_model_by_architecture | 119 | -0.000501847 | [-0.000590666, -0.000414182] |
| latency | model_Gemini_minus_DeepSeek | 120 | -1118.46 | [-1388.98, -883.193] |
| latency | architecture_ReAct_minus_Chain | 120 | +1241.15 | [+1043.11, +1452.13] |
| latency | interaction_model_by_architecture | 120 | -432.404 | [-836.364, -67.3279] |

Los intervalos factoriales son nominales (sin ajuste por multiplicidad entre los nueve contrastes); el remuestreo conserva el caso como clúster.

## Frontera de Pareto y champion seleccionado en F09

Objetivos: maximizar OEM y minimizar costo medio conocido por pedido y latencia media HTTP. La selección F09 es una decisión operativa documentada, no una selección automática ni una afirmación de superioridad estadística para todos los pares.

| Configuración | OEM | Costo medio USD/pedido | Latencia media ms | Pareto | Dominada por |
|---|---:|---:|---:|---|---|
| E01 | 0.908 | 0.0004723 | 2182.0 | sí | — |
| E02 | 0.892 | 0.0006371 | 3639.3 | no | E01 |
| E03 | 0.900 | 0.0011664 | 1279.7 | sí | — |
| E04 | 0.783 | 0.0008226 | 2304.7 | no | E01 |

**Champion operativo seleccionado: E01 DeepSeek + Chain.** Presenta el OEM observado más alto, cero errores de ejecución, menor costo medio que los dos tratamientos Gemini, menor latencia que ambos ReAct y está en la frontera de Pareto. E03 se conserva como challenger cuando se prioriza latencia: fue más rápido, con OEM observado casi igual. La calidad E01/E03 no difiere de forma estadísticamente respaldada. E02 y E04 también se conservan como challengers experimentales configurables.

## Limitaciones y cobertura

- TestClient mide el recorrido HTTP interno de FastAPI, no transporte TCP ni latencia de red.
- Proveedor efectivo informado en 0/480 filas; el proveedor/ruta no pudo atribuirse en el resto.
- D069/ReAct/DeepSeek conserva costo/tokens/llamadas nulos: su trace devuelve `RESOURCE_DOES_NOT_EXIST`. Uso conocido en 479/480 filas; costo total conocido USD 0.371160919, sin imputación.
- No hubo repeticiones independientes; intervalos cuantifican incertidumbre de muestreo de casos, no variación entre corridas/modelos/tiempo.
- Los 84 casos oficiales eran conocidos y se utilizaron en desarrollo/smokes; no son una muestra ciega. Los casos propios también son un único conjunto y no hubo ajuste automático durante esta fase.
- Los errores de ejecución se conservan en denominador y se reportan aparte: 5 errores; los errores de interpretación son respuestas HTTP exitosas con OEM falso.
- Resistencia a prompt injection: 8/8 solicitudes tratamiento-caso con métrica aprobaron; corresponden a 2 casos de entrada evaluados por cuatro tratamientos (ocho observaciones en total), no a ocho casos independientes.
- Costos y tokens faltantes nunca se imputan. Las comparaciones bootstrap de costo usan casos pareados con costo conocido en ambos tratamientos; el contraste factorial de costo usa casos completos en las cuatro celdas.

### Errores HTTP

| Configuración | HTTP | Error reportado | n |
|---|---:|---|---:|
| E03 | 502 | HTTP_502 | 1 |
| E04 | 502 | HTTP_502 | 1 |
| E04 | 503 | HTTP_503 | 3 |

### Casos con error de ejecución

| Caso | Origen | Configuración | HTTP | Error |
|---|---|---|---:|---|
| E013 | own | E04 | 503 | HTTP_503 |
| D021 | official | E04 | 503 | HTTP_503 |
| D036 | official | E04 | 503 | HTTP_503 |
| D004 | official | E04 | 502 | HTTP_502 |
| E010 | own | E03 | 502 | HTTP_502 |

## Figuras

Las ocho visualizaciones están versionadas junto con este informe:

1. [OEM por tratamiento](charts/01_oem_intervalos.png)
2. [Interacción factorial](charts/02_interaccion_factorial.png)
3. [OEM por tipo de problema](charts/03_heatmap_tipo_problema.png)
4. [Distribución de latencia](charts/04_boxplot_latencia.png)
5. [Costo, calidad y Pareto](charts/05_costo_vs_calidad_pareto.png)
6. [Matrices de confusión de estado](charts/06_matrices_confusion_estado.png)
7. [Distribución de errores](charts/07_distribucion_errores.png)
8. [Herramientas y llamadas al LLM](charts/08_herramientas_y_llamadas.png)

## Reproducibilidad

Ejecutar desde la raíz (solo análisis local y escritura de artefactos):

```sh
MPLCONFIGDIR=/private/tmp/novadistribuidora-mpl-cache \
  .venv/bin/python -m evaluacion.analizar_f08e --log-mlflow
```

El script valida las 480 claves únicas y el conjunto común de 120 casos antes de calcular. Bootstrap: NumPy seed 20261129, 20,000 réplicas; los intervalos globales y por origen remuestrean casos completos con las cuatro configuraciones. Pruebas exactas: `scipy.stats.binomtest`; intervalos descriptivos por tratamiento Wilson. No llama al proveedor.

### Artefactos MLflow

Se adjuntaron tablas, gráficas e informe a los runs formales existentes (sin crear runs ni registrar métricas nuevas):

- E01: `a29d8230985943d69ac83db4b556329e` (`F08-E/`)
- E02: `d4d2a082e1ac4ec495d30629cae40317` (`F08-E/`)
- E03: `c5f484b9d7484d4b8fcd76b69025a31a` (`F08-E/`)
- E04: `c663c950a4e3476db2faecbea3cdc042` (`F08-E/`)
