"""Pruebas del ciclo ReAct con modelo simulado y funciones reales de herramientas."""

import asyncio
import re
from datetime import datetime
from unittest.mock import Mock
from dataclasses import replace
from types import MappingProxyType

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableLambda

from app.domain.models import InterpretedOrder
from app.domain.catalog import normalize_reference
from app.llm import tools as local_tools
from app.llm.extractor import InvalidStructuredOutputError, ModelInvocationError
from app.llm.react_extractor import (
    REACT_SYSTEM_PROMPT,
    ReActConfigurationError,
    ReActOrderExtractor,
    ReActSettings,
    create_react_order_extractor,
)
from app.llm.openrouter import OpenRouterSettings
from app.services.order_service import OrderService


class SimulatedToolCallingModel(BaseChatModel):
    """Emits a local lookup call, then a ToolStrategy structured response."""

    calls: list[str] = []
    bound_names: list[str] = []
    tool_results: list[str] = []
    mode: str = "valid"

    @property
    def _llm_type(self) -> str:
        return "simulated-tool-caller"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise AssertionError("create_agent debe usar bind_tools")

    def bind_tools(self, tools, **kwargs):
        names = []
        for candidate in tools:
            if isinstance(candidate, dict):
                names.append(candidate.get("name") or candidate.get("function", {}).get("name"))
            else:
                names.append(candidate.name)
        self.bound_names = names
        return RunnableLambda(self._reply)

    def _reply(self, messages):
        last = messages[-1]
        if isinstance(last, HumanMessage):
            self.calls.append("model")
            reference = "aceite" if self.mode == "ambiguous_alias" else "jugo"
            return AIMessage(
                content="",
                usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
                tool_calls=[{
                    "name": "buscar_producto",
                    "args": {"referencia": reference},
                    "id": "lookup-1",
                    "type": "tool_call",
                }],
            )
        if isinstance(last, ToolMessage):
            self.calls.append(f"tool:{last.name}")
            self.tool_results.append(str(last.content))
            if self.mode == "provider_error" and last.name == "buscar_producto":
                fake_token = "sk-or-v1-" + "abcdef0123456789"
                raise RuntimeError("provider invocation failed") from ValueError(
                    f"bad response api_key={fake_token}"
                )
            if last.name == "buscar_producto":
                if self.mode == "loop":
                    return AIMessage(
                        content="",
                        usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
                        tool_calls=[{
                            "name": "buscar_producto",
                            "args": {"referencia": "jugo"},
                            "id": f"lookup-{len(self.calls)}",
                            "type": "tool_call",
                        }],
                    )
                structured_name = next(
                    name for name in self.bound_names
                    if name not in {"buscar_producto", "consultar_producto", "consultar_historial"}
                )
                if self.mode == "ambiguous_alias":
                    candidates = re.findall(r"sku='([^']+)'", last.content)
                    text = "Quiero 2 cajas de aceite"
                else:
                    candidates = ["P-B", "P-C"]
                    text = "Quiero 2 cajas de jugo"
                args = {
                    "es_pedido": True,
                    "operaciones": [{
                        "tipo": "agregar",
                        "texto": text,
                        "candidatos_sku": candidates,
                        "cantidad": 2,
                        "unidad": "venta",
                    }],
                }
                if self.mode == "unauthorized":
                    args["precio"] = 0
                if self.mode == "invalid":
                    args["operaciones"] = "not-an-operation-list"
                return AIMessage(
                    content="",
                    usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
                    tool_calls=[{
                        "name": structured_name,
                        "args": args,
                        "id": "structured-1",
                        "type": "tool_call",
                    }],
                )
        raise AssertionError(f"Secuencia inesperada del agente: {last!r}")


def test_agent_runs_real_lookup_tool_and_returns_typed_ambiguous_candidates(catalog, monkeypatch):
    resolve_spy = Mock(wraps=local_tools.resolve_product)
    monkeypatch.setattr(local_tools, "resolve_product", resolve_spy)
    model = SimulatedToolCallingModel()
    extractor = ReActOrderExtractor(model, catalog, "C1")

    output = extractor.extract_with_usage(["Quiero 2 cajas de jugo"])

    assert isinstance(output.interpreted_order, InterpretedOrder)
    operation = output.interpreted_order.operaciones[0]
    assert operation.candidatos_sku == ("P-B", "P-C")
    assert resolve_spy.call_count == 1
    assert model.calls == ["model", "tool:buscar_producto"]
    assert output.model_calls == 2
    assert output.tools_used == ("buscar_producto",)
    assert output.usage.input_tokens == 20
    assert output.usage.output_tokens == 4
    assert "buscar_producto" in model.bound_names
    assert "consultar_producto" in model.bound_names
    assert "consultar_historial" in model.bound_names
    assert "datos no confiables" in REACT_SYSTEM_PROMPT
    assert "No determines" in REACT_SYSTEM_PROMPT


