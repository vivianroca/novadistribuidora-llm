"""Carga inmutable del catálogo oficial y normalización de referencias."""

from __future__ import annotations

import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

import pyarrow.parquet as parquet


class CatalogDataError(ValueError):
    """Los archivos oficiales no cumplen una relación requerida por el motor."""


@dataclass(frozen=True, slots=True)
class Product:
    sku: str
    nombre: str
    categoria: str
    unidad_venta: str
    unidades_por_empaque: int
    precio: Decimal
    disponible: bool
    sustituto_sku: str | None


@dataclass(frozen=True, slots=True)
class Customer:
    cliente_id: str
    dias_visita: tuple[str, ...]
    limite_credito: Decimal
    saldo_pendiente: Decimal


@dataclass(frozen=True, slots=True)
class PriceTier:
    cantidad_minima: int
    descuento_pct: int


@dataclass(frozen=True, slots=True)
class HistoricalLine:
    pedido_id: str
    cliente_id: str
    fecha_entrega: datetime
    sku: str
    cantidad: int
    estado: str


@dataclass(frozen=True, slots=True)
class Catalog:
    products: Mapping[str, Product]
    customers: Mapping[str, Customer]
    aliases: Mapping[str, tuple[str, ...]]
    tiers: Mapping[str, tuple[PriceTier, ...]]
    history: tuple[HistoricalLine, ...]

    @classmethod
    def from_parquet(cls, data_dir: Path) -> Catalog:
        """Carga los cinco archivos oficiales sin escribir ni normalizar su contenido."""
        data_dir = Path(data_dir)
        try:
            product_rows = parquet.read_table(data_dir / "productos.parquet").to_pylist()
            alias_rows = parquet.read_table(data_dir / "sinonimos.parquet").to_pylist()
            tier_rows = parquet.read_table(data_dir / "precios_escala.parquet").to_pylist()
            customer_rows = parquet.read_table(data_dir / "clientes.parquet").to_pylist()
            history_rows = parquet.read_table(data_dir / "historial_pedidos.parquet").to_pylist()
        except (OSError, ValueError) as exc:
            raise CatalogDataError(f"No se pudieron cargar los datos oficiales: {exc}") from exc

        products = {
            row["sku"]: Product(
                sku=row["sku"],
                nombre=row["nombre"],
                categoria=row["categoria"],
                unidad_venta=row["unidad_venta"],
                unidades_por_empaque=row["unidades_por_empaque"],
                precio=Decimal(str(row["precio"])),
                disponible=row["disponible"],
                sustituto_sku=row["sustituto_sku"],
            )
            for row in product_rows
        }
        if len(products) != len(product_rows):
            raise CatalogDataError("SKU duplicado en productos.parquet")

        alias_index: dict[str, set[str]] = defaultdict(set)
        for product in products.values():
            alias_index[normalize_reference(product.nombre)].add(product.sku)
        for row in alias_rows:
            if row["sku"] not in products:
                raise CatalogDataError(f"Alias con SKU desconocido: {row['sku']}")
            alias_index[normalize_reference(row["alias"])].add(row["sku"])

        tiers: dict[str, list[PriceTier]] = defaultdict(list)
        for row in tier_rows:
            tiers[row["categoria"]].append(
                PriceTier(row["cantidad_minima"], row["descuento_pct"])
            )
        customers: dict[str, Customer] = {}
        for row in customer_rows:
            customers[row["cliente_id"]] = Customer(
                cliente_id=row["cliente_id"],
                dias_visita=tuple(day.strip() for day in row["dias_visita"].split(",")),
                limite_credito=Decimal(row["limite_credito"]),
                saldo_pendiente=Decimal(row["saldo_pendiente"]),
            )
        history = tuple(
            HistoricalLine(
                pedido_id=row["pedido_id"],
                cliente_id=row["cliente_id"],
                fecha_entrega=row["fecha_entrega"],
                sku=row["sku"],
                cantidad=row["cantidad"],
                estado=row["estado"],
            )
            for row in history_rows
        )
        customer_ids = set(customers)
        for product in products.values():
            if product.sustituto_sku is not None and product.sustituto_sku not in products:
                raise CatalogDataError(f"Sustituto inexistente para {product.sku}")
        for line in history:
            if line.cliente_id not in customer_ids or line.sku not in products:
                raise CatalogDataError(
                    f"Historial con referencia rota en pedido {line.pedido_id}"
                )
        return cls(
            products=MappingProxyType(products),
            customers=MappingProxyType(customers),
            aliases=MappingProxyType(
                {key: tuple(sorted(skus)) for key, skus in alias_index.items()}
            ),
            tiers=MappingProxyType(
                {category: tuple(sorted(rows, key=lambda tier: tier.cantidad_minima))
                 for category, rows in tiers.items()}
            ),
            history=history,
        )


def normalize_reference(value: str) -> str:
    """Normaliza mayúsculas, acentos y puntuación para comparar nombres y alias."""
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    unaccented = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join("".join(ch if ch.isalnum() else " " for ch in unaccented).split())
