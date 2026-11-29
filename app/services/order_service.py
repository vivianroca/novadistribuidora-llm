"""Orquesta extracción lingüística y cálculo determinista del pedido."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
import os
from typing import Literal

from dotenv import load_dotenv
from langchain_core.language_models import BaseChatModel

from app.domain.catalog import Catalog, normalize_reference
from app.domain.engine import process_order, resolve_product
from app.domain.models import InterpretedOrder, OperationKind, OrderResponse
from app.llm.extractor import ExtractionUsage, OrderExtractor, create_order_extractor
from app.llm.openrouter import OpenRouterSettings, create_chat_model
from app.llm.react_extractor import (
    ReActOrderExtractor,
    ReActSettings,
    create_react_order_extractor,
)
from app.observability import get_active_observability, record_request_attributes


class ServiceOutputError(TypeError):
    """El extractor no respetó el contrato tipado de interpretación."""


class ArchitectureConfigurationError(ValueError):
    """La arquitectura de extracción no es `chain` ni `react`."""


@dataclass(frozen=True, slots=True)
class OrderServiceResult:
    interpreted_order: InterpretedOrder
    order: OrderResponse
    usage: ExtractionUsage
    model_calls: int = 1
    tools_used: tuple[str, ...] = ()


class OrderService:
    """La capa de aplicación pasa solo la interpretación neutral al motor."""

    def __init__(
        self,
        catalog: Catalog,
        extractor: OrderExtractor | ReActOrderExtractor | None,
        *,
        architecture: Literal["chain", "react"] = "chain",
        model: BaseChatModel | None = None,
        react_settings: ReActSettings | None = None,
    ) -> None:
        self._catalog = catalog
        self._extractor = extractor
        self._architecture = architecture
        self._model = model
        self._react_settings = react_settings

    @property
    def architecture(self) -> Literal["chain", "react"]:
        """Arquitectura de extracción seleccionada para el ciclo de vida de la app."""
        return self._architecture

    @property
    def catalog(self) -> Catalog:
        """Catálogo de solo lectura usado para validar la identidad del cliente."""
        return self._catalog

    def process(
        self, messages: Sequence[str], customer_id: str, received_at: datetime
    ) -> OrderResponse:
        return self.process_with_usage(messages, customer_id, received_at).order

    def process_with_usage(
        self, messages: Sequence[str], customer_id: str, received_at: datetime
    ) -> OrderServiceResult:
        extractor = self._extractor
        if self._architecture == "react":
            if self._model is None:
                raise ServiceOutputError("Falta el modelo configurado para la arquitectura ReAct")
            extractor = create_react_order_extractor(
                self._catalog,
                customer_id,
                model=self._model,
                react_settings=self._react_settings,
            )
        if extractor is None:
            raise ServiceOutputError("No hay extractor configurado para la arquitectura seleccionada")

        extraction = extractor.extract_with_usage(messages)
        model_calls = getattr(extraction, "model_calls", 1)
        tools_used = getattr(extraction, "tools_used", ())
        record_request_attributes(_usage_attributes(extraction.usage, model_calls, tools_used))
        if not isinstance(extraction.interpreted_order, InterpretedOrder):
            raise ServiceOutputError("El extractor no devolvió una interpretación tipada")
        interpreted = _inherit_correction_candidate(extraction.interpreted_order, self._catalog)
        telemetry = get_active_observability()
        if telemetry is None:
            order = process_order(
                customer_id=customer_id,
                received_at=received_at,
                interpreted=interpreted,
                catalog=self._catalog,
            )
        else:
            with telemetry.child_span("deterministic_order_engine") as engine_span:
                try:
                    order = process_order(
                        customer_id=customer_id,
                        received_at=received_at,
                        interpreted=interpreted,
                        catalog=self._catalog,
                    )
                except Exception as exc:
                    engine_span.record_error(exc)
                    raise
                engine_span.set_attributes({"engine.completed": True})
        return OrderServiceResult(
            interpreted_order=interpreted,
            order=order,
            usage=extraction.usage,
            model_calls=model_calls,
            tools_used=tools_used,
        )


def _usage_attributes(usage: ExtractionUsage, model_calls: int, tools_used) -> dict[str, object]:
    """Uso agregado de toda la solicitud, fuente única para los totales del root span."""
    values: dict[str, object] = {
        "model.calls": model_calls,
        "model.tools_used": tuple(tools_used),
        "tokens.accounting_scope": "request_aggregate",
    }
    if usage.input_tokens is not None:
        values["tokens.input_total"] = usage.input_tokens
    if usage.output_tokens is not None:
        values["tokens.output_total"] = usage.output_tokens
    if usage.cost is not None:
        values["cost.usd_total"] = usage.cost
    if usage.effective_provider is not None:
        values["model.provider_effective"] = usage.effective_provider
    if usage.effective_model is not None:
        values["model.effective"] = usage.effective_model
    return values


def _inherit_correction_candidate(
    interpreted: InterpretedOrder, catalog: Catalog
) -> InterpretedOrder:
    """Resuelve alias en contexto y conserva opciones ambiguas en correcciones."""
    operations = list(interpreted.operaciones)
    previous_product_candidates: tuple[str, ...] | None = None
    for index, operation in enumerate(operations):
        local_candidates = _catalog_reference_candidates(operation.texto, catalog)
        if operation.tipo is OperationKind.CORRECT:
            candidates = local_candidates or previous_product_candidates or resolve_product(
                operation.texto, catalog, operation.candidatos_sku
            )
        else:
            candidates = local_candidates or resolve_product(
                operation.texto, catalog, operation.candidatos_sku
            )
        if candidates and tuple(candidates) != operation.candidatos_sku:
            operations[index] = operation.model_copy(
                update={"candidatos_sku": tuple(candidates)}
            )
        current = operations[index]
        if current.tipo in {OperationKind.ADD, OperationKind.CORRECT}:
            previous_product_candidates = (
                _catalog_reference_candidates(current.texto, catalog)
                or resolve_product(current.texto, catalog, current.candidatos_sku)
            )
        else:
            previous_product_candidates = None
    if tuple(operations) == interpreted.operaciones:
        return interpreted
    return interpreted.model_copy(update={"operaciones": tuple(operations)})


def _catalog_reference_candidates(text: str, catalog: Catalog) -> tuple[str, ...]:
    """Devuelve SKU del alias más específico presente; conserva todos los empates."""
    exact = catalog.aliases.get(normalize_reference(text), ())
    if exact:
        return tuple(sorted(set(exact)))

    normalized = f" {normalize_reference(text)} "
    matches = [
        (alias, skus)
        for alias, skus in catalog.aliases.items()
        if alias and f" {alias} " in normalized
    ]
    if matches:
        longest = max(len(alias.split()) for alias, _ in matches)
        return tuple(
            sorted(
                {
                    sku
                    for alias, skus in matches
                    if len(alias.split()) == longest
                    for sku in skus
                }
            )
        )
    return ()


def create_order_service(
    catalog: Catalog,
    *,
    model: BaseChatModel | None = None,
    settings: OpenRouterSettings | None = None,
    architecture: str | None = None,
    react_settings: ReActSettings | None = None,
) -> OrderService:
    """Selecciona Chain (default) o ReAct desde argumento/entorno, sin llamada de red."""
    if architecture is None:
        load_dotenv(override=False)
        architecture = os.environ.get("APP_ARCHITECTURE", "chain").strip().lower()
    if architecture not in {"chain", "react"}:
        raise ArchitectureConfigurationError("APP_ARCHITECTURE debe ser `chain` o `react`")

    configured_model = model if model is not None else create_chat_model(settings)
    if architecture == "chain":
        extractor = create_order_extractor(configured_model, catalog)
        return OrderService(
            catalog,
            extractor,
            architecture="chain",
            model=configured_model,
            react_settings=react_settings,
        )
    selected_react_settings = react_settings or ReActSettings.from_env()
    return OrderService(
        catalog,
        None,
        architecture="react",
        model=configured_model,
        react_settings=selected_react_settings,
    )
