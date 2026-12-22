
from decimal import Decimal
from unittest.mock import MagicMock

from app.tools import product_search


def test_search_forwards_filters(monkeypatch):
    # Arrange: create a mock repository.
    fake_repository = MagicMock()
    fake_repository.search_active_products.return_value = []

    monkeypatch.setattr(
        product_search,
        "ProductRepository",
        MagicMock(return_value=fake_repository),
    )

    # Provide a fake session context manager.
    fake_session = MagicMock()
    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = fake_session

    search_tool = product_search.create_product_search_tool(
        session_factory=session_factory
    )

    # Act: invoke the actual tool.
    search_tool.invoke({
        "query": "dress",
        "category_name": "Dresses",
        "color": "Black",
        "size": "M",
        "max_price": "60",
        "limit": 5,
    })

    # Assert: verify the repository received the correct filters.
    fake_repository.search_active_products.assert_called_once_with(
        query="dress",
        limit=5,
        category_name="Dresses",
        color="Black",
        size="M",
        max_price=Decimal("60"),
    )