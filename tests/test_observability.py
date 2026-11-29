"""Pruebas aisladas del SDK MLflow; no acceden a proveedor ni backend externo."""

from contextlib import contextmanager
import os
from types import SimpleNamespace
from unittest.mock import Mock

import app.observability as target
from app.observability import (
    MLflowObservability,
    _omit_payloads,
    _set_fast_fail_transport,
    record_request_attributes,
)
from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda

from app.domain.models import InterpretedOrder, OperationKind, ProductOperation
from app.llm.extractor import OrderExtractor
from app.main import create_app
from app.services.order_service import OrderService


class FakeSpan:
    def __init__(self):
        self.attributes = {}
        self.inputs = {"prompt": "customer message with private text"}
        self.outputs = {"response": "private response"}

    def set_attribute(self, key, value):
        self.attributes[key] = value

    def set_inputs(self, values):
        self.inputs = values

    def set_outputs(self, values):
        self.outputs = values


def test_mlflow_transport_is_bounded_and_never_retries(monkeypatch):
    monkeypatch.setenv("APP_MLFLOW_HTTP_TIMEOUT_SECONDS", "9")
    monkeypatch.setenv("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "7")

    _set_fast_fail_transport(os.environ)

    assert os.environ["MLFLOW_HTTP_REQUEST_TIMEOUT"] == "5"
    assert os.environ["MLFLOW_HTTP_REQUEST_MAX_RETRIES"] == "0"
    assert target.mlflow.environment_variables.MLFLOW_HTTP_REQUEST_TIMEOUT.get() == 5
    assert target.mlflow.environment_variables.MLFLOW_HTTP_REQUEST_MAX_RETRIES.get() == 0


def test_mlflow_transport_uses_safe_default_for_invalid_timeout(monkeypatch):
    monkeypatch.setenv("APP_MLFLOW_HTTP_TIMEOUT_SECONDS", "bad")
    _set_fast_fail_transport(os.environ)
    assert os.environ["MLFLOW_HTTP_REQUEST_TIMEOUT"] == "2"


def test_configure_uses_environment_and_enables_langchain_autolog(monkeypatch):
    monkeypatch.setenv("MLFLOW_OBSERVABILITY_ENABLED", "true")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://mlflow:5000")
    monkeypatch.setenv("MLFLOW_EXPERIMENT_NAME", "orders-test")
    set_uri = Mock()
    autolog = Mock()
    configure_tracing = Mock()
    monkeypatch.setattr(target.mlflow, "set_tracking_uri", set_uri)
    monkeypatch.setattr(target.mlflow.langchain, "autolog", autolog)
    monkeypatch.setattr(target.mlflow.tracing, "configure", configure_tracing)

    telemetry = MLflowObservability()
    telemetry.configure()

    assert telemetry._configured is True
    assert telemetry._tracking_uri == "http://mlflow:5000"
    assert telemetry._experiment_name == "orders-test"
    set_uri.assert_called_once_with("http://mlflow:5000")
    autolog.assert_called_once_with(log_traces=True, run_tracer_inline=True, silent=True)
    configure_tracing.assert_called_once()


def test_root_and_engine_spans_capture_safe_attributes_and_no_payloads(monkeypatch):
    telemetry = MLflowObservability()
    telemetry._configured = True
    telemetry._experiment_ready = True
    telemetry._tracking_uri = "http://mlflow:5000"
    created = []

    @contextmanager
    def start_span(**kwargs):
        span = FakeSpan()
        created.append((kwargs, span))
        yield span

    monkeypatch.setattr(target.mlflow, "start_span", start_span)
    monkeypatch.setattr(target.mlflow, "get_current_active_span", lambda: created[0][1])

    with telemetry.request_span(architecture="react", model="provider/model-id") as root:
        root.set_attributes({"request.outcome": "success", "tokens.input_total": 12})
        record_request_attributes({"model.calls": 2, "model.tools_used": ("buscar_producto",)})
        with telemetry.child_span("deterministic_order_engine") as engine:
            engine.set_attributes({"engine.completed": True})

    root_kwargs, root_span = created[0]
    child_kwargs, child_span = created[1]
    assert root_kwargs == {"name": "order_interpretation_request", "span_type": target.SpanType.CHAIN}
    assert child_kwargs["name"] == "deterministic_order_engine"
    assert root_span.attributes["architecture"] == "react"
    assert root_span.attributes["model"] == "provider/model-id"
    assert root_span.attributes["model.calls"] == 2
    assert root_span.attributes["tokens.input_total"] == 12
    assert child_span.attributes["engine.completed"] is True
    assert root_span.inputs == {"request": "order_interpretation"}

    _omit_payloads(root_span)
    _omit_payloads(child_span)
    assert root_span.inputs == {"redacted": "payload_omitted_by_privacy_policy"}
    assert root_span.outputs == {"redacted": "payload_omitted_by_privacy_policy"}


def test_unavailable_backend_disables_tracing_without_raising(monkeypatch):
    monkeypatch.setenv("MLFLOW_OBSERVABILITY_ENABLED", "true")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://mlflow:5000")
    monkeypatch.setattr(target.mlflow, "set_tracking_uri", Mock())
    monkeypatch.setattr(target.mlflow.langchain, "autolog", Mock())
    monkeypatch.setattr(target.mlflow.tracing, "configure", Mock())
    telemetry = MLflowObservability()
    telemetry.configure()
    monkeypatch.setattr(telemetry, "health", lambda: (False, "mlflow_no_disponible"))

    with telemetry.request_span(architecture="chain", model="configured-model") as span:
        span.set_attributes({"request.outcome": "success"})

    assert telemetry.health() == (False, "mlflow_no_disponible")
    # El fallback usa un span no-op y sigue la ruta de aplicación normalmente.
    assert target.get_active_observability() is None


def test_configuration_failure_is_best_effort_and_does_not_raise(monkeypatch):
    monkeypatch.setenv("MLFLOW_OBSERVABILITY_ENABLED", "true")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://mlflow:5000")
    monkeypatch.setattr(target.mlflow, "set_tracking_uri", Mock(side_effect=RuntimeError("private detail")))
    disable_autolog = Mock()
    monkeypatch.setattr(target.mlflow.langchain, "autolog", disable_autolog)
    telemetry = MLflowObservability()

    telemetry.configure()

    assert telemetry._configured is False
    assert telemetry.health() == (False, "mlflow_configuracion_fallida")
    disable_autolog.assert_called_once_with(disable=True, silent=True)


def test_health_probe_reports_only_sanitized_availability(monkeypatch):
    telemetry = MLflowObservability()
    telemetry._configured = True
    telemetry._tracking_uri = "http://mlflow:5000"
    monkeypatch.setattr(target, "urlopen", Mock(side_effect=OSError("private endpoint detail")))

    assert telemetry.health() == (False, "mlflow_no_disponible")


def test_health_probe_accepts_server_and_selects_experiment(monkeypatch):
    telemetry = MLflowObservability()
    telemetry._configured = True
    telemetry._tracking_uri = "http://mlflow:5000"
    telemetry._experiment_name = "orders"
    monkeypatch.setattr(target, "urlopen", Mock(return_value=SimpleNamespace(status=200, __enter__=lambda self: self, __exit__=lambda *args: None)))
    # Use a real context manager protocol for urlopen's response.
    @contextmanager
    def healthy(*args, **kwargs):
        yield SimpleNamespace(status=200)
    monkeypatch.setattr(target, "urlopen", healthy)
    selected = Mock()
    monkeypatch.setattr(target.mlflow, "set_experiment", selected)
    @contextmanager
    def fake_span(**kwargs):
        yield FakeSpan()
    monkeypatch.setattr(target.mlflow, "start_span", fake_span)

    with telemetry.request_span(architecture="chain", model="model-id"):
        pass

    assert telemetry.health() == (True, None)
    selected.assert_called_once_with(experiment_name="orders")


def test_persisted_http_request_trace_with_local_mlflow(catalog, monkeypatch):
    """Smoke local de persistencia con extractor simulado; requiere solo MLflow OSS."""
    tracking_uri = os.environ.get("MLFLOW_TEST_TRACKING_URI")
    if not tracking_uri:
        import pytest
        pytest.skip("configura MLFLOW_TEST_TRACKING_URI para la prueba local persistida")

    monkeypatch.setenv("MLFLOW_OBSERVABILITY_ENABLED", "true")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", tracking_uri)
    monkeypatch.setenv("MLFLOW_EXPERIMENT_NAME", "novadistribuidora-f07-b-smoke")
    # Reutiliza el modelo tool-calling simulado de las pruebas ReAct; no contacta OpenRouter.
    from test_react_extractor import SimulatedToolCallingModel
    service = OrderService(
        catalog,
        None,
        architecture="react",
        model=SimulatedToolCallingModel(),
    )
    telemetry = MLflowObservability()

    with TestClient(create_app(service=service, mlflow_observability=telemetry)) as client:
        response = client.post("/v1/pedidos/interpretar", json={
            "cliente_id": "C1",
            "fecha_hora": "2026-11-30T13:59",
            "mensajes": ["Quiero 2 cajas de jugo"],
        })
    assert response.status_code == 200, response.text
    trace_id = telemetry.last_trace_id
    assert trace_id
    print(f"persisted_trace_id={trace_id}")
    target.mlflow.flush_trace_async_logging()
    trace = target.mlflow.get_trace(trace_id, flush=True)
    assert trace is not None
    spans = trace.data.spans
    roots = [span for span in spans if span.parent_id is None]
    assert len(roots) == 1
    root = roots[0]
    engine = next(span for span in spans if span.name == "deterministic_order_engine")
    assert root.attributes["architecture"] == "react"
    assert root.attributes["request.outcome"] == "success"
    assert root.attributes["order.status"] == "requiere_revision"
    assert root.attributes["model.calls"] == 2
    assert root.attributes["model.tools_used"] == "buscar_producto"
    assert root.attributes["tokens.input_total"] == 20
    assert root.attributes["tokens.output_total"] == 4
    assert engine.parent_id == root.span_id
    assert any(span.span_type == "TOOL" for span in spans)
    assert sum(span.name == "model" for span in spans) == 2
    assert all("Quiero 2 cajas de jugo" not in str(span.to_dict()) for span in spans)


def test_persisted_chain_autolog_is_nested_under_request_trace(catalog, monkeypatch):
    """Comprueba autolog Chain con un Runnable simulado y backend MLflow local."""
    tracking_uri = os.environ.get("MLFLOW_TEST_TRACKING_URI")
    if not tracking_uri:
        import pytest
        pytest.skip("configura MLFLOW_TEST_TRACKING_URI para la prueba local persistida")

    monkeypatch.setenv("MLFLOW_OBSERVABILITY_ENABLED", "true")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", tracking_uri)
    monkeypatch.setenv("MLFLOW_EXPERIMENT_NAME", "novadistribuidora-f07-b-smoke")
    interpreted = InterpretedOrder(
        es_pedido=True,
        operaciones=(ProductOperation(
            tipo=OperationKind.ADD,
            texto="1 agua pura",
            candidatos_sku=("P-A",),
            cantidad=1,
        ),),
    )
    chain = RunnableLambda(lambda _: interpreted)
    service = OrderService(catalog, OrderExtractor(chain, catalog))
    telemetry = MLflowObservability()
    with TestClient(create_app(service=service, mlflow_observability=telemetry)) as client:
        response = client.post("/v1/pedidos/interpretar", json={
            "cliente_id": "C1",
            "fecha_hora": "2026-11-30T13:59",
            "mensajes": ["1 agua pura"],
        })
    assert response.status_code == 200, response.text
    trace_id = telemetry.last_trace_id
    assert trace_id
    print(f"persisted_chain_trace_id={trace_id}")
    target.mlflow.flush_trace_async_logging()
    trace = target.mlflow.get_trace(trace_id, flush=True)
    assert trace is not None
    spans = trace.data.spans
    roots = [span for span in spans if span.parent_id is None]
    assert len(roots) == 1
    root = roots[0]
    assert root.attributes["architecture"] == "chain"
    assert root.attributes["order.status"] == "confirmado"
    assert any(span.name == "RunnableLambda" and span.parent_id == root.span_id for span in spans)
    assert any(span.name == "deterministic_order_engine" and span.parent_id == root.span_id for span in spans)
    assert all("1 agua pura" not in str(span.to_dict()) for span in spans)
