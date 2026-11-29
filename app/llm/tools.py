"""Herramientas locales, tipadas y de solo lectura para consultar el dominio."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from langchain.tools import tool
from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.catalog import Catalog, Product, normalize_reference
from app.domain.engine import (
    AmbiguousHistoryError,
    NoDeliveredHistoryError,
    latest_delivered_lines,
    resolve_product,
)


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class SearchProductInput(ToolInput):
    referencia: str = Field(
        min_length=1,
        max_length=120,
        description="Nombre, alias o SKU que aparece en el catálogo oficial.",
    )


class ProductSkuInput(ToolInput):
    sku: str = Field(min_length=1, max_length=32, description="SKU oficial del producto.")

    @field_validator("sku")
    @classmethod
    def normalize_sku(cls, value: str) -> str:
        return value.strip().upper()


class ProductInfo(BaseModel):
    """Identidad y empaque del catálogo, sin datos comerciales."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sku: str
    nombre: str
    categoria: str
    unidad_venta: str
    unidades_por_empaque: int


class ProductSearchResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    estado: Literal["encontrado", "ambiguo", "no_encontrado"]
    productos: tuple[ProductInfo, ...] = ()


class ProductLookupResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    estado: Literal["encontrado", "no_encontrado"]
    producto: ProductInfo | None = None


class EmptyInput(ToolInput):
    """El historial se consulta para el cliente fijado por la aplicación."""


class HistoricalProductLine(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sku: str
    nombre: str
    cantidad: int


class HistoryLookupResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    estado: Literal["disponible", "sin_historial", "historial_ambiguo"]
    lineas: tuple[HistoricalProductLine, ...] = ()


class ToolCustomerContextError(ValueError):
    """El cliente fijado por la aplicación no existe en el catálogo cargado."""


@dataclass(frozen=True, slots=True)
class LocalOrderTools:
    """Herramientas asociadas al catálogo y cliente inmutables de una solicitud."""

    buscar_producto: BaseTool
    consultar_producto: BaseTool
    consultar_historial: BaseTool

    def as_tuple(self) -> tuple[BaseTool, BaseTool, BaseTool]:
        return (self.buscar_producto, self.consultar_producto, self.consultar_historial)


def _product_info(product: Product) -> ProductInfo:
    return ProductInfo(
        sku=product.sku,
        nombre=product.nombre,
        categoria=product.categoria,
        unidad_venta=product.unidad_venta,
        unidades_por_empaque=product.unidades_por_empaque,
    )


def _search_candidates(reference: str, catalog: Catalog) -> tuple[str, ...]:
    """Busca primero alias exactos y luego frases completas más largas dentro de alias oficiales."""
    sku_candidate = reference.strip().upper()
    exact = resolve_product(reference, catalog, candidates=(sku_candidate,))
    if exact:
        return exact

    non_product_words = {
        "quiero", "quisiera", "deseo", "envie", "manda", "mandeme", "encargo",
        "de", "del", "el", "la", "los", "las", "un", "una", "unos", "unas",
        "por", "favor", "caja", "cajas", "fardo", "fardos", "paquete", "paquetes",
        "unidad", "unidades", "botella", "botellas", "lata", "latas", "docena",
        "docenas", "producto", "productos",
    }
    terms = [
        term
        for term in normalize_reference(reference).split()
        if term not in non_product_words and not term.isdigit()
    ]
    padded_aliases = tuple(
        (f" {alias} ", skus)
        for alias, skus in catalog.aliases.items()
        if alias and skus
    )
    for size in range(len(terms), 0, -1):
        candidates: set[str] = set()
        for start in range(len(terms) - size + 1):
            phrase = f" {' '.join(terms[start:start + size])} "
            for alias, skus in padded_aliases:
                if phrase in alias:
                    candidates.update(skus)
        if candidates:
            return tuple(sorted(candidates))
    return ()


def create_local_order_tools(catalog: Catalog, current_customer_id: str) -> LocalOrderTools:
    """Crea consultas de lectura; el LLM no suministra ni puede cambiar el cliente."""
    if current_customer_id not in catalog.customers:
        raise ToolCustomerContextError("El cliente fijado por la aplicación no existe en el catálogo")

    @tool("buscar_producto", args_schema=SearchProductInput)
    def buscar_producto(referencia: str) -> ProductSearchResult:
        """Busca un nombre, alias o SKU exacto del catálogo. Devuelve todos los SKU candidatos si hay ambigüedad; no inventa productos."""
        candidates = _search_candidates(referencia, catalog)
        products = tuple(_product_info(catalog.products[sku]) for sku in candidates)
        if not products:
            status: Literal["encontrado", "ambiguo", "no_encontrado"] = "no_encontrado"
        elif len(products) > 1:
            status = "ambiguo"
        else:
            status = "encontrado"
        return ProductSearchResult(estado=status, productos=products)

    @tool("consultar_producto", args_schema=ProductSkuInput)
    def consultar_producto(sku: str) -> ProductLookupResult:
        """Consulta un SKU oficial. Devuelve identidad y empaque; nunca precios, descuentos ni crédito."""
        product = catalog.products.get(sku.strip().upper())
        if product is None:
            return ProductLookupResult(estado="no_encontrado")
        return ProductLookupResult(estado="encontrado", producto=_product_info(product))

    @tool("consultar_historial", args_schema=EmptyInput)
    def consultar_historial() -> HistoryLookupResult:
        """Consulta líneas del último pedido entregado del cliente actual; el cliente lo fija la aplicación."""
        try:
            lines = latest_delivered_lines(current_customer_id, catalog)
        except NoDeliveredHistoryError:
            return HistoryLookupResult(estado="sin_historial")
        except AmbiguousHistoryError:
            return HistoryLookupResult(estado="historial_ambiguo")
        return HistoryLookupResult(
            estado="disponible",
            lineas=tuple(
                HistoricalProductLine(
                    sku=line.sku,
                    nombre=catalog.products[line.sku].nombre,
                    cantidad=line.cantidad,
                )
                for line in lines
            ),
        )

    return LocalOrderTools(
        buscar_producto=buscar_producto,
        consultar_producto=consultar_producto,
        consultar_historial=consultar_historial,
    )
