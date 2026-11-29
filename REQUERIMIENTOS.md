# Matriz de requerimientos — Lab 3
Todos pendientes de implementación. O = obligatorio por enunciado/políticas; P = propuesta técnica o control de trabajo.

| ID | Tipo | Requerimiento | Criterio de aceptación |
|---|---|---|---|
| R01 | P | Repositorio y entorno | Estructura modular, Python 3.12, dev, dependencias fijadas y AGENTS.md. |
| R02 | O | Protección insumos y secretos | Datos y credenciales fuera de Git e imágenes; .env.example sin secretos; montaje lectura. |
| R03 | P | Perfilamiento datos **(completado en F02; ver `PERFILAMIENTO_DATOS.md`)** | Esquemas, llaves, nulos, duplicados, FK, días y tipos comprobados; anomalías y límites de cobertura documentados. |
| R04 | O | Catálogo y alias **(parcial: F05-C; ver `DECISIONES.md` D07–D10)** | Casos reales simple, aceite ambiguo, conversión y corrección ambigua comprobados; el ajuste por alias conservó A06/A07 en llamada real. Faltan errores ortográficos y evaluación más amplia en F08. |
| R05 | O | Ambigüedad e inexistencia **(F03 verificado)** | Pendientes con motivo, fragmento y opciones según política. |
| R06 | O | Cantidades por defecto **(F03 verificado)** | Sin unidad usa venta; sin cantidad usa 1. |
| R07 | O | Conversión exacta **(F03 verificado)** | Sueltas/docenas convertidas por empaque; no exacta → cantidad_no_convertible. |
| R08 | O | Repeticiones/correcciones/exclusiones **(F03 verificado)** | Suma, reemplazo o eliminación en orden de operaciones. |
| R09 | O | Habitual **(F03 verificado para historial disponible)** | Último entregado y mismas cantidades; ignora cancelados; admite agregar/quitar. Sin historial/empate genera error explícito hasta decisión de política. |
| R10 | O | Agotados **(F03 verificado)** | Sustituto disponible misma cantidad, registro; sin sustituto pendiente. |
| R11 | O | Precios y escalas **(F03 verificado)** | Catálogo; mayor porcentaje elegible por categoría y cantidad de línea. |
| R12 | O | Montos **(F03 verificado)** | Decimal mitad hacia arriba por subtotal, total suma. |
| R13 | O | Crédito **(F03 verificado)** | Exceso estricto saldo + total > límite; conservar líneas; motivo solo general. |
| R14 | O | Entrega **(F03 verificado)** | Primera visita posterior a fecha efectiva; corte 14:00 inclusive; sin feriados. |
| R15 | O | Estados **(F03 verificado para casos definidos)** | Tres estados conforme contrato; fuera de alcance sin líneas/total 0/fecha null. Orden vaciada sin líneas ni pendientes queda como error explícito, pendiente de política. |
| R16 | O | Confirmación **(F03 verificado por plantilla)** | Español cordial; mensaje de revisión remite a asesor; el motor no promete productos pendientes ni precios. |
| R17 | O | Seguridad **(parcial: F05-C; ver `DECISIONES.md` D08)** | Mensaje de inyección probado en mock y una llamada real; el motor conservó precio/fecha de fuente determinista. Hace falta evaluación adversarial más amplia. |
| R18 | O | LangChain/OpenRouter **(F05-A/B verificado)** | Fábrica configurable y extractor Pydantic; slug `deepseek/deepseek-v4.1-flash` listado y compatible con `tools`; smoke real completado. Ver `DECISIONES.md` D06–D08. |
| R19 | O | Interpretación **(parcial: F05/F08; ver `DECISIONES.md` D08–D10)** | Casos reales simple, ambiguo, conversión, correcciones, habitual e inyección comprobados; la corrección ambigua conserva opciones. Falta evaluación formal amplia, audio y comparación reproducible de modelos en F08. |
| R20 | O | POST API | Puerto 8000, ruta y campos exactos, 200 contrato completo. |
| R21 | O | Validación HTTP | 404 cliente inexistente, 422 campos faltantes/lista vacía/fecha inválida. |
| R22 | O | Tests sin LLM **(parcial: F04/F05-C/F05-D2/F05-D3/F05-D4)** | 111 pruebas pasan, incluidas selección de arquitectura, búsqueda ambigua y ciclo ReAct con herramientas locales reales; contrato HTTP queda para F06. |
| R23 | O | MLflow tracing | Trazas por solicitud, spans de modelo y negocio; medir tiempo y tokens/costo si disponible. |
| R24 | O | Resiliencia y health | 200 ok/degradado con motivo; caída MLflow no impide respuesta; prueba de interrupción. |
| R25 | O | Docker Compose | API y MLflow levantan con docker compose up según README. |
| R26 | O | Evaluación propia | Casos propios JSONL con id/tipo/entrada/esperado, además de 84 publicados; cubrir vacíos. |
| R27 | O | Comparación | Dos alternativas, mismos casos, calidad/latencia/costo reales, reproducible. |
| R28 | P | Métricas | Exact match pedido y campos, revisión precision/recall, p50/p95, costo; normalizar orden, documentar comparación de texto. |
| R29 | O | Documentación | README reproducible, AGENTS.md, DECISIONES.md con alternativas y elección basada en evidencia. |
| R30 | O | Evidencia | Carpeta evidencia/ con resultados y capturas reales de trazas/evaluaciones. |
| R31 | P | Clon limpio | Reproducir instalación, pruebas y servicio desde clon con datos externos y clave propia. |
| R32 | O | Entrega | Repositorio accesible, tag entrega-lab3; PR dev→main como control propuesto; entregar enlace. |
| R33 | P | Diseño ReAct y compatibilidad **(F05-D1 completado; ver `DECISIONES.md` D11)** | Analizar dependencias instaladas, APIs de LangChain 1.x (`create_agent`, `ToolStrategy`, `@tool`) y definir una alternativa acotada que reutilice el contrato de extracción y el motor determinista; sin cambiar el baseline Chain. |
| R34 | O | Comparación Chain vs ReAct en F08 | Evaluar ambas arquitecturas con el mismo modelo, datos/casos y métricas; registrar calidad, latencia, tokens y costo de forma reproducible. ReAct deberá estar implementado y probado antes de comparar. |
| R35 | O | Herramientas locales tipadas F05-D2 **(implementado y verificado)** | `@tool` de solo lectura para buscar producto conservando ambigüedad, consultar SKU e historial del cliente fijado por la aplicación; salida estructurada, sin exponer datos comerciales ni permitir escritura. 6 pruebas específicas y suite completa (95) aprobadas. Ver `DECISIONES.md` D13. |
| R36 | O | Agente ReAct con salida tipada F05-D3 **(implementación y pruebas locales completadas)** | `create_agent` 1.x con `ToolStrategy(InterpretedOrder)`, herramientas locales y límites configurables; compatible con interfaz Chain, errores controlados y pruebas simuladas del ciclo. No declara validación de proveedor real ni reemplazo de Chain. Ver `DECISIONES.md` D14. |
| R37 | O | Selección e integración Chain/ReAct F05-D4 **(completado; ver `DECISIONES.md` D15–D17)** | `APP_ARCHITECTURE=chain|react`, Chain predeterminado, contrato y motor compartidos; suite 111 aprobada. Chain y ReAct conformes en los cuatro casos reales simples, ambiguos, habitual e inyección. La comparación estadística y selección continúan en F08/R34. |
