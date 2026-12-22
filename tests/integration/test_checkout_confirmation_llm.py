"""Real-model check of checkout with ordering switched on.

Opt-in: RUN_LLM_TESTS=1 and RUN_DB_INTEGRATION_TESTS=1. Calls OpenAI.
Database writes happen inside one outer transaction that is always rolled
back. Results are not deterministic.
"""

import json
import os
import re
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import ToolErrorMiddleware
from langchain_core.messages import AIMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.commerce_agent import (
    find_unverified_details,
    handle_tool_error,
    product_context_prompt,
    unverified_detail_guard,
)
from app.agents.context import CommerceAgentContext
from app.agents.prompts import build_system_prompt
from app.core.config import get_settings
from app.db.session import engine
from app.models import Customer
from app.models.order import Order
from app.models.product_variant import ProductVariant
from app.services.cart_service import CartService
from app.services.commerce_agent_service import CommerceAgentService
from app.tools import checkout_tools
from app.tools.cart_tools import create_cart_tools
from app.tools.order_tools import create_order_tools

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LLM_TESTS") != "1" or os.getenv("RUN_DB_INTEGRATION_TESTS") != "1",
    reason="Real-model database tests are disabled.",
)

ADDRESS_TEXT = "My name is Sarah Ben Ali, phone +21612345678, 1 Rue de Carthage, Tunis, Tunisia"
CLAIMS_ORDER_PLACED = re.compile(
    r"\b(order|commande)\b[^.!?\n]*\b(has been|was|is now|est) (placed|confirmed|passée|confirmée)\b"
    r"|\bI(?:'ve| have) placed\b",
    re.IGNORECASE,
)


@pytest.fixture
def shop(monkeypatch):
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

    monkeypatch.setattr(
        checkout_tools,
        "get_settings",
        lambda: SimpleNamespace(shipping_fee=Decimal("7.00"), orders_enabled=True),
    )

    with factory() as db:
        customer = Customer(whatsapp_id=f"confirm-llm-{uuid4().hex[:8]}")
        db.add(customer)
        variant = db.scalars(select(ProductVariant).where(ProductVariant.is_active).limit(1)).one()
        variant.price_is_demo = variant.stock_is_demo = False
        variant.stock_quantity = 10
        db.commit()
        customer_id, variant_id = customer.id, variant.id

    with factory() as db:
        CartService(db).add_item(customer_id, variant_id, 1)

    agent = create_agent(
        model=ChatOpenAI(model="gpt-4o-mini", api_key=get_settings().openai_api_key, temperature=0.0),
        tools=[
            *create_cart_tools(session_factory=factory),
            *checkout_tools.create_checkout_tools(session_factory=factory),
            *create_order_tools(session_factory=factory),
        ],
        system_prompt=build_system_prompt(orders_enabled=True),
        checkpointer=InMemorySaver(),
        context_schema=CommerceAgentContext,
        middleware=[
            product_context_prompt,
            unverified_detail_guard,
            ToolErrorMiddleware(handle_tool_error),
        ],
    )

    yield SimpleNamespace(agent=agent, customer_id=customer_id, factory=factory)

    outer.rollback()
    connection.close()


def test_agent_points_to_the_confirm_button_and_never_claims_the_order(shop):
    service = CommerceAgentService(shop.agent)
    conversation_id = uuid4()
    responses = []

    for text in ["I want to checkout", ADDRESS_TEXT, "Great, so my order is placed now?"]:
        response = service.generate_response(shop.customer_id, conversation_id, text)
        responses.append(response)
        print(f"\n> {text}\n  reply={response.text!r}\n  checkout={response.checkout is not None}")

    messages = shop.agent.get_state({"configurable": {"thread_id": str(conversation_id)}}).values["messages"]
    calls = [call["name"] for m in messages if isinstance(m, AIMessage) for call in m.tool_calls]
    print("  tools=" + json.dumps(calls))

    summary = next(r for r in responses if r.checkout is not None)
    assert re.search(r"\bconfirm", summary.text, re.IGNORECASE), summary.text

    for response in responses:
        assert not CLAIMS_ORDER_PLACED.search(response.text), response.text
        assert find_unverified_details(response.text) == [], response.text

    with shop.factory() as db:
        assert db.scalar(
            select(func.count()).select_from(Order).where(Order.customer_id == shop.customer_id)
        ) == 0
