"""Pruebas de herramientas locales de consulta, sin modelos ni red."""

from dataclasses import replace
from types import MappingProxyType

import pytest
from pydantic import BaseModel

from app.domain.catalog import normalize_reference
from app.llm.tools import ToolCustomerContextError, create_local_order_tools


def test_tools_are_typed_read_only_and_expose_descriptions(catalog):
    tools = create_local_order_tools(catalog, "C1").as_tuple()
    assert [tool.name for tool in tools] == [
        "buscar_producto", "consultar_producto", "consultar_historial"
    ]
    assert all(tool.description for tool in tools)
    assert all(issubclass(tool.args_schema, BaseModel) for tool in tools)
    assert "cliente_id" not in tools[2].args
    assert "nunca precios" in tools[1].description.lower()


def test_search_preserves_ambiguous_candidates_and_handles_missing(catalog):
    tools = create_local_order_tools(catalog, "C1")
    ambiguous = tools.buscar_producto.invoke({"referencia": "jugo"})
    assert ambiguous.estado == "ambiguo"
    assert [product.sku for product in ambiguous.productos] == ["P-B", "P-C"]

    exact = tools.buscar_producto.invoke({"referencia": "agua pura"})
    assert exact.estado == "encontrado"
    assert [product.sku for product in exact.productos] == ["P-A"]
    missing = tools.buscar_producto.invoke({"referencia": "producto inventado"})
    assert missing.estado == "no_encontrado"
    assert missing.productos == ()


def test_search_finds_all_products_for_partial_non_exhaustive_alias(catalog):
    aliases = dict(catalog.aliases)
    aliases[normalize_reference("Aceite Girasol Dorado 750 ml")] = ("P-B",)
    aliases[normalize_reference("Aceite Palma Real 750 ml")] = ("P-C",)
    catalog_with_official_aliases = replace(catalog, aliases=MappingProxyType(aliases))

    result = create_local_order_tools(catalog_with_official_aliases, "C1").buscar_producto.invoke(
        {"referencia": "Quiero 2 cajas de aceite."}
    )

    assert result.estado == "ambiguo"
    assert [product.sku for product in result.productos] == ["P-B", "P-C", "P-OUT"]


def test_product_lookup_returns_only_safe_official_identity(catalog):
    tools = create_local_order_tools(catalog, "C1")
    result = tools.consultar_producto.invoke({"sku": "p-a"})
    assert result.estado == "encontrado"
    assert result.producto.sku == "P-A"
    assert set(result.producto.model_dump()) == {
        "sku", "nombre", "categoria", "unidad_venta", "unidades_por_empaque"
    }
    assert tools.consultar_producto.invoke({"sku": "UNKNOWN"}).estado == "no_encontrado"


def test_history_uses_application_customer_and_latest_delivered_only(catalog):
    tools = create_local_order_tools(catalog, "C1")
    result = tools.consultar_historial.invoke({})
    assert result.estado == "disponible"
    assert [(line.sku, line.cantidad) for line in result.lineas] == [("P-B", 3)]
    serialized = result.model_dump_json()
    for private_field in ("C1", "H-NEW", "fecha", "precio", "credito"):
        assert private_field not in serialized
    with pytest.raises(ValueError):
        tools.consultar_historial.args_schema.model_validate({"cliente_id": "C-TIE"})


def test_history_absent_or_tied_is_controlled(catalog):
    absent = create_local_order_tools(catalog, "C-NO-HISTORY").consultar_historial.invoke({})
    tied = create_local_order_tools(catalog, "C-TIE").consultar_historial.invoke({})
    assert (absent.estado, absent.lineas) == ("sin_historial", ())
    assert (tied.estado, tied.lineas) == ("historial_ambiguo", ())


def test_factory_requires_valid_application_customer(catalog):
    with pytest.raises(ToolCustomerContextError):
        create_local_order_tools(catalog, "UNKNOWN")
