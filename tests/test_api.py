"""Pruebas HTTP para ambas arquitecturas, sin dependencia del proveedor externo."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableLambda

from app.domain.engine import NoDeliveredHistoryError
from app.domain.models import InterpretedOrder, OperationKind, ProductOperation
from app.llm.extractor import (
    ExtractionUsage,
    InvalidStructuredOutputError,
    ModelInvocationError,
)
from app.main import create_app
from app.observability import MLflowObservability
from app.services.order_service import OrderService


class ApiReactModel(BaseChatModel):
    """Modelo determinista de prueba que solicita una búsqueda de catálogo local."""

    structured_tool_name: str = ""
    calls: int = 0
    tool_calls_seen: int = 0

    @property
    def _llm_type(self) -> str:
        return "api-test-model"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise AssertionError("el mock usa bind_tools")

    def bind_tools(self, tools, **kwargs):
        tool_names = [tool.name for tool in tools if hasattr(tool, "name")]
        self.structured_tool_name = next(
            name for name in tool_names
            if name not in {"buscar_producto", "consultar_producto", "consultar_historial"}
        )
        return RunnableLambda(self._reply)

    def _reply(self, messages):
        last = messages[-1]
        self.calls += 1
        if isinstance(last, HumanMessage):
            return AIMessage(
                content="",
                usage_metadata={"input_tokens": 5, "output_tokens": 2, "total_tokens": 7},
                tool_calls=[{
                    "name": "buscar_producto",
                    "args": {"referencia": "agua pura"},
                    "id": f"lookup-{self.calls}",
                    "type": "tool_call",
                }],
            )
        if isinstance(last, ToolMessage):
            self.tool_calls_seen += 1
            return AIMessage(
                content="",
                usage_metadata={"input_tokens": 6, "output_tokens": 3, "total_tokens": 9},
                tool_calls=[{
                    "name": self.structured_tool_name,
                    "args": {
                        "es_pedido": True,
                        "operaciones": [{
                            "tipo": "agregar",
                            "texto": "1 agua pura",
                            "candidatos_sku": ["P-A"],
                            "cantidad": 1,
                            "unidad": "venta",
                        }],
                    },
                    "id": f"structured-{self.calls}",
                    "type": "tool_call",
                }],
            )
        raise AssertionError("secuencia inesperada")


def chain_service(catalog):
    extractor = Mock()
    extractor.extract_with_usage.return_value = SimpleNamespace(
        interpreted_order=InterpretedOrder(
            es_pedido=True,
            operaciones=(ProductOperation(
                tipo=OperationKind.ADD,
                texto="1 agua pura",
                candidatos_sku=("P-A",),
                cantidad=1,
            ),),
        ),
        usage=ExtractionUsage(input_tokens=2, output_tokens=1),
    )
    return OrderService(catalog, extractor, architecture="chain"), extractor


@pytest.fixture(params=["chain", "react"])
def api_client(request, catalog):
    if request.param == "chain":
        service, _ = chain_service(catalog)
        model = None
    else:
        model = ApiReactModel()
        service = OrderService(catalog, None, architecture="react", model=model)
    app = create_app(service=service)
    with TestClient(app) as client:
        yield request.param, client, service, model


def payload(message="1 agua pura"):
    return {
        "cliente_id": "C1",
        "fecha_hora": "2026-11-30T13:59",
        "mensajes": [message],
    }


def assert_contract(response):
    assert response.status_code == 200
    body = response.json()
    assert body["cliente_id"] == "C1"
    assert body["estado"] == "confirmado"
    assert body["lineas"][0]["sku"] == "P-A"
    assert Decimal(str(body["total"])) == Decimal("1.01")
    assert set(body) == {
        "cliente_id", "estado", "lineas", "total", "fecha_entrega",
        "sustituciones", "pendientes", "motivos_revision", "mensaje_cliente",
    }


def test_sequential_and_concurrent_http_requests_for_each_architecture(api_client):
    architecture, client, service, model = api_client
    assert_contract(client.post("/v1/pedidos/interpretar", json=payload()))
    assert_contract(client.post("/v1/pedidos/interpretar", json=payload()))
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(
            lambda _: client.post("/v1/pedidos/interpretar", json=payload()),
            range(8),
        ))
    for response in responses:
        assert_contract(response)
    if architecture == "chain":
        assert service._extractor.extract_with_usage.call_count == 10
    else:
        assert model.tool_calls_seen == 10
        assert "P-A" in str(service.catalog.products["P-A"].sku)


def test_request_validation_and_unknown_customer(api_client):
    _, client, _, _ = api_client
    assert client.post("/v1/pedidos/interpretar", json={}).status_code == 422
    assert client.post("/v1/pedidos/interpretar", json=payload()).status_code == 200
    assert client.post(
        "/v1/pedidos/interpretar", json={**payload(), "mensajes": []}
    ).status_code == 422
    assert client.post(
        "/v1/pedidos/interpretar", json={**payload(), "fecha_hora": "2026-02-30T14:00"}
    ).status_code == 422
    assert client.post(
        "/v1/pedidos/interpretar", json={**payload(), "cliente_id": "NOPE"}
    ).status_code == 404


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (InvalidStructuredOutputError("private model output"), 502),
        (ModelInvocationError("private provider detail"), 503),
        (NoDeliveredHistoryError("customer data"), 422),
    ],
)
def test_controlled_engine_and_llm_errors(catalog, error, status):
    extractor = Mock()
    extractor.extract_with_usage.side_effect = error
    app = create_app(service=OrderService(catalog, extractor))
    with TestClient(app) as client:
        response = client.post("/v1/pedidos/interpretar", json=payload())
    assert response.status_code == status
    assert "private" not in response.text and "customer data" not in response.text


def test_health_openapi_and_future_dependency_hook(catalog):
    service, _ = chain_service(catalog)
    app = create_app(service=service, dependency_checks={"mlflow": lambda: False})
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"estado": "degradado", "motivo": "dependencia_no_disponible:mlflow"}
    schema = app.openapi()
    assert "/health" in schema["paths"]
    endpoint = schema["paths"]["/v1/pedidos/interpretar"]["post"]
    assert endpoint["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith("OrderRequest")
    assert endpoint["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith("OrderResponse")


def test_health_ok_and_no_service_returns_degraded(catalog, tmp_path):
    service, _ = chain_service(catalog)
    with TestClient(create_app(service=service, dependency_checks={"mlflow": lambda: True})) as client:
        assert client.get("/health").json() == {"estado": "ok"}
    with TestClient(create_app(data_dir=tmp_path)) as client:
        assert client.get("/health").json()["estado"] == "degradado"


def test_order_processing_continues_when_mlflow_is_unavailable(catalog, monkeypatch):
    service, _ = chain_service(catalog)
    telemetry = MLflowObservability()
    monkeypatch.setattr(telemetry, "configure", lambda: None)
    monkeypatch.setattr(telemetry, "health", lambda: (False, "mlflow_no_disponible"))
    with TestClient(create_app(service=service, mlflow_observability=telemetry)) as client:
        assert client.get("/health").json() == {
            "estado": "degradado", "motivo": "mlflow_no_disponible"
        }
        response = client.post("/v1/pedidos/interpretar", json=payload())
    assert_contract(response)
