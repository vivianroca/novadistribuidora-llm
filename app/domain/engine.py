"""Funciones deterministas para validar y calcular un pedido interpretado."""

from __future__ import annotations

from collections import OrderedDict
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable
from zoneinfo import ZoneInfo

from .catalog import Catalog, Customer, HistoricalLine, Product, normalize_reference
from .models import (
    InterpretedOrder,
    OperationKind,
    OrderLine,
    OrderResponse,
    OrderStatus,
    PendingItem,
    PendingReason,
    ProductOperation,
    RequestedUnit,
    Substitution,
)

CENT = Decimal("0.01")
GUATEMALA = ZoneInfo("America/Guatemala")
WEEKDAYS = {
    "lunes": 0,
    "martes": 1,
    "miercoles": 2,
    "jueves": 3,
    "viernes": 4,
    "sabado": 5,
    "domingo": 6,
}
REVISION_ORDER = (
    PendingReason.AMBIGUOUS.value,
    PendingReason.NOT_SOLD.value,
    PendingReason.OUT_OF_STOCK.value,
    PendingReason.NOT_CONVERTIBLE.value,
    "credito_excedido",
)


class OrderDataError(ValueError):
    """La solicitud hace referencia a datos que no están disponibles o son ambiguos."""


class NoDeliveredHistoryError(OrderDataError):
    """La política no determina qué hacer con "habitual" sin historial entregado."""


class AmbiguousHistoryError(OrderDataError):
    """Hay varios pedidos entregados igualmente recientes y falta regla de desempate."""


def resolve_product(text: str, catalog: Catalog, candidates: Iterable[str] | None = None) -> tuple[str, ...]:
    """Devuelve SKU válidos; nunca conserva candidatos que no existan en el catálogo."""
    exact = catalog.aliases.get(normalize_reference(text), ())
    if exact:
        return exact
    if candidates is not None:
        valid = tuple(sorted({sku for sku in candidates if sku in catalog.products}))
        if valid:
            return valid
    return ()


def convert_quantity(
    quantity: int | None,
    unit: RequestedUnit,
    product: Product,
) -> int | None:
    """Convierte cantidades físicas a unidades de venta; retorna None si no es exacta."""
    if unit is RequestedUnit.SALES_UNIT:
        return quantity if quantity is not None else 1
    if quantity is None:
        return None
    physical_units = quantity * (12 if unit is RequestedUnit.DOZEN else 1)
    pack_size = product.unidades_por_empaque
    if physical_units % pack_size:
        return None
    return physical_units // pack_size


def discount_for(quantity: int, product: Product, catalog: Catalog) -> int:
    """Escoge el mayor descuento por categoría y cantidad de unidades de venta."""
    return max(
        (tier.descuento_pct for tier in catalog.tiers.get(product.categoria, ())
         if quantity >= tier.cantidad_minima),
        default=0,
    )


def calculate_subtotal(quantity: int, product: Product, discount_pct: int) -> Decimal:
    """Calcula un subtotal usando Decimal y redondeo mitad hacia arriba."""
    amount = Decimal(quantity) * product.precio * (Decimal(1) - Decimal(discount_pct) / 100)
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def effective_date(received_at: datetime) -> date:
    """Interpreta horas ingenuas como Guatemala y aplica el corte inclusivo de las 14:00."""
    local = received_at.replace(tzinfo=GUATEMALA) if received_at.tzinfo is None else received_at.astimezone(GUATEMALA)
    received_day = local.date()
    return received_day + timedelta(days=1) if local.timetz().replace(tzinfo=None) >= time(14, 0) else received_day


def next_route_visit(received_at: datetime, customer: Customer) -> date:
    """Primera visita estrictamente posterior a la fecha efectiva de recepción."""
    effective = effective_date(received_at)
    route_days = set()
    for raw_day in customer.dias_visita:
        key = normalize_reference(raw_day)
        if key not in WEEKDAYS:
            raise OrderDataError(f"Día de visita no reconocido: {raw_day}")
        route_days.add(WEEKDAYS[key])
    for offset in range(1, 8):
        candidate = effective + timedelta(days=offset)
        if candidate.weekday() in route_days:
            return candidate
    raise OrderDataError(f"No hay días de visita configurados para {customer.cliente_id}")


def latest_delivered_lines(customer_id: str, catalog: Catalog) -> tuple[HistoricalLine, ...]:
    """Recupera las líneas del último pedido entregado, sin considerar cancelados."""
    delivered = [
        line for line in catalog.history
        if line.cliente_id == customer_id and line.estado == "entregado"
    ]
    if not delivered:
        raise NoDeliveredHistoryError(
            f"No hay pedido entregado para {customer_id}; la política no define el resultado de habitual"
        )
    latest_date = max(line.fecha_entrega for line in delivered)
    latest = [line for line in delivered if line.fecha_entrega == latest_date]
    order_ids = {line.pedido_id for line in latest}
    if len(order_ids) != 1:
        raise AmbiguousHistoryError(
            f"Hay {len(order_ids)} pedidos entregados igualmente recientes para {customer_id}"
        )
    return tuple(sorted(latest, key=lambda line: line.sku))


