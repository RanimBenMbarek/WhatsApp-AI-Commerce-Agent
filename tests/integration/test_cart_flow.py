"""Cart flow through the real tools against the real database.

Opt-in: RUN_DB_INTEGRATION_TESTS=1. Everything runs inside one outer
transaction that is always rolled back; application commits only release
savepoints, so no data is kept.
"""

import json
import os
from uuid import uuid4

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.agents.context import CommerceAgentContext
from app.core.config import get_settings
from app.db.session import engine
from app.models import Customer
from app.models.product_variant import ProductVariant
from app.services.cart_service import CartService
from app.tools.cart_tools import create_cart_tools
from app.tools.product_availability import create_product_availability_tool
from app.tools.product_search import create_product_search_tool

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_INTEGRATION_TESTS") != "1",
    reason="Database integration tests are disabled.",
)


class OneToolCallModel(BaseChatModel):
    call: dict = Field(default_factory=dict)

    @property
    def _llm_type(self) -> str:
        return "one-tool-call"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if isinstance(messages[-1], ToolMessage):
            reply = AIMessage(content="done")
        else:
            reply = AIMessage(content="", tool_calls=[{**self.call, "id": "call-1"}])
        return ChatResult(generations=[ChatGeneration(message=reply)])


@pytest.fixture
def db_factory():
    if get_settings().environment.lower() != "development":
        pytest.fail("Database integration tests only run in development.")

    connection = engine.connect()
    outer = connection.begin()

    def factory():
        return Session(
            bind=connection,
            join_transaction_mode="create_savepoint",
            autoflush=False,
            expire_on_commit=False,
        )

    yield factory

    outer.rollback()
    connection.close()

    with Session(engine) as db:
        assert db.execute(
            text("select count(*) from customers where whatsapp_id like 'cart-flow-%'")
        ).scalar() == 0


@pytest.fixture
def customers(db_factory):
    with db_factory() as db:
        a = Customer(whatsapp_id=f"cart-flow-a-{uuid4().hex[:8]}")
        b = Customer(whatsapp_id=f"cart-flow-b-{uuid4().hex[:8]}")
        db.add_all([a, b])
        db.commit()
        return a.id, b.id


def run_cart_tool(db_factory, name, args, customer_id):
    agent = create_agent(
        model=OneToolCallModel(call={"name": name, "args": args}),
        tools=create_cart_tools(session_factory=db_factory),
        checkpointer=InMemorySaver(),
        context_schema=CommerceAgentContext,
    )
    result = agent.invoke(
        {"messages": [{"role": "user", "content": name}]},
        config={"configurable": {"thread_id": str(uuid4())}},
        context={"customer_id": customer_id},
    )
    content = next(m for m in result["messages"] if isinstance(m, ToolMessage)).content
    return json.loads(content) if content.startswith("{") else content


def summary(cart):
    return {
        (item["variant"]["product"]["name"], item["variant"]["size"], item["variant"]["color"], item["quantity"])
        for item in cart["items"]
    }


def test_cart_flow_with_real_variant_ids(db_factory, customers):
    a_id, b_id = customers
    search = create_product_search_tool(session_factory=db_factory)
    availability = create_product_availability_tool(session_factory=db_factory)

    # 1. Search returns real database variant IDs.
    products = json.loads(search.invoke({"category_name": "Dresses", "limit": 10}))["products"]
    first, second = [product for product in products if len(product["variants"]) >= 2][:2]
    searched = first["variants"][0]
    with db_factory() as db:
        row = db.get(ProductVariant, searched["variant_id"])
        assert row is not None and row.sku == searched["sku"]
        assert str(row.product_id) == first["id"]

    # 2. Availability for that size and color returns the same variant ID.
    checked = json.loads(
        availability.invoke(
            {"product_id": first["id"], "size": searched["size"], "color": searched["color"]}
        )
    )
    assert [variant["variant_id"] for variant in checked["variants"]] == [searched["variant_id"]]
    v1 = searched["variant_id"]
    v2 = second["variants"][0]["variant_id"]
    # Enough stock for the quantities below, whatever the catalog holds.
    with db_factory() as db:
        for variant_id in (v1, v2):
            db.get(ProductVariant, variant_id).stock_quantity = 20
        db.commit()

    # 3. Add that exact variant.
    cart = run_cart_tool(db_factory, "add_to_cart", {"variant_id": v1}, a_id)["cart"]
    assert summary(cart) == {(first["name"], searched["size"], searched["color"], 1)}

    # 4. Adding it again increases the quantity.
    cart = run_cart_tool(db_factory, "add_to_cart", {"variant_id": v1}, a_id)["cart"]
    assert summary(cart) == {(first["name"], searched["size"], searched["color"], 2)}

    # 5. A second product appears in the returned cart immediately.
    cart = run_cart_tool(db_factory, "add_to_cart", {"variant_id": v2, "quantity": 3}, a_id)["cart"]
    expected_second = (second["name"], second["variants"][0]["size"], second["variants"][0]["color"], 3)
    assert summary(cart) == {(first["name"], searched["size"], searched["color"], 2), expected_second}

    # 6. View shows names, sizes, colors, and quantities.
    cart = run_cart_tool(db_factory, "view_cart", {}, a_id)["cart"]
    assert summary(cart) == {(first["name"], searched["size"], searched["color"], 2), expected_second}
    item_v1 = next(item["id"] for item in cart["items"] if item["variant_id"] == v1)
    item_v2 = next(item["id"] for item in cart["items"] if item["variant_id"] == v2)

    # 7. Update is reflected in the returned cart.
    cart = run_cart_tool(db_factory, "update_cart_item", {"item_id": item_v1, "quantity": 5}, a_id)["cart"]
    assert summary(cart) == {(first["name"], searched["size"], searched["color"], 5), expected_second}

    # 8. Removal is reflected in the returned cart immediately.
    cart = run_cart_tool(db_factory, "remove_from_cart", {"item_id": item_v2}, a_id)["cart"]
    assert summary(cart) == {(first["name"], searched["size"], searched["color"], 5)}

    # 9. Invalid variant IDs are rejected, including a SKU in place of an ID.
    unknown = run_cart_tool(db_factory, "add_to_cart", {"variant_id": str(uuid4())}, a_id)
    assert unknown == {"success": False, "message": "This product variant is unavailable."}
    sku = run_cart_tool(db_factory, "add_to_cart", {"variant_id": searched["sku"]}, a_id)
    assert isinstance(sku, str) and "variant_id" in sku

    # 10. Customer B cannot see or change customer A's cart.
    assert run_cart_tool(db_factory, "view_cart", {}, b_id)["cart"]["items"] == []
    for name, args in (
        ("update_cart_item", {"item_id": item_v1, "quantity": 9}),
        ("remove_from_cart", {"item_id": item_v1}),
    ):
        assert run_cart_tool(db_factory, name, args, b_id)["success"] is False
    cart = run_cart_tool(db_factory, "view_cart", {}, a_id)["cart"]
    assert summary(cart) == {(first["name"], searched["size"], searched["color"], 5)}

    # 11. A fresh session, as after a restart, sees the same cart.
    with db_factory() as fresh:
        stored = CartService(fresh).get_or_create_active_cart(a_id)
        assert [(item.variant.product.name, item.quantity) for item in stored.items] == [
            (first["name"], 5)
        ]
