"""Order and checkout tools against the real database.

Opt-in: RUN_DB_INTEGRATION_TESTS=1. Everything runs inside one outer
transaction that is always rolled back. One variant is marked as verified
inside that transaction only, so an order can be created for the test.
"""

import json
import os
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.agents.context import CommerceAgentContext
from app.core.config import get_settings
from app.db.session import engine
from app.models import Customer
from app.models.order import Order
from app.models.product_variant import ProductVariant
from app.services.cart_service import CartService
from app.services.order_service import OrderService
from app.tools import checkout_tools
from app.tools.order_tools import ORDER_NOT_FOUND_MESSAGE, create_order_tools

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_INTEGRATION_TESTS") != "1",
    reason="Database integration tests are disabled.",
)

ADDRESS = {
    "full_name": "Order Flow Test",
    "phone": "+21600000000",
    "address_line1": "1 Test Street",
    "city": "Tunis",
    "country": "Tunisia",
}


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
        assert db.execute(text("select count(*) from orders")).scalar() == 0
        assert db.execute(
            text("select count(*) from customers where whatsapp_id like 'order-flow-%'")
        ).scalar() == 0


def run_tool(tools, name, args, customer_id):
    agent = create_agent(
        model=OneToolCallModel(call={"name": name, "args": args}),
        tools=tools,
        checkpointer=InMemorySaver(),
        context_schema=CommerceAgentContext,
    )
    result = agent.invoke(
        {"messages": [{"role": "user", "content": name}]},
        config={"configurable": {"thread_id": str(uuid4())}},
        context={"customer_id": customer_id},
    )
    return json.loads(next(m for m in result["messages"] if isinstance(m, ToolMessage)).content)


def test_order_and_checkout_tools_against_the_database(db_factory, monkeypatch):
    with db_factory() as db:
        a = Customer(whatsapp_id=f"order-flow-a-{uuid4().hex[:8]}")
        b = Customer(whatsapp_id=f"order-flow-b-{uuid4().hex[:8]}")
        db.add_all([a, b])
        variants = db.scalars(select(ProductVariant).where(ProductVariant.is_active).limit(2)).all()
        for variant in variants:
            variant.price_is_demo = False
            variant.stock_is_demo = False
            variant.stock_quantity = 10
        db.commit()
        a_id, b_id = a.id, b.id
        v1, v2 = variants[0].id, variants[1].id
        price1, price2 = variants[0].price, variants[1].price
        product_name = variants[0].product.name

    with db_factory() as db:
        CartService(db).add_item(a_id, v1, 2)
    with db_factory() as db:
        order = OrderService(db).create_order_from_cart(
            a_id, ADDRESS, Decimal("7.00"), confirmed=True
        )
        order_number = order.order_number

    tools = create_order_tools(session_factory=db_factory)

    listed = run_tool(tools, "list_my_orders", {}, a_id)
    assert listed["count"] == 1
    summary = listed["orders"][0]
    assert summary["order_number"] == order_number
    assert summary["status"] == "pending"
    assert summary["items"][0]["product_name"] == product_name
    assert summary["items"][0]["quantity"] == 2
    assert Decimal(summary["total"]) == price1 * 2 + Decimal("7.00")
    assert str(v1) not in json.dumps(listed)

    assert run_tool(tools, "list_my_orders", {}, b_id)["count"] == 0

    found = run_tool(tools, "get_order_status", {"order_number": order_number.lower()}, a_id)
    assert found["found"] is True and found["order"]["order_number"] == order_number
    for customer_id, number in ((b_id, order_number), (a_id, "ORD-UNKNOWN0000")):
        assert run_tool(tools, "get_order_status", {"order_number": number}, customer_id) == {
            "success": True,
            "found": False,
            "message": ORDER_NOT_FOUND_MESSAGE,
        }

    with db_factory() as db:
        CartService(db).add_item(a_id, v2, 1)
    monkeypatch.setattr(
        checkout_tools, "get_settings", lambda: SimpleNamespace(shipping_fee=Decimal("7.00"), orders_enabled=False)
    )
    preview_tools = checkout_tools.create_checkout_tools(session_factory=db_factory)
    preview = run_tool(preview_tools, "preview_checkout", ADDRESS, a_id)

    assert preview["success"] is True and preview["order_placed"] is False
    assert Decimal(preview["preview"]["total"]) == price2 + Decimal("7.00")
    assert preview["preview"]["requires_price_verification"] is False
    assert str(v2) not in json.dumps(preview)
    with db_factory() as db:
        assert db.scalar(select(func.count()).select_from(Order).where(Order.customer_id == a_id)) == 1
        assert [item.variant_id for item in CartService(db).get_or_create_active_cart(a_id).items] == [v2]
