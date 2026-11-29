# NovaDistribuidora · Asistente de pedidos

API para convertir mensajes de WhatsApp en pedidos estructurados. Combina un modelo de lenguaje para interpretar el texto con un motor determinista que valida catálogo, cantidades, precios, descuentos, crédito y fechas de entrega usando las fuentes oficiales.

## Problema de negocio

Los pedidos de tiendas llegan en mensajes breves, fragmentados y con referencias informales a productos. La aplicación organiza esas solicitudes, conserva productos ambiguos como pendientes y calcula el pedido conforme a políticas comerciales. Un modelo puede interpretar lo que pidió el cliente; **no decide importes, crédito, fechas ni el estado comercial**.

## Producto y configuración seleccionada

F09 formaliza **E01: DeepSeek + Chain** como champion operativo. Es la combinación de mayor OEM observado en el factorial, no tuvo errores de ejecución y quedó en la frontera de Pareto. ReAct y Gemini permanecen disponibles como challengers para comparación o pruebas. La evaluación no encontró una diferencia de OEM estadísticamente respaldada entre E01 y E03; el champion es una decisión operativa por balance de calidad, costo, confiabilidad y latencia, no una afirmación de superioridad estadística sobre Gemini + Chain.

La configuración por defecto está en `.env.example`; se puede cambiar modelo y arquitectura desde `.env` sin editar código:

```dotenv
APP_ARCHITECTURE=chain
OPENROUTER_MODEL=deepseek/deepseek-v4.1-flash
```

Valores admitidos para `APP_ARCHITECTURE`: `chain` y `react`. El modelo se selecciona mediante el slug de OpenRouter en `OPENROUTER_MODEL`.

## Arquitectura y flujo

```mermaid
flowchart LR
    C[Cliente HTTP] --> V[FastAPI · validación]
    V --> X[LangChain · Chain o ReAct]
    X --> I[Interpretación Pydantic]
    I --> D[Motor determinista]
    D --> R[Respuesta Pydantic]
    D --> O[Catálogo, alias, reglas e historial oficiales]
    V -. traza best-effort .-> M[MLflow]
```

1. FastAPI valida `cliente_id`, fecha y mensajes.
2. La arquitectura elegida extrae productos, cantidades, unidades, correcciones y exclusiones al mismo esquema tipado.
3. El motor valida las referencias y aplica políticas/datos oficiales para producir la respuesta completa.
4. MLflow registra trazas y métricas de observabilidad. Si MLflow no está disponible, la API responde y su health queda degradado.

### Chain y ReAct

- **Chain (champion):** extracción estructurada directa con contexto del catálogo y alias; una llamada al modelo en el flujo habitual.
- **ReAct (challenger):** agente `create_agent` con salida `ToolStrategy`; puede consultar las herramientas locales y repetir el ciclo dentro de límites de iteraciones, llamadas y tiempo configurables.
- Ambas arquitecturas devuelven el mismo contrato y usan el mismo motor comercial. Chain es el default provisional de operación; ReAct sigue seleccionable mediante `APP_ARCHITECTURE=react`.

### Herramientas locales de ReAct

Herramientas tipadas, de solo lectura:

- `buscar_producto`: busca en catálogo y alias, preservando todos los candidatos ambiguos.
- `consultar_producto`: obtiene información oficial de un SKU.
- `consultar_historial`: consulta el último pedido entregado del cliente que fija la aplicación.

No pueden escribir datos ni determinar precios finales, descuentos, crédito o fechas.

## Fuentes oficiales

El curso proporciona cinco Parquet oficiales, `politicas.md`, `catalogo_problemas.md` y los 84 casos publicados `mensajes_dev.jsonl`. Por confidencialidad y las reglas del laboratorio, estos insumos **no se versionan ni se copian a la imagen**. El conjunto propio de 36 casos está separado en `evaluacion/casos_propios.jsonl`. Docker Compose monta los insumos oficiales como solo lectura.

## Instalación desde un clon limpio

Requisitos: Git, Python 3.12 y, para contenedores, Docker con Compose v2. Después de clonar, coloca los archivos entregados por el curso en las rutas requeridas; esos archivos permanecen locales y están excluidos de Git y de las imágenes:

```sh
mkdir -p datos ejemplos referencias
cp /ruta/insumos-del-curso/*.parquet datos/
cp /ruta/insumos-del-curso/politicas.md .
cp /ruta/insumos-del-curso/catalogo_problemas.md .
cp /ruta/insumos-del-curso/mensajes_dev.jsonl ejemplos/
```

Conserva el PDF del enunciado localmente en `referencias/` si necesitas consultarlo; no se requiere para ejecutar la API.

```sh
REPO_URL="<URL_DEL_REPOSITORIO>" # sustituir por el remoto autorizado del proyecto
git clone "$REPO_URL"
cd novadistribuidora-llm
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'
cp .env.example .env
```