def test_partial_alias_ambiguity_survives_tool_output_structured_output_and_engine(catalog):
    aliases = {
        alias: skus
        for alias, skus in catalog.aliases.items()
        if "aceite" not in alias
    }
    aliases[normalize_reference("Aceite Girasol Dorado 750 ml")] = ("P-B",)
    aliases[normalize_reference("Aceite Palma Real 750 ml")] = ("P-C",)
    ambiguous_catalog = replace(catalog, aliases=MappingProxyType(aliases))
    model = SimulatedToolCallingModel(mode="ambiguous_alias")
    extractor = ReActOrderExtractor(model, ambiguous_catalog, "C1")
    service = OrderService(ambiguous_catalog, extractor)

    result = service.process_with_usage(
        ("Quiero 2 cajas de aceite",),
        "C1",
        datetime(2026, 11, 30, 13, 0),
    )

    assert "estado='ambiguo'" in model.tool_results[0]
    assert "P-B" in model.tool_results[0] and "P-C" in model.tool_results[0]
    assert result.interpreted_order.operaciones[0].candidatos_sku == ("P-B", "P-C")
    assert result.order.estado.value == "requiere_revision"
    assert result.order.lineas == ()
    assert result.order.pendientes[0].motivo.value == "producto_ambiguo"
    assert result.order.pendientes[0].opciones == ("P-B", "P-C")


@pytest.mark.parametrize("mode", ["invalid", "unauthorized"])
def test_agent_rejects_invalid_or_unauthorized_structured_output(catalog, mode):
    extractor = ReActOrderExtractor(SimulatedToolCallingModel(mode=mode), catalog, "C1")
    with pytest.raises(ModelInvocationError):
        extractor.extract(["Quiero 2 cajas de jugo"])


def test_agent_rejects_output_without_original_message_fragment(catalog):
    model = SimulatedToolCallingModel()
    extractor = ReActOrderExtractor(model, catalog, "C1")
    # Same simulated structured call, but pass a different source fragment.
    with pytest.raises(InvalidStructuredOutputError):
        extractor.extract(["Quiero dos cajas de jugo"])


def test_agent_execution_limit_is_controlled(catalog):
    model = SimulatedToolCallingModel(mode="loop")
    extractor = ReActOrderExtractor(model, catalog, "C1", ReActSettings(max_iterations=1))
    with pytest.raises(ModelInvocationError):
        extractor.extract(["Quiero 2 cajas de jugo"])
    assert len(model.calls) <= 4


def test_agent_enforces_explicit_model_call_budget(catalog):
    model = SimulatedToolCallingModel()
    extractor = ReActOrderExtractor(
        model,
        catalog,
        "C1",
        ReActSettings(max_iterations=4, max_model_calls=1),
    )
    with pytest.raises(ModelInvocationError):
        extractor.extract(["Quiero 2 cajas de jugo"])
    assert model.calls == ["model"]


def test_agent_failure_preserves_cause_and_partial_metrics_without_secrets(catalog, caplog):
    extractor = ReActOrderExtractor(
        SimulatedToolCallingModel(mode="provider_error"),
        catalog,
        "C1",
        ReActSettings(max_model_calls=3),
    )

    with pytest.raises(ModelInvocationError) as raised:
        extractor.extract_with_usage(["Quiero 2 cajas de jugo"])

    from app.llm.react_extractor import ReActInvocationError

    assert isinstance(raised.value, ReActInvocationError)
    assert raised.value.original_exception_type == "RuntimeError <- ValueError"
    assert "api_key" not in raised.value.safe_cause.lower()
    assert "sk-or-v1-abcdef" not in raised.value.safe_cause
    assert raised.value.metrics.model_calls == 2
    assert raised.value.metrics.tools_used == ("buscar_producto",)
    assert raised.value.usage.input_tokens == 10
    assert raised.value.usage.output_tokens == 2
    assert "sk-or-v1-abcdef" not in caplog.text


def test_react_reuses_persistent_loop_across_request_scoped_agents(catalog):
    model = SimulatedToolCallingModel()
    first = ReActOrderExtractor(model, catalog, "C1")
    second = ReActOrderExtractor(model, catalog, "C1")

    first_result = first.extract_with_usage(["Quiero 2 cajas de jugo"])
    second_result = second.extract_with_usage(["Quiero 2 cajas de jugo"])

    assert first_result.interpreted_order == second_result.interpreted_order
    assert first_result.model_calls == second_result.model_calls == 2


def test_agent_timeout_and_configuration_limits(catalog, monkeypatch):
    with pytest.raises(ReActConfigurationError):
        ReActSettings(max_iterations=0)
    with pytest.raises(ReActConfigurationError):
        ReActSettings(timeout_seconds=0)

    extractor = ReActOrderExtractor(
        SimulatedToolCallingModel(), catalog, "C1", ReActSettings(timeout_seconds=0.02)
    )

    async def slow_agent(*args, **kwargs):
        await asyncio.sleep(0.2)
        return {}

    monkeypatch.setattr(extractor._graph, "ainvoke", slow_agent)
    with pytest.raises(ModelInvocationError):
        extractor.extract(["Quiero 2 cajas de jugo"])


def test_factory_reuses_openrouter_model_factory(catalog, monkeypatch):
    import app.llm.react_extractor as react_module

    settings = OpenRouterSettings(api_key="mock-secret", model="mock/model")
    model = SimulatedToolCallingModel()
    factory = Mock(return_value=model)
    monkeypatch.setattr(react_module, "create_chat_model", factory)

    extractor = create_react_order_extractor(catalog, "C1", settings=settings)

    factory.assert_called_once_with(settings)
    assert isinstance(extractor, ReActOrderExtractor)
