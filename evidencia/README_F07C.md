# F07-C — evidencia parcial de resiliencia

`f07c_resiliencia.json` conserva la salida sanitizada de la validación corregida. Se enviaron cinco POST reales en total: dos con MLflow disponible, dos con MLflow detenido y el pedido tras recuperación. No se reintentó ningún pedido ni se repitieron llamadas al proveedor. La API original siguió en 8000; MLflow se detuvo y reinició sin borrar volúmenes.

Los cinco POST de la validación corregida dieron HTTP 200; todos confirmaron B07 x2, Q120.00 y fecha 2026-11-30. Latencias: Chain base 3.255 s, ReAct base 2.957 s, Chain con MLflow abajo 2.690 s, ReAct con MLflow abajo 2.306 s y Chain después de restaurar 1.459 s. Health transitó `ok → degradado → ok`; las dos peticiones durante la caída respondieron sin esperas prolongadas. El detalle histórico de la regresión anterior se conserva por separado en `f07c_regresion_anterior.md`.

MLflow 3.18.0 rechazaba el `Host` interno `mlflow:5000` con 403 `Invalid Host header`, aunque `/health` devolvía 200. Se añadió allowlist explícita. Las llamadas reales ocurrieron antes de ese arreglo, así que no hay trazas ni tokens/costo/herramientas reales atribuibles a los pedidos. Después del arreglo, pruebas con Chain y ReAct simulados persistieron las trazas `tr-641a4b8fd8e83d7b1e3e84eff2ce993b` y `tr-2f68e3231ce8abc2e2702cefc9aa3d9f`; ReAct confirmó herramienta y tokens del fixture. Además, el repro mantuvo el mismo proceso API a través de MLflow abajo/arriba, y luego persistió la traza `tr-0db185cc86a9e94828e2fada3a8ba52c` sin reiniciar el proceso. No repetir pedidos: se usó el máximo de cinco. La API original y MLflow están saludables.

`validar_f07c.py` maneja búsquedas de traza nulas, conserva las API temporales hasta el quinto POST y exige `--confirm-paid`. No debe ejecutarse de nuevo sin autorización nueva: ya se consumió el máximo de cinco pedidos. El repro local de caída con modelo simulado está registrado en `repro_f07c_mlflow_down.json`.

## Cierre de la verificación de trazas

Con autorización separada se enviaron dos pedidos idénticos adicionales, uno por arquitectura, sin reintentos y con ReAct limitado a tres llamadas. Resultados, latencias, tokens, costos y trazas persistidas están en `f07c_trazas_reales.json`. IDs: Chain `tr-4c0194b6681a5b29c88293187dc14926`; ReAct `tr-7f2dc588133c7d07798edcf9146f360e`. El API original no se modificó; los procesos temporales se cerraron. No se volvió a interrumpir MLflow.