Edita `.env` en tu entorno local y asigna `OPENROUTER_API_KEY`. No subas `.env`; la clave no se incluye en imágenes ni en este repositorio. `OPENROUTER_MODEL` y `APP_ARCHITECTURE` ya parten del champion y se pueden cambiar según el experimento.

Comprueba la suite:

```sh
pytest
```

Inicia la API localmente:

```sh
set -a
source .env
set +a
uvicorn app.main:app --host 0.0.0.0 --port "${API_PORT:-8000}"
```

La configuración local requiere acceso al modelo seleccionado. Las pruebas automatizadas usan mocks y no necesitan OpenRouter.

Al ejecutar la API directamente en el host, `MLFLOW_TRACKING_URI` debe apuntar al puerto publicado (`http://localhost:${MLFLOW_PORT:-5001}` por defecto). Compose reemplaza esta dirección por `http://mlflow:5000` dentro de la red entre servicios.

## Docker Compose

Compose levanta la API y MLflow 3.18.0. Los puertos publicados son configurables mediante `API_PORT` y `MLFLOW_PORT`; los puertos internos permanecen 8000 y 5000, respectivamente. La API utiliza `http://mlflow:5000` dentro de la red Compose.

```sh
docker compose config -q
docker compose up --build -d
docker compose ps
```

Por defecto, la API queda en `http://localhost:8000` y MLflow en `http://localhost:5001`. Para cambiarlos, configura `API_PORT`/`MLFLOW_PORT` en `.env` antes de levantar Compose. Los volúmenes nombrados conservan backend y artefactos de MLflow; los datos oficiales se montan en modo lectura.

## API

Swagger/OpenAPI: `http://localhost:8000/docs` y `http://localhost:8000/openapi.json` (ajusta host port si configuraste `API_PORT`).

### Health

```sh
curl -i http://localhost:8000/health
```

Responde HTTP 200 con `{"estado":"ok"}` o `{"estado":"degradado","motivo":"..."}` cuando MLflow u otra dependencia no está disponible. La caída de MLflow no impide procesar pedidos.

### Interpretar pedido

`POST /v1/pedidos/interpretar` acepta `cliente_id`, fecha local `YYYY-MM-DDTHH:MM` de Guatemala y uno o más mensajes no vacíos. Sustituye `CLIENTE_ID_VALIDO` por un identificador existente en el Parquet de clientes.

```sh
curl -sS -X POST http://localhost:8000/v1/pedidos/interpretar \
  -H 'Content-Type: application/json' \
  -d '{
    "cliente_id": "CLIENTE_ID_VALIDO",
    "fecha_hora": "2026-11-30T10:15",
    "mensajes": ["Buenos días, envíeme 2 fardos del producto que solicita el cliente"]
  }'
```

La respuesta Pydantic incluye `cliente_id`, `estado`, `lineas`, `total`, `fecha_entrega`, `sustituciones`, `pendientes`, `motivos_revision` y `mensaje_cliente`. Los errores de solicitud usan 422; cliente inexistente usa 404; fallos controlados de interpretación se comunican con códigos HTTP del contrato. Consulta el OpenAPI para los esquemas completos. No se presentan precios ni resultados inventados en este ejemplo.

## OpenRouter

La fábrica carga `.env` al iniciar el servicio con `python-dotenv` y `override=False`. Configura sin exponer en logs:

| Variable | Uso |
|---|---|
| `OPENROUTER_API_KEY` | Clave privada de acceso; solo entorno de ejecución. |
| `OPENROUTER_MODEL` | Slug configurable; default `deepseek/deepseek-v4.1-flash`. |
| `OPENROUTER_BASE_URL` | Endpoint compatible; default oficial de OpenRouter. |
| `OPENROUTER_TIMEOUT_SECONDS` | Timeout del proveedor. |
| `OPENROUTER_MAX_RETRIES` | Reintentos del cliente; en evaluaciones se fuerza a cero. |
| `OPENROUTER_TEMPERATURE` | Opcional, si el proveedor/modelo la admite. |

El slug Gemini evaluado fue `google/gemini-3.5-flash-lite`. No se hace ninguna llamada hasta que la aplicación recibe un pedido. Antes de ejecutar solicitudes pagadas revisa modelo, presupuesto y saldo de la cuenta.

## Observabilidad y resiliencia

MLflow registra una traza raíz por solicitud y spans de modelo, herramientas ReAct y motor determinista. Se registran arquitectura/modelo, latencia, tokens, costo, llamadas, herramientas, estado y errores cuando esos metadatos están disponibles. La instrumentación no debe registrar claves ni bloquear el pedido; `/health` muestra degradación y se recupera cuando MLflow vuelve a estar disponible, sin reiniciar la API.

