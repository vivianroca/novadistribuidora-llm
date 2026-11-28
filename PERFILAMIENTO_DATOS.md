# F02 — Perfilamiento de datos

**Estado:** completado el 2026-11-28. Los cinco Parquet fueron leídos con PyArrow 19.0.1 desde Python 3.12.16. Los insumos originales no se modificaron.

## Esquemas y calidad estructural

| Archivo | Dimensión (filas × columnas) | Tipos lógicos | Nulos | Llave comprobada |
|---|---:|---|---|---|
| `productos.parquet` | 44 × 10 | Texto: `sku`, `nombre`, `marca`, `categoria`, `presentacion`, `unidad_venta`, `sustituto_sku`; entero: `unidades_por_empaque`; decimal binario (`double`): `precio`; booleano: `disponible` | `sustituto_sku`: 40; demás: 0 | `sku`: única, sin nulos ni duplicados |
| `sinonimos.parquet` | 50 × 2 | Texto: `sku`, `alias` | 0 | (`sku`, `alias`): única; alias duplicados entre SKU: 0 |
| `precios_escala.parquet` | 8 × 3 | Texto: `categoria`; enteros: `cantidad_minima`, `descuento_pct` | 0 | (`categoria`, `cantidad_minima`): única |
| `clientes.parquet` | 40 × 7 | Texto: `cliente_id`, `nombre_tienda`, `propietario`, `municipio`, `dias_visita`; enteros: `limite_credito`, `saldo_pendiente` | 0 | `cliente_id`: única, sin nulos ni duplicados |
| `historial_pedidos.parquet` | 976 × 6 | Texto: `pedido_id`, `cliente_id`, `sku`, `estado`; timestamp sin zona: `fecha_entrega`; entero: `cantidad` | 0 | (`pedido_id`, `sku`): única; 240 pedidos agrupados, hasta 6 líneas por pedido |

No hay filas duplicadas completas. Los campos que deberían ser positivos cumplen: precio, unidades por empaque, límite y saldo de crédito, cantidad histórica, umbral y porcentaje de descuento. Precios: 35–480; unidades por empaque: 1–25; descuento: 2–5 %.

## Integridad y formatos observados

- Cero referencias rotas: alias→producto, historial→cliente/producto y sustituto→producto.
- Las cinco categorías de producto tienen reglas de escala y todas las categorías de escala tienen productos. No hay umbrales repetidos dentro de una categoría.
- Hay 37 productos disponibles y 7 agotados. Los 4 agotados con sustituto apuntan a un producto disponible; los otros 3 no tienen sustituto.
- Historial: 933 filas `entregado`, 43 `cancelado`; cantidades 1–4; fechas del 2026-10-03 al 2026-11-20. Los encabezados de cada `pedido_id` mantienen cliente, fecha y estado. No hay empate en la fecha del último pedido entregado por cliente.
- `dias_visita` es texto con días en español separados por coma; valores distintos observados: `lunes,jueves`, `lunes,miércoles,viernes`, `martes,viernes`, `miércoles,sábado`, `sábado`. Se requiere interpretar acentos y espacios al calcular rutas.
- `fecha_entrega` es `timestamp[ms]` sin zona horaria; `precio` es `double`. Al implementar fechas y montos, se debe respetar la fecha local de Guatemala y construir `Decimal` desde la representación decimal del precio (por ejemplo, `Decimal(str(precio))`), no desde el binario.

## Políticas y casos esperados

`politicas.md` define las reglas de catálogo, cantidades, correcciones, pedidos habituales, sustituciones, descuentos, crédito, ruta, estados y mensaje al cliente. `catalogo_problemas.md` presenta 13 tipos de problema como ejemplos no exhaustivos. El JSONL tiene 84 filas válidas con `id`, `tipo`, `entrada` y `esperado`; incluye 12 tipos: simple (19), ambiguo (7), habitual (8), fuera_de_alcance (5), agotado (6), crédito (5), no_existe (4), unidades (9), sin_cantidad (4), corrección (7), varios_mensajes (7) y audio (3).

Se compararon los 84 esperados contra catálogo y políticas: **cero discrepancias** en SKU/precio, descuento por categoría y umbral, subtotal redondeado a dos decimales, suma de total, motivo de crédito (`saldo + total > límite`), estados, opciones de ambigüedad, sustituciones y primera visita posterior a la fecha efectiva aplicando el corte de 14:00. Los cinco casos fuera de alcance tienen líneas vacías, total cero y fecha nula. Todas las referencias de cliente de entrada existen. Ningún esperado contiene `cliente_id` ni `mensaje_cliente`, por lo que esos campos no pueden validarse usando este fixture.

## Vacíos para fases posteriores

- Ninguno de los 84 casos cubre una conversión no exacta (`cantidad_no_convertible`); el plan ya reserva casos propios para F08.
- No hay entradas exactamente a las 13:59 ni a las 14:00. Hay ejemplos a ambos lados del corte, pero no prueban el límite exacto.
- `opciones` no tenía semántica definida para pendientes distintos de ambigüedad. En los casos de agotado sin sustituto, el esperado contiene el SKU agotado que se pidió (por ejemplo, `P04`, `S02`, `A13`), no una alternativa disponible. Decisión del usuario para F03: conservar ese SKU en `opciones`; ver `DECISIONES.md`.

## Reproducción

Entorno preparado con `python3.12 -m venv .venv` e instalación de `.[dev]`. Verificación mediante lecturas PyArrow y comprobaciones de llaves, nulos, duplicados, integridad, dominios y los campos esperados indicados arriba. No se ejecutó lógica de negocio ni se llamó a OpenRouter.
