"""Valida F07-C con cinco pedidos reales como máximo y restaura MLflow siempre.

Requiere contenedores Compose activos, `.env` local configurado y `.venv` con MLflow.
No imprime ni lee claves de forma visible; el proveedor se configura en los procesos
temporales de API. Las únicas llamadas pagadas son los cinco POST definidos aquí.
"""

from __future__ import annotations

from datetime import datetime, timezone
import argparse
import json
import os
from pathlib import Path
import subprocess
import time
from typing import Any

import httpx
import mlflow


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_PATH = ROOT / "evidencia" / "f07c_resiliencia.json"
MLFLOW_URI = "http://127.0.0.1:5001"
MLFLOW_EXPERIMENT = "novadistribuidora-f07c"
REQUEST_BODY = {
    "cliente_id": "C001",
    "fecha_hora": "2026-11-28T13:00",
    "mensajes": ["Quiero 2 fardos de Agua Pura Cristal 600 ml"],
}


class VerificationError(RuntimeError):
    pass


def docker(*args: str, env: dict[str, str] | None = None) -> str:
    merged_env = os.environ.copy()
    merged_env["MLFLOW_PORT"] = "5001"
    if env:
        merged_env.update(env)
    result = subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        env=merged_env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode:
        # No almacenar stderr completo: jamás propagar valores de Compose/env_file.
        raise VerificationError(f"docker compose {' '.join(args[:2])} falló (exit={result.returncode})")
    return result.stdout.strip()


def wait_http(url: str, *, expected_status: int, timeout_seconds: float = 60.0) -> tuple[bool, int | None]:
    deadline = time.monotonic() + timeout_seconds
    last_status = None
    while time.monotonic() < deadline:
        try:
            response = httpx.get(url, timeout=2.0, trust_env=False)
            last_status = response.status_code
            if last_status == expected_status:
                return True, last_status
        except httpx.HTTPError:
            last_status = None
        time.sleep(0.4)
    return False, last_status


def start_temporary_api(
    architecture: str,
    host_port: int,
    *,
    experiment_name: str = MLFLOW_EXPERIMENT,
) -> str:
    overrides = [
        "--detach", "--rm", "--no-deps",
        "--publish", f"127.0.0.1:{host_port}:8000",
        "--env", f"APP_ARCHITECTURE={architecture}",
        "--env", "OPENROUTER_MAX_RETRIES=0",
        "--env", "APP_REACT_MAX_MODEL_CALLS=3",
        "--env", "APP_REACT_MAX_ITERATIONS=4",
        "--env", "APP_REACT_TIMEOUT_SECONDS=60",
        "--env", "MLFLOW_TRACKING_URI=http://mlflow:5000",
        "--env", "MLFLOW_EXPERIMENT_NAME=" + experiment_name,
        "--env", "MLFLOW_OBSERVABILITY_ENABLED=true",
        "api",
    ]
    container_id = docker("run", *overrides)
    if len(container_id) < 12:
        raise VerificationError(f"No se pudo iniciar la API temporal {architecture}")
    healthy, status = wait_http(f"http://127.0.0.1:{host_port}/health", expected_status=200)
    if not healthy:
        raise VerificationError(f"API temporal {architecture} no inició; health={status}")
    return container_id


