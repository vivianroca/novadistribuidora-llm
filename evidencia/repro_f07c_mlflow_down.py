"""Reproduce el fin de una traza LangChain con MLflow Compose detenido.

No lee ni muestra credenciales y no llama a modelos externos. Detiene solamente
el servicio `mlflow`, y lo reinicia en finally.
"""

from __future__ import annotations

from multiprocessing import Pipe, Process
import os
from pathlib import Path
import subprocess
import time
import json

ROOT = Path(__file__).resolve().parents[1]
URI = "http://127.0.0.1:5001"


def child(connection) -> None:
    os.environ["MLFLOW_TRACKING_URI"] = URI
    os.environ["MLFLOW_EXPERIMENT_NAME"] = "novadistribuidora-f07c-diagnostico"
    os.environ["MLFLOW_OBSERVABILITY_ENABLED"] = "true"
    from fastapi.testclient import TestClient
    from langchain_core.runnables import RunnableLambda
    from app.observability import observability

    try:
        observability.configure()
        ready = observability._ensure_experiment()
        if not ready:
            connection.send({"ready": False})
            return
        # Inicializa el proveedor/span processor mientras el backend está disponible.
        with observability.request_span(architecture="chain", model="mock-local"):
            pass
        connection.send({"ready": True})
        from app.domain.catalog import Catalog
        from app.domain.models import InterpretedOrder, OperationKind, ProductOperation
        from app.llm.extractor import OrderExtractor
        from app.main import create_app
        from app.services.order_service import OrderService

        catalog = Catalog.from_parquet(ROOT / "datos")
        interpreted = InterpretedOrder(es_pedido=True, operaciones=(ProductOperation(
            tipo=OperationKind.ADD,
            texto="Agua Pura Cristal 600 ml",
            candidatos_sku=("B07",),
            cantidad=2,
        ),))
        chain = RunnableLambda(lambda _: interpreted)
        service = OrderService(catalog, OrderExtractor(chain, catalog))

        def simulated_post():
            started = time.monotonic()
            with TestClient(create_app(service=service, mlflow_observability=observability)) as client:
                health = client.get("/health")
                response = client.post("/v1/pedidos/interpretar", json={
                    "cliente_id": "C001",
                    "fecha_hora": "2026-11-28T13:00",
                    "mensajes": ["Quiero 2 fardos de Agua Pura Cristal 600 ml"],
                })
            body = response.json()
            return {
                "elapsed_ms": round((time.monotonic() - started) * 1000, 3),
                "health_http_status": health.status_code,
                "health_state": health.json().get("estado"),
                "http_status": response.status_code,
                "order_state": body.get("estado"),
                "sku": body.get("lineas", [{}])[0].get("sku") if body.get("lineas") else None,
                "trace_id": observability.last_trace_id,
            }

        if connection.recv() != "down-request":
            return
        down_result = simulated_post()
        connection.send({"down_request": down_result})
        if connection.recv() != "after-recovery":
            return
        recovered_result = simulated_post()
        import mlflow
        trace_id = recovered_result.get("trace_id")
        mlflow.flush_trace_async_logging()
        trace = mlflow.get_trace(trace_id, flush=True) if trace_id else None
        recovered_result["trace_persisted"] = trace is not None
        recovered_result["span_names"] = [s.name for s in trace.data.spans] if trace else []
        connection.send({"recovered_request": recovered_result})
    except BaseException as exc:
        connection.send({"finished": True, "error_type": type(exc).__name__})
    finally:
        connection.close()


def compose(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "compose", *args], cwd=ROOT,
        env={**os.environ, "MLFLOW_PORT": "5001"},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
    )


def main() -> int:
    from urllib.request import urlopen

    with urlopen(f"{URI}/health", timeout=3) as response:
        if response.status != 200:
            raise RuntimeError("MLflow no estaba saludable antes de reproducir")
    parent, child_pipe = Pipe()
    process = Process(target=child, args=(child_pipe,))
    stopped = False
    result = {"reproduction": "F07-C", "model": "RunnableLambda local", "provider_calls": 0}
    was_stopped = False
    try:
        process.start()
        if not parent.poll(20):
            raise RuntimeError("proceso de diagnóstico no inicializó MLflow")
        ready = parent.recv()
        result["experiment_initialized_before_stop"] = ready.get("ready") is True
        if not ready.get("ready"):
            raise RuntimeError("no se pudo inicializar experimento de diagnóstico")
        stopped_result = compose("stop", "-t", "10", "mlflow")
        if stopped_result.returncode:
            raise RuntimeError("no se pudo detener únicamente mlflow")
        stopped = True
        was_stopped = True
        parent.send("down-request")
        if parent.poll(15):
            result.update(parent.recv())
        else:
            result["down_request"] = {"finished": False, "timeout_seconds": 15}
            process.terminate()
        result["server_stopped_for_test"] = True

        start = compose("start", "mlflow")
        if start.returncode:
            compose("up", "-d", "mlflow")
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            try:
                with urlopen(f"{URI}/health", timeout=2) as response:
                    if response.status == 200:
                        result["restored"] = True
                        stopped = False
                        break
            except Exception:
                time.sleep(0.3)
        if result.get("restored") and process.is_alive():
            parent.send("after-recovery")
            if parent.poll(20):
                result.update(parent.recv())
            else:
                result["recovered_request"] = {"finished": False, "timeout_seconds": 20}
    finally:
        if process.is_alive():
            process.terminate()
        process.join(timeout=5)
        if stopped:
            start = compose("start", "mlflow")
            if start.returncode:
                compose("up", "-d", "mlflow")
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                try:
                    with urlopen(f"{URI}/health", timeout=2) as response:
                        if response.status == 200:
                            result["restored"] = True
                            break
                except Exception:
                    time.sleep(0.3)
            result.setdefault("restored", False)
    result["health_after_restore"] = result["restored"]
    (ROOT / "evidencia" / "repro_f07c_mlflow_down.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, indent=2))
    return 0 if result.get("restored") and result.get("experiment_initialized_before_stop") else 1


if __name__ == "__main__":
    raise SystemExit(main())
