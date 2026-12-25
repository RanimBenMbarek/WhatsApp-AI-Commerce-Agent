import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.tools import product_availability, product_search
from app.tools.product_availability import DEMO_DATA_NOTICE, NO_MATCHING_VARIANT_MESSAGE


VARIANT_ID = uuid4()


def make_variant(price_is_demo: bool, stock_is_demo: bool):
    return SimpleNamespace(
        id=VARIANT_ID,
        sku="SKU-1",
        size="M",
        color="Black",
        attributes={},
        price=Decimal("86.89"),
        price_is_demo=price_is_demo,
        stock_quantity=4,
        stock_is_demo=stock_is_demo,
        images=[],
    )


def session_factory():
    factory = MagicMock()
    factory.return_value.__enter__.return_value = MagicMock()
    return factory


def check_availability(monkeypatch, variant):
    product = SimpleNamespace(id=uuid4(), name="Wrap Dress")
    repository = MagicMock()
    repository.get_variants_by_conditions.return_value = (product, [variant])
    monkeypatch.setattr(
        product_availability, "ProductRepository", MagicMock(return_value=repository)
    )
    tool = product_availability.create_product_availability_tool(
        session_factory=session_factory()
    )
    return json.loads(tool.invoke({"product_id": str(product.id)}))


def search(monkeypatch, variant):
    product = SimpleNamespace(
        id=uuid4(),
        name="Wrap Dress",
        description=None,
        brand=None,
        category_id=uuid4(),
        images=[],
        variants=[variant],
    )
    repository = MagicMock()
    repository.search_active_products.return_value = [product]
    repository.get_active_colors.return_value = {}
    monkeypatch.setattr(
        product_search, "ProductRepository", MagicMock(return_value=repository)
    )
    tool = product_search.create_product_search_tool(session_factory=session_factory())
    return json.loads(tool.invoke({"query": "dress"}))


def test_availability_marks_demo_price_and_stock_as_not_confirmed(monkeypatch):
    result = check_availability(monkeypatch, make_variant(True, True))
    variant = result["variants"][0]

    assert variant["price"] == "86.89"
    assert variant["price_status"] == "demo_not_confirmed"
    assert variant["stock_status"] == "demo_not_confirmed"
    assert result["customer_notice"] == DEMO_DATA_NOTICE
    assert "never state" in result["customer_notice"]


def test_availability_marks_verified_data_as_confirmed(monkeypatch):
    result = check_availability(monkeypatch, make_variant(False, False))
    variant = result["variants"][0]

    assert variant["price_status"] == "confirmed"
    assert variant["stock_status"] == "confirmed"
    assert "customer_notice" not in result


@pytest.mark.parametrize("price_is_demo, stock_is_demo", [(True, False), (False, True)])
def test_any_demo_value_adds_the_notice(monkeypatch, price_is_demo, stock_is_demo):
    result = check_availability(monkeypatch, make_variant(price_is_demo, stock_is_demo))

    assert result["customer_notice"] == DEMO_DATA_NOTICE


def test_search_marks_demo_price_and_stock_as_not_confirmed(monkeypatch):
    result = search(monkeypatch, make_variant(True, True))
    variant = result["products"][0]["variants"][0]

    assert variant["price_status"] == "demo_not_confirmed"
    assert variant["stock_status"] == "demo_not_confirmed"
    assert result["customer_notice"] == DEMO_DATA_NOTICE


def test_search_with_verified_data_has_no_notice(monkeypatch):
    result = search(monkeypatch, make_variant(False, False))

    assert result["products"][0]["variants"][0]["price_status"] == "confirmed"
    assert "customer_notice" not in result


def test_tool_results_contain_no_currency(monkeypatch):
    availability = check_availability(monkeypatch, make_variant(True, True))
    search_result = search(monkeypatch, make_variant(True, True))

    for result in (availability, search_result):
        text = json.dumps(result, ensure_ascii=False)
        assert not any(symbol in text for symbol in ("$", "€", "£", "EUR", "USD", "TND"))


def test_both_tools_return_the_database_variant_id_not_the_sku(monkeypatch):
    availability = check_availability(monkeypatch, make_variant(True, True))
    search_result = search(monkeypatch, make_variant(True, True))

    for variant in (availability["variants"][0], search_result["products"][0]["variants"][0]):
        assert variant["variant_id"] == str(VARIANT_ID)
        assert variant["sku"] == "SKU-1"
        assert variant["size"] == "M"
        assert variant["color"] == "Black"


def test_search_lists_every_color_with_the_requested_one_first(monkeypatch):
    product = SimpleNamespace(
        id=uuid4(), name="Wrap Dress", description=None, brand=None,
        category_id=uuid4(), images=[], variants=[],
    )
    repository = MagicMock()
    repository.search_active_products.return_value = [product]
    repository.get_active_colors.return_value = {product.id: ["Beige", "Black", "Gray"]}
    monkeypatch.setattr(product_search, "ProductRepository", MagicMock(return_value=repository))
    tool = product_search.create_product_search_tool(session_factory=session_factory())

    result = json.loads(tool.invoke({"category_name": "Dresses", "color": "black"}))

    assert result["products"][0]["colors"] == ["Black", "Beige", "Gray"]
    repository.get_active_colors.assert_called_once_with([product.id])


def availability_with_sizes(monkeypatch, filters, sold):
    product = SimpleNamespace(id=uuid4(), name="Wrap Dress")
    repository = MagicMock()

    def get_variants(product_id, color=None, size=None):
        matching = [
            variant
            for variant in sold
            if (size is None or variant.size == size)
            and (color is None or variant.color == color)
        ]
        return product, matching

    repository.get_variants_by_conditions.side_effect = get_variants
    monkeypatch.setattr(
        product_availability, "ProductRepository", MagicMock(return_value=repository)
    )
    tool = product_availability.create_product_availability_tool(
        session_factory=session_factory()
    )
    return json.loads(tool.invoke({"product_id": str(product.id), **filters}))


def sold_variants():
    variants = []

    for size, color in (("S", "Black"), ("M", "Black"), ("L", "Red")):
        variant = make_variant(price_is_demo=False, stock_is_demo=False)
        variant.size, variant.color = size, color
        variants.append(variant)

    return variants


def test_unsold_size_returns_the_available_sizes_and_colors(monkeypatch):
    result = availability_with_sizes(monkeypatch, {"size": "38"}, sold_variants())

    assert result["variants"] == []
    assert result["available_sizes"] == ["L", "M", "S"]
    assert result["available_colors"] == ["Black", "Red"]
    assert result["message"] == NO_MATCHING_VARIANT_MESSAGE


def test_matching_size_returns_no_alternatives(monkeypatch):
    result = availability_with_sizes(monkeypatch, {"size": "M"}, sold_variants())

    assert [variant["size"] for variant in result["variants"]] == ["M"]
    assert "available_sizes" not in result
    assert "message" not in result