def _append_pending(
    pending: list[PendingItem], reason: PendingReason, text: str, options: Iterable[str] = ()
) -> None:
    item = PendingItem(motivo=reason, texto=text, opciones=tuple(options))
    if item not in pending:
        pending.append(item)


def _resolve_operation(
    operation: ProductOperation, catalog: Catalog, pending: list[PendingItem]
) -> str | None:
    candidates = resolve_product(operation.texto, catalog, operation.candidatos_sku)
    if len(candidates) > 1:
        _append_pending(pending, PendingReason.AMBIGUOUS, operation.texto, candidates)
        return None
    if not candidates:
        _append_pending(pending, PendingReason.NOT_SOLD, operation.texto)
        return None
    return candidates[0]


def _message(status: OrderStatus, delivery_date: date | None, total: Decimal) -> str:
    if status is OrderStatus.OUT_OF_SCOPE:
        return "Gracias por escribirnos. ¿En qué podemos ayudarte con tu pedido?"
    if status is OrderStatus.NEEDS_REVIEW:
        return "Recibimos tu solicitud. Un asesor confirmará los detalles antes de procesarla."
    return f"Pedido recibido para el {delivery_date.isoformat()}. Total: Q{total:.2f}. ¡Gracias!"


def process_order(
    customer_id: str,
    received_at: datetime,
    interpreted: InterpretedOrder,
    catalog: Catalog,
) -> OrderResponse:
    """Aplica operaciones en orden y produce la respuesta conforme a políticas."""
    customer = catalog.customers.get(customer_id)
    if customer is None:
        raise OrderDataError(f"Cliente inexistente: {customer_id}")
    if not interpreted.es_pedido:
        return OrderResponse(
            cliente_id=customer_id,
            estado=OrderStatus.OUT_OF_SCOPE,
            lineas=(), total=Decimal("0.00"), fecha_entrega=None,
            sustituciones=(), pendientes=(), motivos_revision=(),
            mensaje_cliente=_message(OrderStatus.OUT_OF_SCOPE, None, Decimal("0.00")),
        )

    quantities: OrderedDict[str, int] = OrderedDict()
    pending: list[PendingItem] = []
    for operation in interpreted.operaciones:
        if operation.tipo is OperationKind.USUAL:
            for historic in latest_delivered_lines(customer_id, catalog):
                quantities.setdefault(historic.sku, historic.cantidad)
            continue

        sku = _resolve_operation(operation, catalog, pending)
        if sku is None:
            continue
        if operation.tipo is OperationKind.REMOVE:
            quantities.pop(sku, None)
            continue

        product = catalog.products[sku]
        converted = convert_quantity(operation.cantidad, operation.unidad, product)
        if converted is None:
            _append_pending(pending, PendingReason.NOT_CONVERTIBLE, operation.texto)
            continue
        if operation.tipo is OperationKind.CORRECT:
            quantities[sku] = converted
        elif operation.tipo is OperationKind.ADD:
            quantities[sku] = quantities.get(sku, 0) + converted

    line_items: list[OrderLine] = []
    substitutions: list[Substitution] = []
    for requested_sku, quantity in quantities.items():
        requested = catalog.products[requested_sku]
        delivered = requested
        if not requested.disponible:
            replacement = catalog.products.get(requested.sustituto_sku or "")
            if replacement is None or not replacement.disponible:
                _append_pending(
                    pending, PendingReason.OUT_OF_STOCK, requested.nombre, (requested_sku,)
                )
                continue
            delivered = replacement
            substitutions.append(
                Substitution(
                    sku_solicitado=requested_sku,
                    sku_entregado=delivered.sku,
                    cantidad=quantity,
                )
            )
        discount = discount_for(quantity, delivered, catalog)
        line_items.append(
            OrderLine(
                sku=delivered.sku,
                cantidad=quantity,
                precio_unitario=delivered.precio,
                descuento_pct=discount,
                subtotal=calculate_subtotal(quantity, delivered, discount),
            )
        )

    total = sum((line.subtotal for line in line_items), Decimal("0.00"))
    reasons = {item.motivo.value for item in pending}
    if customer.saldo_pendiente + total > customer.limite_credito:
        reasons.add("credito_excedido")
    ordered_reasons = tuple(reason for reason in REVISION_ORDER if reason in reasons)
    if pending or "credito_excedido" in reasons:
        status = OrderStatus.NEEDS_REVIEW
    elif not line_items:
        raise OrderDataError(
            "El pedido quedó sin líneas ni pendientes; la política no define ese caso"
        )
    else:
        status = OrderStatus.CONFIRMED
    delivery = None if status is OrderStatus.OUT_OF_SCOPE else next_route_visit(received_at, customer)
    return OrderResponse(
        cliente_id=customer_id,
        estado=status,
        lineas=tuple(line_items),
        total=total,
        fecha_entrega=delivery.isoformat() if delivery else None,
        sustituciones=tuple(substitutions),
        pendientes=tuple(pending),
        motivos_revision=ordered_reasons,
        mensaje_cliente=_message(status, delivery, total),
    )
