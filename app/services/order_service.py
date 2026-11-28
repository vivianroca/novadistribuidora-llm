"""Orquesta extracción lingüística y cálculo determinista del pedido."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from langchain_core.language_models import BaseChatModel

from app.domain.catalog import Catalog, normalize_reference
from app.domain.engine import process_order, resolve_product
from app.domain.models import InterpretedOrder, OperationKind, OrderResponse
from app.llm.extractor import ExtractionUsage, OrderExtractor, create_order_extractor
from app.llm.openrouter import OpenRouterSettings, create_chat_model


class ServiceOutputError(TypeError):
    """El extractor no respetó el contrato tipado de interpretación."""


@dataclass(frozen=True, slots=True)
class OrderServiceResult:
    interpreted_order: InterpretedOrder
    order: OrderResponse
    usage: ExtractionUsage


class OrderService:
    """La capa de aplicación pasa solo la interpretación neutral al motor."""

    def __init__(self, catalog: Catalog, extractor: OrderExtractor) -> None:
        self._catalog = catalog
        self._extractor = extractor

    def process(
        self, messages: Sequence[str], customer_id: str, received_at: datetime
    ) -> OrderResponse:
        return self.process_with_usage(messages, customer_id, received_at).order

    def process_with_usage(
        self, messages: Sequence[str], customer_id: str, received_at: datetime
    ) -> OrderServiceResult:
        extraction = self._extractor.extract_with_usage(messages)
        if not isinstance(extraction.interpreted_order, InterpretedOrder):
            raise ServiceOutputError("El extractor no devolvió una interpretación tipada")
        interpreted = _inherit_correction_candidate(extraction.interpreted_order, self._catalog)
        order = process_order(
            customer_id=customer_id,
            received_at=received_at,
            interpreted=interpreted,
            catalog=self._catalog,
        )
        return OrderServiceResult(
            interpreted_order=interpreted,
            order=order,
            usage=extraction.usage,
        )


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
) -> OrderService:
    """Construye el servicio desde el modelo configurado, sin solicitudes de red."""
    configured_model = model if model is not None else create_chat_model(settings)
    return OrderService(catalog, create_order_extractor(configured_model, catalog))