def verify_call_limits(container_id: str, expected_architecture: str) -> dict[str, Any]:
    code = (
        "from app.llm.openrouter import OpenRouterSettings; "
        "from app.llm.react_extractor import ReActSettings; "
        "import os; s=OpenRouterSettings.from_env(); "
        "print(s.model + '|' + str(s.max_retries) + '|' + "
        "os.environ.get('APP_ARCHITECTURE','chain') + '|' + "
        "str(ReActSettings.from_env().max_model_calls))"
    )
    result = subprocess.run(
        ["docker", "exec", container_id, "python", "-c", code],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode:
        raise VerificationError(f"No se pudieron verificar límites para {expected_architecture}")
    fields = result.stdout.strip().split("|")
    if len(fields) != 4 or fields[1] != "0" or fields[2] != expected_architecture:
        raise VerificationError(f"Límites de proveedor/arquitectura no coinciden para {expected_architecture}")
    if expected_architecture == "react" and fields[3] != "3":
        raise VerificationError("El límite efectivo de llamadas ReAct no es 3")
    return {
        "architecture": fields[2],
        "model": fields[0],
        "provider_retries": int(fields[1]),
        "react_max_model_calls": int(fields[3]),
    }


def find_trace(start_ms: int, end_ms: int, architecture: str) -> dict[str, Any] | None:
    try:
        mlflow.flush_trace_async_logging()
        experiment = mlflow.get_experiment_by_name(MLFLOW_EXPERIMENT)
        if experiment is None:
            return None
        traces = mlflow.search_traces(
            locations=[experiment.experiment_id],
            filter_string=f"trace.timestamp_ms >= {start_ms} AND trace.timestamp_ms <= {end_ms}",
            max_results=10,
            return_type="list",
            include_spans=True,
            flush=True,
        )
    except Exception as exc:
        return {"trace_lookup_error_type": type(exc).__name__}
    for trace in traces:
        spans = trace.data.spans
        roots = [span for span in spans if span.parent_id is None]
        if len(roots) != 1:
            continue
        root = roots[0]
        attributes = root.attributes
        if attributes.get("architecture") != architecture:
            continue
        return {
            "trace_id": trace.info.trace_id,
            "experiment_id": trace.info.experiment_id,
            "root_span": root.name,
            "attributes": {
                key: attributes[key]
                for key in (
                    "architecture", "model", "request.outcome", "request.latency_ms",
                    "tokens.input_total", "tokens.output_total", "cost.usd_total",
                    "model.calls", "model.tools_used", "order.status", "order.lines_count",
                )
                if key in attributes
            },
            "spans": [
                {"name": span.name, "type": str(span.span_type), "parent_id": span.parent_id}
                for span in spans
            ],
            "span_checks": {
                "one_root": True,
                "engine_span": any(span.name == "deterministic_order_engine" for span in spans),
                "model_call_metric": bool(attributes.get("model.calls", 0)),
                "model_call_spans": [
                    span.name for span in spans
                    if span.name == "model"
                    or "chatopenai" in span.name.casefold()
                    or str(span.span_type) in {"CHAT_MODEL", "LLM"}
                ],
                "latency_metric": "request.latency_ms" in attributes,
                "input_tokens": attributes.get("tokens.input_total"),
                "output_tokens": attributes.get("tokens.output_total"),
                "cost_usd": attributes.get("cost.usd_total"),
                "tool_spans": [span.name for span in spans if str(span.span_type) == "TOOL"],
                "tools_used": attributes.get("model.tools_used"),
            },
        }
    return None


def post_order(label: str, architecture: str, port: int, *, expect_trace: bool) -> dict[str, Any]:
    started_at = time.time()
    started_ms = int(started_at * 1000)
    started_mono = time.monotonic()
    response_status = None
    response_body: Any = None
    request_error = None
    # Una sola llamada HTTP; httpx no reintenta solicitudes ni llamadas al proveedor.
    try:
        response = httpx.post(
            f"http://127.0.0.1:{port}/v1/pedidos/interpretar",
            json=REQUEST_BODY,
            timeout=120.0,
            trust_env=False,
        )
        response_status = response.status_code
        try:
            response_body = response.json()
        except ValueError:
            response_body = {"detail": "respuesta no JSON"}
    except httpx.HTTPError as exc:
        request_error = type(exc).__name__
    latency_ms = round((time.monotonic() - started_mono) * 1000, 3)
    ended_ms = int(time.time() * 1000)

    trace = find_trace(started_ms - 1000, ended_ms + 1000, architecture) if expect_trace else None
    return {
        "label": label,
        "architecture": architecture,
        "input": REQUEST_BODY,
        "http_status": response_status,
        "http_response": response_body,
        "request_error_type": request_error,
        "latency_ms": latency_ms,
        "trace": trace,
        "trace_expected": expect_trace,
        "trace_persisted": bool(trace and trace.get("trace_id")),
        "expected_business_result": bool(
            response_status == 200
            and isinstance(response_body, dict)
            and response_body.get("estado") == "confirmado"
            and len(response_body.get("lineas", ())) == 1
            and response_body["lineas"][0].get("sku") == "B07"
            and response_body["lineas"][0].get("cantidad") == 2
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--confirm-paid", action="store_true",
        help="autoriza explícitamente hasta cinco pedidos reales a OpenRouter",
    )
    if not parser.parse_args().confirm_paid:
        print("Ejecución detenida: requiere --confirm-paid para enviar pedidos reales.")
        return 2

    mlflow.set_tracking_uri(MLFLOW_URI)
    report: dict[str, Any] = {
        "phase": "F07-C",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "model": None,
        "provider_retries": 0,
        "react_max_model_calls": 3,
        "host_ports": {"api_original": 8000, "chain_temp": 8001, "react_temp": 8002, "mlflow": 5001},
        "internal_mlflow_uri": "http://mlflow:5000",
        "request_count": 0,
        "checks": [],
        "orders": [],
        "restoration": {"mlflow_started": False, "original_api_untouched": True},
    }
    temporary_containers: list[str] = []
    original_mlflow_running = False
    mlflow_stopped = False
    chain_port, react_port = 8001, 8002

    try:
        compose_config = subprocess.run(
            ["docker", "compose", "config", "-q"], cwd=ROOT,
            env={**os.environ, "MLFLOW_PORT": "5001"},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        report["checks"].append({"name": "compose_config_q", "passed": compose_config.returncode == 0})
        if compose_config.returncode:
            raise VerificationError("docker compose config -q no pasó")

        api_ok, api_status = wait_http("http://127.0.0.1:8000/health", expected_status=200)
        mlflow_ok, mlflow_status = wait_http(f"{MLFLOW_URI}/health", expected_status=200)
        original_mlflow_running = mlflow_ok
        report["checks"].append({"name": "initial_health", "api_http": api_status, "mlflow_http": mlflow_status, "passed": api_ok and mlflow_ok})
        if not api_ok or not mlflow_ok:
            raise VerificationError("API o MLflow no estaban saludables antes de iniciar")

        for architecture, port in (("chain", chain_port), ("react", react_port)):
            container_id = start_temporary_api(architecture, port)
            temporary_containers.append(container_id)
            limits = verify_call_limits(container_id, architecture)
            report["model"] = limits["model"]
            report["checks"].append({"name": f"runtime_limits_{architecture}", "passed": True, **limits})

        initial_chain = post_order("baseline_chain", "chain", chain_port, expect_trace=True)
        report["orders"].append(initial_chain)
        report["request_count"] += 1
        initial_react = post_order("baseline_react", "react", react_port, expect_trace=True)
        report["orders"].append(initial_react)
        report["request_count"] += 1

        stop = subprocess.run(
            ["docker", "compose", "stop", "-t", "10", "mlflow"], cwd=ROOT,
            env={**os.environ, "MLFLOW_PORT": "5001"},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        if stop.returncode:
            raise VerificationError("No se pudo detener exclusivamente el servicio mlflow")
        mlflow_stopped = True
        report["checks"].append({"name": "stop_mlflow_only", "passed": True})
        # Verifica health degradado en ambas instancias sin pasar por el modelo.
        for architecture, port in (("chain", chain_port), ("react", react_port)):
            try:
                health = httpx.get(f"http://127.0.0.1:{port}/health", timeout=5.0, trust_env=False)
                parsed = health.json()
                degraded = health.status_code == 200 and parsed.get("estado") == "degradado"
                report["checks"].append({"name": f"health_mlflow_down_{architecture}", "http_status": health.status_code, "state": parsed.get("estado"), "passed": degraded})
            except Exception as exc:
                degraded = False
                report["checks"].append({"name": f"health_mlflow_down_{architecture}", "error_type": type(exc).__name__, "passed": False})

        outage_chain = post_order("mlflow_down_chain", "chain", chain_port, expect_trace=False)
        report["orders"].append(outage_chain)
        report["request_count"] += 1
        outage_react = post_order("mlflow_down_react", "react", react_port, expect_trace=False)
        report["orders"].append(outage_react)
        report["request_count"] += 1
    except Exception as exc:
        report["run_error_type"] = type(exc).__name__
    finally:
        if mlflow_stopped and original_mlflow_running:
            start = subprocess.run(
                ["docker", "compose", "start", "mlflow"], cwd=ROOT,
                env={**os.environ, "MLFLOW_PORT": "5001"},
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
            )
            if start.returncode:
                up = subprocess.run(
                    ["docker", "compose", "up", "-d", "mlflow"], cwd=ROOT,
                    env={**os.environ, "MLFLOW_PORT": "5001"},
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
                )
                report["restoration"]["mlflow_start_command_passed"] = up.returncode == 0
            else:
                report["restoration"]["mlflow_start_command_passed"] = True
            restored, restored_status = wait_http(f"{MLFLOW_URI}/health", expected_status=200)
            report["restoration"]["mlflow_started"] = restored
            report["restoration"]["mlflow_health_http"] = restored_status
            mlflow_stopped = not restored

    if report["restoration"].get("mlflow_started"):
        api_ok, api_status = wait_http("http://127.0.0.1:8000/health", expected_status=200)
        try:
            api_body = httpx.get("http://127.0.0.1:8000/health", timeout=5.0, trust_env=False).json()
        except Exception:
            api_body = {}
        recovered = api_ok and api_body.get("estado") == "ok"
        report["checks"].append({"name": "health_recovered", "http_status": api_status, "state": api_body.get("estado"), "passed": recovered})

        # Quinto y último pedido: confirma que una nueva traza se vuelve a persistir.
        if len(report["orders"]) == 4 and report["request_count"] < 5:
            recovered_chain = post_order("recovered_chain", "chain", chain_port, expect_trace=True)
            report["orders"].append(recovered_chain)
            report["request_count"] += 1

    # Mantener ambas instancias vivas hasta después del pedido de recuperación.
    # La API Compose original nunca se modifica ni se detiene.
    for container_id in temporary_containers:
        subprocess.run(
            ["docker", "stop", container_id], cwd=ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )

    if len(report["orders"]) >= 2:
        def comparable_response(order):
            body = order.get("http_response")
            if not isinstance(body, dict):
                return None
            fields = ("estado", "lineas", "total", "fecha_entrega", "sustituciones", "pendientes", "motivos_revision")
            return {key: body.get(key) for key in fields}
        report["baseline_comparison"] = {
            "identical_input": True,
            "same_business_result": comparable_response(report["orders"][0]) == comparable_response(report["orders"][1]),
            "chain": comparable_response(report["orders"][0]),
            "react": comparable_response(report["orders"][1]),
        }

    report["restoration"]["original_api_healthy"] = wait_http("http://127.0.0.1:8000/health", expected_status=200)[0]
    report["restoration"]["mlflow_down"] = mlflow_stopped
    report["completed_at_utc"] = datetime.now(timezone.utc).isoformat()
    report["request_limit_respected"] = report["request_count"] <= 5
    EVIDENCE_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    all_http_orders_ok = all(order["http_status"] == 200 for order in report["orders"])
    expected_trace_orders = [order for order in report["orders"] if order["trace_expected"]]
    required_traces_ok = all(order["trace_persisted"] for order in expected_trace_orders)
    trace_metrics_ok = all(
        bool((trace_order.get("trace") or {}).get("trace_id"))
        and (trace_order.get("trace") or {}).get("span_checks", {}).get("one_root")
        and (trace_order.get("trace") or {}).get("span_checks", {}).get("engine_span")
        and (trace_order.get("trace") or {}).get("span_checks", {}).get("model_call_metric")
        and bool((trace_order.get("trace") or {}).get("span_checks", {}).get("model_call_spans"))
        and (trace_order.get("trace") or {}).get("span_checks", {}).get("latency_metric")
        and (trace_order.get("trace") or {}).get("span_checks", {}).get("input_tokens") is not None
        and (trace_order.get("trace") or {}).get("span_checks", {}).get("output_tokens") is not None
        and (
            trace_order["architecture"] != "react"
            or bool((trace_order.get("trace") or {}).get("span_checks", {}).get("tool_spans"))
        )
        for trace_order in expected_trace_orders
    )
    outage_health_ok = all(
        check.get("passed") for check in report["checks"]
        if check["name"].startswith("health_mlflow_down_")
    )
    all_checks_ok = (
        report["request_limit_respected"]
        and report["restoration"]["mlflow_started"]
        and report["restoration"]["original_api_healthy"]
        and all(order["http_status"] == 200 and order["expected_business_result"] for order in report["orders"])
        and all(check.get("passed", True) for check in report["checks"])
        and required_traces_ok
        and trace_metrics_ok
        and outage_health_ok
    )
    report["verification_passed"] = all_checks_ok
    EVIDENCE_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "evidence": str(EVIDENCE_PATH.relative_to(ROOT)),
        "model": report["model"],
        "request_count": report["request_count"],
        "verification_passed": report["verification_passed"],
        "restoration": report["restoration"],
        "orders": [
            {
                "label": order["label"],
                "http_status": order["http_status"],
                "latency_ms": order["latency_ms"],
                "trace_id": (order.get("trace") or {}).get("trace_id"),
            }
            for order in report["orders"]
        ],
    }, ensure_ascii=False, indent=2))
    return 0 if report["verification_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
