"""Esquemas tipados para la entrada interpretada y la respuesta de negocio."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, model_validator


class DomainModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


PositiveInt = Annotated[int, Field(strict=True, gt=0)]
Money = Annotated[
    Decimal,
    Field(ge=0, decimal_places=2),
    PlainSerializer(float, return_type=float, when_used="json"),
]
UnitPrice = Annotated[
    Decimal,
    Field(ge=0),
    PlainSerializer(float, return_type=float, when_used="json"),
]


class OperationKind(StrEnum):
    ADD = "agregar"
    CORRECT = "corregir"
    REMOVE = "quitar"
    USUAL = "habitual"


class RequestedUnit(StrEnum):
    SALES_UNIT = "venta"
    LOOSE_UNIT = "unidad_suelta"
    DOZEN = "docena"


class PendingReason(StrEnum):
    AMBIGUOUS = "producto_ambiguo"
    NOT_SOLD = "producto_no_existe"
    OUT_OF_STOCK = "agotado_sin_sustituto"
    NOT_CONVERTIBLE = "cantidad_no_convertible"


class OrderStatus(StrEnum):
    CONFIRMED = "confirmado"
    NEEDS_REVIEW = "requiere_revision"
    OUT_OF_SCOPE = "fuera_de_alcance"


class ProductOperation(DomainModel):
    """Una operación ya interpretada; `candidatos_sku` proviene del extractor."""

    tipo: OperationKind
    texto: str = Field(min_length=1)
    candidatos_sku: tuple[str, ...] | None = None
    cantidad: PositiveInt | None = None
    unidad: RequestedUnit = RequestedUnit.SALES_UNIT


class InterpretedOrder(DomainModel):
    """Salida neutral del intérprete, todavía sin precios ni decisiones de negocio."""

    es_pedido: bool
    operaciones: tuple[ProductOperation, ...] = ()

    @model_validator(mode="after")
    def validate_order_shape(self) -> InterpretedOrder:
        if self.es_pedido != bool(self.operaciones):
            raise ValueError("Un pedido requiere operaciones; una consulta fuera de alcance no debe tenerlas")
        return self


class OrderLine(DomainModel):
    sku: str
    cantidad: PositiveInt
    precio_unitario: UnitPrice
    descuento_pct: Annotated[int, Field(strict=True, ge=0, le=100)]
    subtotal: Money


class Substitution(DomainModel):
    sku_solicitado: str
    sku_entregado: str
    cantidad: PositiveInt


class PendingItem(DomainModel):
    motivo: PendingReason
    texto: str
    opciones: tuple[str, ...] = ()


class OrderResponse(DomainModel):
    cliente_id: str
    estado: OrderStatus
    lineas: tuple[OrderLine, ...]
    total: Money
    fecha_entrega: str | None
    sustituciones: tuple[Substitution, ...]
    pendientes: tuple[PendingItem, ...]
    motivos_revision: tuple[str, ...]
    mensaje_cliente: str
