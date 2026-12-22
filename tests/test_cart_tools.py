
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.exceptions.cart import CartNotFoundError
from app.tools import cart_tools


@pytest.fixture
def setup_tools(monkeypatch):
    customer_id = uuid4()
    variant_id = uuid4()
    db_session = MagicMock()
    session_factory = MagicMock()
    session_factory.return_value.__enter__.return_value = db_session

    service = MagicMock()
    monkeypatch.setattr(cart_tools, "CartService", MagicMock(
        return_value=service
    ))
    
    tools = cart_tools.create_cart_tools(
        session_factory=session_factory,
    )

    return {
        "customer_id": customer_id,
        "variant_id": variant_id,
        "db_session": db_session,
        "session_factory": session_factory,
        "service": service,
        "tools": {tool.name: tool for tool in tools},
    }

def make_runtime(customer_id):
    return SimpleNamespace(
        context={"customer_id": customer_id}
    )

def make_cart():
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=uuid4(),
        status="active",
        created_at=now,
        updated_at=now,
        items=[],
    )


def test_cart_tools_do_not_expose_customer_id(setup_tools):
    tools = setup_tools["tools"]

    assert set(tools["add_to_cart"].tool_call_schema.model_fields) == {
        "variant_id",
        "quantity",
    }

    assert tools["view_cart"].tool_call_schema.model_fields == {}

    assert set(tools["update_cart_item"].tool_call_schema.model_fields) == {
        "item_id",
        "quantity",
    }

    assert set(tools["remove_from_cart"].tool_call_schema.model_fields) == {
        "item_id",
    }

def test_add_to_cart_uses_trusted_customer_id(setup_tools):
    service = setup_tools["service"]
    customer_id = setup_tools["customer_id"]
    variant_id = setup_tools["variant_id"]
    cart = make_cart()

    service.add_item.return_value = cart

    result = setup_tools["tools"]["add_to_cart"].func(
        variant_id=variant_id,
        quantity=2,
        runtime=make_runtime(customer_id),
    )

    payload = json.loads(result)

    assert payload["success"] is True
    service.add_item.assert_called_once_with(
        customer_id=customer_id,
        variant_id=variant_id,
        quantity=2,
    )

def test_view_cart_uses_trusted_customer_id(setup_tools):
    service = setup_tools["service"]
    customer_id = setup_tools["customer_id"]
    cart = make_cart()

    service.get_or_create_active_cart.return_value = cart

    result = setup_tools["tools"]["view_cart"].func(
        runtime=make_runtime(customer_id),
    )

    payload = json.loads(result)

    assert payload["success"] is True
    service.get_or_create_active_cart.assert_called_once_with(
        customer_id=customer_id
    )
    assert payload["cart"]["id"] == str(cart.id)

def test_add_to_cart_returns_business_error_as_json(setup_tools):
    service = setup_tools["service"]
    service.add_item.side_effect = CartNotFoundError(
        "No active cart was found."
    )

    result = setup_tools["tools"]["add_to_cart"].func(
        variant_id=str(setup_tools["variant_id"]),
        quantity=1,
        runtime=make_runtime(setup_tools["customer_id"]),
    )

    payload = json.loads(result)

    assert payload["success"] is False
    assert payload["message"] == "No active cart was found."


def test_cart_response_includes_product_name():
    from datetime import datetime, timezone
    from decimal import Decimal
    from types import SimpleNamespace
    from uuid import uuid4

    from app.schemas.cart import CartResponse

    now = datetime.now(timezone.utc)
    variant = SimpleNamespace(
        id=uuid4(),
        product=SimpleNamespace(id=uuid4(), name="Wrap Dress"),
        sku="SKU-1",
        size="M",
        color="Black",
        price=Decimal("86.89"),
        price_is_demo=True,
    )
    cart = SimpleNamespace(
        id=uuid4(),
        status="active",
        created_at=now,
        updated_at=now,
        items=[
            SimpleNamespace(
                id=uuid4(),
                variant_id=variant.id,
                quantity=2,
                created_at=now,
                updated_at=now,
                variant=variant,
            )
        ],
    )

    item = CartResponse.model_validate(cart).model_dump(mode="json")["items"][0]

    assert item["variant"]["product"]["name"] == "Wrap Dress"
    assert (item["variant"]["size"], item["variant"]["color"], item["quantity"]) == ("M", "Black", 2)


def test_active_cart_query_reloads_committed_state_with_product_names():
    from unittest.mock import MagicMock

    from app.repositories.cart_repository import CartRepository

    db = MagicMock()

    CartRepository(db).get_active_cart_for_customer(uuid4())

    statement = db.scalar.call_args.args[0]
    assert statement.get_execution_options().get("populate_existing") is True
    loader_paths = [str(option.path) for option in statement._with_options]
    assert any("ProductVariant.product" in path for path in loader_paths), loader_paths
