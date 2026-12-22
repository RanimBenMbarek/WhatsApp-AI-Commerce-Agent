"""Color searches rank products sold only in that color first.

Opt-in: RUN_DB_INTEGRATION_TESTS=1. Read-only against the real catalog.
"""

import json
import os

import pytest

from app.tools.product_search import create_product_search_tool

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_INTEGRATION_TESTS") != "1",
    reason="Database integration tests are disabled.",
)


@pytest.mark.parametrize("category, color", [("Dresses", "Black"), ("Shoes", "White")])
def test_products_only_in_the_requested_color_come_first(category, color):
    products = json.loads(
        create_product_search_tool().invoke({"category_name": category, "color": color, "limit": 10})
    )["products"]

    only_in_color = [
        all(color.lower() in value.lower() for value in product["colors"])
        for product in products
    ]

    assert products, "the catalog has no matching products"
    assert only_in_color == sorted(only_in_color, reverse=True), [p["colors"] for p in products]
    assert all(color.lower() in product["colors"][0].lower() for product in products)
