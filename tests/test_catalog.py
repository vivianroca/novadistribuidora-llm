from __future__ import annotations

from datetime import datetime

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.domain.catalog import Catalog, CatalogDataError, normalize_reference


def test_normalize_reference_ignores_case_accents_and_punctuation() -> None:
    assert normalize_reference("  Té-Quetzal, 500 ML! ") == "te quetzal 500 ml"


def test_loads_parquet_files_as_read_only_catalog(data_dir) -> None:
    catalog = Catalog.from_parquet(data_dir)
    assert catalog.products["P-A"].precio == 60
    assert catalog.aliases["agua pura"] == ("P-A",)
    assert catalog.customers["C1"].dias_visita == ("martes",)
    assert catalog.history[0].fecha_entrega == datetime(2026, 11, 10)
    with pytest.raises(TypeError):
        catalog.products["inventado"] = catalog.products["P-A"]


def test_missing_parquet_file_is_a_catalog_error(tmp_path) -> None:
    with pytest.raises(CatalogDataError, match="No se pudieron cargar"):
        Catalog.from_parquet(tmp_path)


def test_duplicate_sku_is_rejected(data_dir) -> None:
    path = data_dir / "productos.parquet"
    rows = pq.read_table(path).to_pylist()
    pq.write_table(pa.Table.from_pylist(rows + rows), path)
    with pytest.raises(CatalogDataError, match="SKU duplicado"):
        Catalog.from_parquet(data_dir)


def test_alias_with_unknown_sku_is_rejected(data_dir) -> None:
    path = data_dir / "sinonimos.parquet"
    pq.write_table(pa.Table.from_pylist([{"sku": "NO-EXISTE", "alias": "agua"}]), path)
    with pytest.raises(CatalogDataError, match="Alias con SKU desconocido"):
        Catalog.from_parquet(data_dir)


def test_substitute_reference_to_missing_product_is_rejected(data_dir) -> None:
    path = data_dir / "productos.parquet"
    rows = pq.read_table(path).to_pylist()
    rows[0]["sustituto_sku"] = "NO-EXISTE"
    pq.write_table(pa.Table.from_pylist(rows), path)
    with pytest.raises(CatalogDataError, match="Sustituto inexistente"):
        Catalog.from_parquet(data_dir)


def test_history_with_broken_foreign_key_is_rejected(data_dir) -> None:
    path = data_dir / "historial_pedidos.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "pedido_id": "H1",
                    "cliente_id": "NO-EXISTE",
                    "fecha_entrega": datetime(2026, 11, 10),
                    "sku": "P-A",
                    "cantidad": 2,
                    "estado": "entregado",
                }
            ]
        ),
        path,
    )
    with pytest.raises(CatalogDataError, match="Historial con referencia rota"):
        Catalog.from_parquet(data_dir)