Experimento formal: `novadistribuidora-f08-factorial`; runs originales E01–E04 conservados y etiquetados por F09 con `product.role=champion|challenger`. No se crearon ejecuciones nuevas ni se alteraron métricas.

## Diseño experimental y resultados

F08-D2 comparó las mismas 84 entradas oficiales y 36 propias en las cuatro combinaciones, usando cero reintentos. F08-E emplea análisis pareado por caso, intervalos OEM, McNemar exacta con Holm y bootstrap agrupado por caso para efectos y métricas continuas. Los errores HTTP cuentan como OEM falso. Los resultados oficiales y propios se muestran también separadamente en el [informe estadístico](evidencia/f08e/informe_f08e.md) y en [métricas por origen](evidencia/f08e/metrics_by_origin.csv).

### Comparación factorial (480 solicitudes)

| ID | Modelo + arquitectura | OEM total (IC95% Wilson) | Oficial (84 casos) | Propio (36 casos) | Errores de ejecución | Costo conocido USD | Latencia p50 / p95 ms |
|---|---|---:|---:|---:|---:|---:|---:|
| E01 🏆 | DeepSeek + Chain | 90,8% (84,3–94,8%) | 90,5% | 91,7% | 0 | 0,056672 | 1.910 / 4.038 |
| E02 | DeepSeek + ReAct | 89,2% (82,3–93,6%) | 89,3% | 88,9% | 0 | 0,075809 (119/120) | 2.973 / 6.898 |
| E03 | Gemini + Chain | 90,0% (83,3–94,2%) | 91,7% | 86,1% | 1 | 0,139963 | 1.229 / 1.634 |
| E04 | Gemini + ReAct | 78,3% (70,1–84,8%) | 77,4% | 80,6% | 4 | 0,098717 | 2.238 / 3.276 |

El IC95% global de OEM, agrupado por caso (120 clústeres; los cuatro tratamientos de cada caso se remuestrean juntos), es **82,3%–91,5%**. Wilson por tratamiento se incluye en la tabla para comparación descriptiva.

Con Holm, E01, E02 y E03 superan a E04 en calidad pareada. No hay diferencia estadísticamente respaldada para E01 vs E02, E01 vs E03 ni E02 vs E03. Aunque E03 tiene la menor latencia, cuesta más que E01 y no demostró mejor OEM que este. E01 ofrece el balance operacional seleccionado. E03 permanece en Pareto como opción de baja latencia.

La métrica de prompt injection es **8/8 solicitudes tratamiento-caso**, derivadas de **2 mensajes propios × 4 tratamientos**; no son ocho casos independientes. La evaluación observó 57 errores de interpretación y cinco errores de ejecución.

### Evidencia visual

Las ocho figuras están organizadas en [`evidencia/f08e/charts/`](evidencia/f08e/charts/) y el [índice de figuras](evidencia/f08e/README.md) las vincula con tablas exportables y runs MLflow.

## Limitaciones conocidas

- TestClient mide el recorrido interno de FastAPI, no transporte TCP ni latencia de red.
- El proveedor/ruta efectiva no fue reportado en 0/480 resultados.
- No hubo repeticiones independientes: el bootstrap representa variación entre casos, no entre corridas.
- Los 84 casos oficiales eran conocidos durante desarrollo y smokes; no constituyen una muestra ciega. Los 36 casos propios son un solo conjunto.
- D069/ReAct/DeepSeek no tiene traza recuperable; costo, tokens y llamadas permanecen desconocidos. El costo conocido es USD 0,371160919077 en 479/480 filas. El delta global supera esa suma por USD 0,000133081923; no se asigna ni imputa.
- R28 permanece parcial. Diferencias de costo/latencia y contrastes factoriales se reportan con intervalos nominales; el ajuste de multiplicidad se aplicó a las seis pruebas de McNemar.
- La suite completa de reglas no resuelve conductas para las que la política fuente no define resultado, como pedido vaciado por exclusiones. El audio no fue evaluado.

## Evidencia reproducible

- [Informe F08-E](evidencia/f08e/informe_f08e.md), [métricas JSON](evidencia/f08e/analysis.json) y [índice de artefactos](evidencia/f08e/README.md).
- [D30 y decisiones](DECISIONES.md), [plan](PLAN.md), [matriz de requerimientos](REQUERIMIENTOS.md) y [diseño experimental](evaluacion/DISENO_EXPERIMENTAL.md).
- Reproducir análisis, tablas y figuras sin inferencias: `MPLCONFIGDIR=/private/tmp/novadistribuidora-mpl-cache .venv/bin/python -m evaluacion.analizar_f08e`.
- Para volver a adjuntar los artefactos locales a los cuatro runs existentes: añadir `--log-mlflow`. Este comando solo escribe artefactos/tags en MLflow; no crea runs ni registra métricas ni llama OpenRouter.
