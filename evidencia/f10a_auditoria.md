# F10-A — auditoría final y clon limpio

Fecha: 2026-11-29. Rama local: `dev`. Commit validado desde clon: `4a0cfa3` (`test: support clean clone pytest invocation`). La preparación previa de documentación/evidencia quedó en `83b73f5`.

## Auditoría de repositorio y contenido

- Se revisaron los requerimientos y su evidencia, README, plan, decisiones, informe F08-E y enunciado oficial (`referencias/Laboratorio_3_PD_26.pdf`).
- `git status` quedó limpio después de cada commit. `.env`, los cinco Parquet, políticas, catálogo, mensajes oficiales y PDF son ignorados por Git. `.dockerignore` excluye los secretos, insumos y bases/artefactos locales de MLflow; los datos se montan como solo lectura.
- La inspección de objetos alcanzables desde el historial no encontró credenciales ni objetos/rutas de los insumos oficiales. El escaneo de credenciales en los archivos versionados actuales y el historial no encontró patrones de claves/tokens. No se leyó ni imprimió el valor de ninguna credencial.
- CSV, JSON, JSONL e imágenes de evidencia fueron validados. Se corrigieron dos archivos con extensión `.json` que contenían JSONL, convirtiéndolos a arrays JSON y comprobando igualdad de filas con sus JSONL equivalentes: F08-C (24) y F08-D1 (4).
- Los resultados de evaluación contienen predicciones y referencias de catálogo derivadas, necesarias para auditar métricas; no incluyen copias de los Parquet ni mensajes/ground truth oficiales completos. R28 se mantiene parcial: D069 no tiene costo/tokens/llamadas recuperables y no se imputaron.

## Clon e instalación reproducible

Se creó un clon local nuevo desde `dev`, se colocaron fuera del índice los cinco Parquet y los insumos oficiales según el procedimiento README, y se proporcionó `.env` solo para runtime con permisos `0600`. El directorio temporal quedó en `/private/tmp/novadistribuidora-f10a-final-20261129`.

- Python 3.12; `pip install -e '.[dev]'` y `pip check`: completados, sin dependencias rotas.
- Se detectó y corrigió que el ejecutable `pytest` no importaba `evaluacion` en el clon. `pyproject.toml` fija `pythonpath = ["."]`; el comando README funciona en el clon.
- Suite desde clon: **158 aprobadas, 0 fallidas, 2 omitidas**, una advertencia deprecada de Starlette/AnyIO.
- `docker compose config -q`: pasó. `docker compose up --build -d`: imagen de API construida e imágenes/servicios iniciados en un proyecto aislado.
- API `18081`: contenedor healthy, `GET /health` HTTP 200 (`estado=ok`), OpenAPI HTTP 200 con `/health` y `/v1/pedidos/interpretar`.
- MLflow 3.18.0 `15002`: contenedor healthy y `/health` HTTP 200. Los mounts `/app/datos`, `/app/politicas.md`, `/app/catalogo_problemas.md`, `/app/ejemplos/mensajes_dev.jsonl` y `/app/referencias` reportaron solo lectura.
- Configuración efectiva comprobada sin mostrar credenciales: `APP_ARCHITECTURE=chain`, `OPENROUTER_MODEL=deepseek/deepseek-v4.1-flash`; la clave estaba presente.
- No se enviaron solicitudes de pedidos ni llamadas a OpenRouter. Se detuvo exclusivamente el proyecto Compose temporal con `down` sin `-v`; sus volúmenes propios permanecen. Los servicios y volúmenes previos no se tocaron.

## Reproducibilidad F08-E

El módulo `evaluacion.analizar_f08e` se ejecutó desde el clon con salida fuera del repositorio y sin `--log-mlflow`. Resultado: 480 filas, OEM global `0.8708333333333333`, 5 errores de ejecución, Pareto E01/E03. Las claves/hash, métricas globales y desgloses por configuración, origen, tipo, Pareto y selección coinciden exactamente con `evidencia/f08e/analysis.json` (`differences=[]`). Cobertura de uso: 479/480; D069 permanece desconocido.

Hashes SHA-256 comprobados:

- `evidencia/f08d2_formal.jsonl`: `3a34b2c592b94575fc92875d7145d79da680806766867ca9c77930d0d5eec64e`
- `evaluacion/casos_propios.jsonl`: `1d2467d1d3a0d11b6f07454655a050aa40695359c39449e09686140995a8d1e5`
- `evidencia/f08e/analysis.json`: `0f39f74289656c70009f61da2a420a876c9d46487547417f2b569ebaae2d85f4`

## Estado para entrega

R01, R02 y R31 verificados. R28 queda parcial por D069. R04, R17 y R19 mantienen las limitaciones de cobertura y calidad documentadas. R32 permanece pendiente: no se probó acceso remoto, no se hizo push, no se creó tag ni PR.
