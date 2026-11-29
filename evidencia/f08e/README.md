# Índice de evidencia F08-E

Informe del análisis de los 480 resultados F08-D2. El script y sus parámetros están descritos en el [informe](informe_f08e.md); el objeto [analysis.json](analysis.json) conserva los agregados, hashes y métricas reproducibles.

## Visualizaciones

### Calidad y diseño factorial

1. OEM e intervalos por tratamiento — [PNG](charts/01_oem_intervalos.png)

   ![OEM por tratamiento](charts/01_oem_intervalos.png)

2. Interacción de modelo y arquitectura — [PNG](charts/02_interaccion_factorial.png)

   ![Interacción factorial](charts/02_interaccion_factorial.png)

3. OEM por tipo de problema — [PNG](charts/03_heatmap_tipo_problema.png)

   ![Heatmap por tipo](charts/03_heatmap_tipo_problema.png)

### Costo, latencia y errores

4. Distribución de latencia — [PNG](charts/04_boxplot_latencia.png)

   ![Boxplot de latencia](charts/04_boxplot_latencia.png)

5. Costo, calidad y Pareto — [PNG](charts/05_costo_vs_calidad_pareto.png)

   ![Costo y calidad](charts/05_costo_vs_calidad_pareto.png)

6. Matrices de confusión de estados — [PNG](charts/06_matrices_confusion_estado.png)

   ![Confusión de estados](charts/06_matrices_confusion_estado.png)

7. Errores de interpretación y ejecución — [PNG](charts/07_distribucion_errores.png)

   ![Distribución de errores](charts/07_distribucion_errores.png)

8. Herramientas y llamadas LLM — [PNG](charts/08_herramientas_y_llamadas.png)

   ![Herramientas y llamadas](charts/08_herramientas_y_llamadas.png)

## Tablas exportables

- [Métricas por configuración](metrics_by_config.csv)
- [Métricas por origen y configuración](metrics_by_origin.csv)
- [Resumen oficial vs propio con bootstrap por caso](metrics_by_source.csv)
- [Métricas por tipo de problema](metrics_by_problem_type.csv)
- [McNemar exacto con Holm y bootstrap pareado](pairwise_mcnemar_holm.csv)
- [Efectos factoriales por bootstrap](factorial_effects_bootstrap.csv)
- [Confusión de estados](state_confusion_counts.csv)
- [Clasificación y casos de error](error_classification.csv), [errores HTTP](http_error_details.csv), [errores individuales](execution_error_cases.csv)
- [Frontera de Pareto](pareto_frontier.csv), [cobertura de métricas](metric_coverage.csv) y [uso de herramientas](tool_usage.csv)

## Runs MLflow existentes

Los cuatro runs formales originales contienen estos artefactos bajo `F08-E/`; se conservaron sus IDs, resultados y métricas.

| Tratamiento | Rol F09 | Run ID |
|---|---|---|
| E01 | Champion | `a29d8230985943d69ac83db4b556329e` |
| E02 | Challenger | `d4d2a082e1ac4ec495d30629cae40317` |
| E03 | Challenger | `c5f484b9d7484d4b8fcd76b69025a31a` |
| E04 | Challenger | `c663c950a4e3476db2faecbea3cdc042` |
