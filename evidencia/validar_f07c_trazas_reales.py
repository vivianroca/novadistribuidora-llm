"""Valida trazas de un pedido Chain y otro ReAct con máximo dos POST reales."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import time

import httpx
import mlflow

import validar_f07c as common


ROOT = Path(__file__).resolve().parents[1]
URI = "http://127.0.0.1:5001"
EXPERIMENT = "novadistribuidora-f07c-final"
BODY = {
    "cliente_id": "C001",
    "fecha_hora": "2026-11-28T13:00",
    "mensajes": ["Quiero 2 fardos de Agua Pura Cristal 600 ml"],
}


def one_post(architecture: str, port: int, model: str) -> dict:
    started_wall = int(time.time() * 1000)
    started = time.monotonic()
    response = httpx.post(
        f"http://127.0.0.1:{port}/v1/pedidos/interpretar",
        json=BODY,
        timeout=120,
        trust_env=False,
    )
    latency_ms = round((time.monotonic() - started) * 1000, 3)
    ended_wall = int(time.time() * 1000)
    try:
        payload = response.json()
    except ValueError:
        payload = {}

    trace_data = find_trace(architecture, model, started_wall - 1000, ended_wall + 30000)
    result = {
        "architecture": architecture,
        "http_status": response.status_code,
        "latency_ms": latency_ms,
        "result": {
            "estado": payload.get("estado"),
            "lineas": payload.get("lineas", []),
            "total": payload.get("total"),
            "fecha_entrega": payload.get("fecha_entrega"),
        },
        "trace": trace_data,
        "business_result_ok": (
            response.status_code == 200
            and payload.get("estado") == "confirmado"
            and len(payload.get("lineas", [])) == 1
            and payload["lineas"][0].get("sku") == "B07"
            and payload["lineas"][0].get("cantidad") == 2
        ),
    }
    result["trace"] = wait_for_trace(architecture, model, started_wall - 1000, ended_wall + 30000, trace_data)
    return result


def find_trace(architecture: str, model: str, start_ms: int, end_ms: int) -> dict | None:
    experiment = mlflow.get_experiment_by_name(EXPERIMENT)
    if experiment is None:
        return None
    try:
        traces = mlflow.search_traces(
            locations=[experiment.experiment_id],
            max_results=100,
            return_type="list",
            include_spans=True,
            flush=True,
        )
    except Exception:
        return None
    return _serialize_trace(traces, architecture, model, start_ms, end_ms)


def wait_for_trace(architecture: str, model: str, start_ms: int, end_ms: int, first) -> dict | None:
    if first is not None:
        return first
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        time.sleep(0.5)
        found = find_trace(architecture, model, start_ms, int(time.time() * 1000) + 1000)
        if found is not None:
            return found
    return None


def _serialize_trace(traces, architecture: str, model: str, start_ms: int, end_ms: int) -> dict | None:
    for trace in traces:
        spans = trace.data.spans
        roots = [span for span in spans if span.parent_id is None]
        if len(roots) != 1:
            continue
        root = roots[0]
        attrs = root.attributes
        request_time = getattr(trace.info, "request_time", None)
        if attrs.get("architecture") != architecture or attrs.get("model") != model:
            continue
        if request_time is not None and not start_ms <= request_time <= end_ms:
            continue
        # ReAct wraps each ChatOpenAI span inside the LangGraph `model` node.
        # Count that canonical node once; count ChatOpenAI directly only for Chain,
        # where there is no outer agent model node.
        model_spans = [span for span in spans if span.name.casefold() == "model"]
        if not model_spans:
            model_spans = [
                span for span in spans
                if span.name.casefold() == "chatopenai"
                or str(span.span_type).upper() in {"CHAT_MODEL", "LLM"}
            ]
        provider_child_spans = [span for span in spans if span.name.casefold() == "chatopenai"]
        tool_spans = [span for span in spans if str(span.span_type).upper() == "TOOL"]
        metrics = {
            key: attrs.get(key)
            for key in (
                "architecture", "model", "request.outcome", "request.latency_ms",
                "order.status", "model.calls", "model.tools_used", "tokens.accounting_scope",
                "tokens.input_total", "tokens.output_total", "cost.usd_total",
            )
        }
        return {
            "trace_id": trace.info.trace_id,
            "experiment": EXPERIMENT,
            "root_span": root.name,
            "root_count": len(roots),
            "span_names": [span.name for span in spans],
            "model_span_count": len(model_spans),
            "nested_provider_span_count_not_added_to_calls": len(provider_child_spans),
            "tool_span_names": [span.name for span in tool_spans],
            "engine_span_present": any(span.name == "deterministic_order_engine" for span in spans),
            "root_metrics": metrics,
            "aggregate_metrics_written_once": all(
                sum(key in span.attributes for span in spans) == 1
                for key in ("model.calls", "request.latency_ms", "tokens.input_total", "tokens.output_total", "cost.usd_total")
                if key in attrs
            ),
        }
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-paid", action="store_true")
    if not parser.parse_args().confirm_paid:
        print("Ejecución detenida: requiere --confirm-paid y enviará exactamente dos pedidos.")
        return 2

    mlflow.set_tracking_uri(URI)
    report = {
        "phase": "F07-C final trace validation",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "model": None,
        "provider_retries": 0,
        "react_max_model_calls": 3,
        "requests_identical": True,
        "request_body": BODY,
        "service_health_before": {},
        "runtime_limits": {},
        "orders": [],
        "original_api_untouched": True,
    }
    temporary: list[str] = []
    try:
        for name, url in (("api", "http://127.0.0.1:8000/health"), ("mlflow", f"{URI}/health")):
            response = httpx.get(url, timeout=3, trust_env=False)
            report["service_health_before"][name] = {
                "http_status": response.status_code,
                "healthy": response.status_code == 200,
            }
            if response.status_code != 200:
                raise RuntimeError(f"{name} no está saludable")

        # Ambas instancias usan la imagen API actual y el MLflow existente.
        for architecture, port in (("chain", 8001), ("react", 8002)):
            cid = common.start_temporary_api(
                architecture, port, experiment_name=EXPERIMENT
            )
            temporary.append(cid)
            limits = common.verify_call_limits(cid, architecture)
            report["runtime_limits"][architecture] = limits
            if limits["provider_retries"] != 0:
                raise RuntimeError("reintentos del proveedor no están deshabilitados")
            if architecture == "react" and limits["react_max_model_calls"] != 3:
                raise RuntimeError("límite ReAct no coincide")
            report["model"] = limits["model"]

        # Asegura que el nuevo experimento interno se pueda crear usando Host mlflow:5000.
        result = subprocess.run(
            ["docker", "exec", temporary[0], "python", "-c",
             "import mlflow,os; mlflow.set_tracking_uri(os.environ['MLFLOW_TRACKING_URI']); "
             f"print(mlflow.set_experiment('{EXPERIMENT}').experiment_id)"],
            cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        if result.returncode or not result.stdout.strip().splitlines()[-1].isdigit():
            raise RuntimeError("MLflow no permitió preparar experimento interno")

        report["orders"].append(one_post("chain", 8001, report["model"]))
        report["orders"].append(one_post("react", 8002, report["model"]))
    except Exception as exc:
        report["error_type"] = type(exc).__name__
    finally:
        for cid in temporary:
            subprocess.run(["docker", "stop", cid], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        try:
            response = httpx.get("http://127.0.0.1:8000/health", timeout=3, trust_env=False)
            report["original_api_restored"] = response.status_code == 200
        except httpx.HTTPError:
            report["original_api_restored"] = False

    report["request_count"] = len(report["orders"])
    report["request_limit_respected"] = report["request_count"] <= 2
    report["verification_passed"] = (
        report["request_count"] == 2
        and report["request_limit_respected"]
        and report.get("original_api_restored")
        and all(
            order.get("http_status") == 200
            and order.get("business_result_ok")
            and order.get("trace")
            and order["trace"].get("root_count") == 1
            and order["trace"].get("engine_span_present")
            and order["trace"]["root_metrics"].get("model.calls") == order["trace"].get("model_span_count")
            and (order["architecture"] != "react" or bool(order["trace"].get("tool_span_names")))
            for order in report["orders"]
        )
    )
    report["completed_at_utc"] = datetime.now(timezone.utc).isoformat()
    path = ROOT / "evidencia" / "f07c_trazas_reales.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "evidence": str(path.relative_to(ROOT)),
        "model": report["model"],
        "requests": [
            {"architecture": x.get("architecture"), "http_status": x.get("http_status"),
             "latency_ms": x.get("latency_ms"), "trace_id": (x.get("trace") or {}).get("trace_id")}
            for x in report["orders"]
        ],
        "verification_passed": report["verification_passed"],
        "original_api_restored": report.get("original_api_restored"),
    }, indent=2))
    return 0 if report["verification_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
