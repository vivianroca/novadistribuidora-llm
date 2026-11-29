"""Fixtures del motor con catálogo reducido, independiente de los insumos oficiales."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType

import pytest

from app.domain.catalog import (
    Catalog,
    Customer,
    HistoricalLine,
    PriceTier,
    Product,
    normalize_reference,
)


@pytest.fixture(autouse=True)
def isolate_mlflow_autolog_from_local_user_configuration(monkeypatch):
    """La suite no lee el .env local ni exporta trazas a destinos ajenos a mocks."""
    monkeypatch.setenv("MLFLOW_OBSERVABILITY_ENABLED", "false")


@pytest.fixture
def catalog() -> Catalog:
    products = {
        "P-A": Product("P-A", "Agua Cristal 600 ml", "bebidas", "fardo", 24, Decimal("1.005"), True, None),
        "P-B": Product("P-B", "Jugo Limón", "bebidas", "caja", 12, Decimal("2.00"), True, None),
        "P-C": Product("P-C", "Jugo Naranja", "bebidas", "caja", 12, Decimal("3.00"), True, None),
        "P-OUT": Product("P-OUT", "Aceite Agotado", "limpieza", "caja", 6, Decimal("9.00"), False, "P-A"),
        "P-NOSUB": Product("P-NOSUB", "Producto Agotado", "limpieza", "caja", 6, Decimal("5.00"), False, None),
        "P-D": Product("P-D", "Detergente", "limpieza", "caja", 6, Decimal("5.00"), True, None),
    }
    customers = {
        "C1": Customer("C1", ("martes",), Decimal("500.00"), Decimal("0.00")),
        "C-NO-HISTORY": Customer("C-NO-HISTORY", ("martes",), Decimal("500.00"), Decimal("0.00")),
        "C-TIE": Customer("C-TIE", ("martes",), Decimal("500.00"), Decimal("0.00")),
    }
    aliases = {
        normalize_reference("Agua Cristal 600 ml"): ("P-A",),
        normalize_reference("agua pura"): ("P-A",),
        normalize_reference("Jugo Limón"): ("P-B",),
        normalize_reference("Jugo Naranja"): ("P-C",),
        normalize_reference("jugo"): ("P-B", "P-C"),
        normalize_reference("Aceite Agotado"): ("P-OUT",),
        normalize_reference("Producto Agotado"): ("P-NOSUB",),
        normalize_reference("Detergente"): ("P-D",),
    }
    history = (
        HistoricalLine("H-OLD", "C1", datetime(2026, 11, 1), "P-A", 2, "entregado"),
        HistoricalLine("H-NEW", "C1", datetime(2026, 11, 10), "P-B", 3, "entregado"),
        HistoricalLine("H-CANCEL", "C1", datetime(2026, 11, 20), "P-A", 99, "cancelado"),
        HistoricalLine("H-TIE-1", "C-TIE", datetime(2026, 11, 10), "P-A", 1, "entregado"),
        HistoricalLine("H-TIE-2", "C-TIE", datetime(2026, 11, 10), "P-B", 1, "entregado"),
    )
    return Catalog(
        products=MappingProxyType(products),
        customers=MappingProxyType(customers),
        aliases=MappingProxyType(aliases),
        tiers=MappingProxyType(
            {
                "bebidas": (PriceTier(5, 2), PriceTier(10, 5)),
                "limpieza": (PriceTier(2, 3),),
            }
        ),
        history=history,
    )


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """Construye Parquet efímeros para probar el cargador sin tocar datos oficiales."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    rows = {
        "productos": [
            {
                "sku": "P-A",
                "nombre": "Agua Cristal 600 ml",
                "marca": "Agua",
                "categoria": "bebidas",
                "presentacion": "600 ml",
                "unidad_venta": "fardo",
                "unidades_por_empaque": 24,
                "precio": 60.0,
                "disponible": True,
                "sustituto_sku": None,
            }
        ],
        "sinonimos": [{"sku": "P-A", "alias": "agua pura"}],
        "precios_escala": [
            {"categoria": "bebidas", "cantidad_minima": 5, "descuento_pct": 2}
        ],
        "clientes": [
            {
                "cliente_id": "C1",
                "nombre_tienda": "Tienda de prueba",
                "propietario": "Propietario",
                "municipio": "Municipio",
                "dias_visita": "martes",
                "limite_credito": 500,
                "saldo_pendiente": 0,
            }
        ],
        "historial_pedidos": [
            {
                "pedido_id": "H1",
                "cliente_id": "C1",
                "fecha_entrega": datetime(2026, 11, 10),
                "sku": "P-A",
                "cantidad": 2,
                "estado": "entregado",
            }
        ],
    }
    for name, table_rows in rows.items():
        pq.write_table(pa.Table.from_pylist(table_rows), tmp_path / f"{name}.parquet")
    return tmp_path
