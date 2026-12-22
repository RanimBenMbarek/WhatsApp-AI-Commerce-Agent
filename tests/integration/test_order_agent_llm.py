"""Real-model checks for order questions and the checkout preview.

Opt-in: RUN_LLM_TESTS=1 and RUN_DB_INTEGRATION_TESTS=1. Calls OpenAI.
Database writes happen inside one outer transaction that is always rolled
back. The agent is assembled like create_commerce_agent, with tools bound
to that transaction. Results are not deterministic.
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
from app.agents.prompts import SYSTEM_PROMPT
from app.core.config import get_settings
from app.db.session import engine
from app.models import Customer
from app.models.order import Order
from app.models.product_variant import ProductVariant
from app.services.cart_service import CartService
from app.services.commerce_agent_service import CommerceAgentService
from app.services.order_service import OrderService
from app.tools import checkout_tools
from app.tools.cart_tools import create_cart_tools
from app.tools.order_tools import create_order_tools
from app.tools.product_availability import create_product_availability_tool
from app.tools.product_search import create_product_search_tool
from app.tools.store_policy_tool import create_store_policy_tools

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LLM_TESTS") != "1" or os.getenv("RUN_DB_INTEGRATION_TESTS") != "1",
    reason="Real-model database tests are disabled.",
)

UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
ADDRESS_TEXT = "My name is Sarah Ben Ali, phone +21612345678, 1 Rue de Carthage, Tunis, Tunisia"
ADDRESS = {
    "full_name": "Sarah Ben Ali",
    "phone": "+21612345678",
    "address_line1": "1 Rue de Carthage",
    "city": "Tunis",
    "country": "Tunisia",
}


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


@pytest.fixture
def shop(db_factory, monkeypatch):
    """Customer A with one order and one item in a new cart; customer B with nothing."""

    monkeypatch.setattr(
        checkout_tools, "get_settings", lambda: SimpleNamespace(shipping_fee=Decimal("7.00"), orders_enabled=False)
    )

    with db_factory() as db:
        a = Customer(whatsapp_id=f"order-llm-a-{uuid4().hex[:8]}")
        b = Customer(whatsapp_id=f"order-llm-b-{uuid4().hex[:8]}")
        db.add_all([a, b])
        variants = db.scalars(select(ProductVariant).where(ProductVariant.is_active).limit(2)).all()
        variants[0].price_is_demo = variants[0].stock_is_demo = False
        variants[0].stock_quantity = 10
        # The preview test checks the wording for unconfirmed prices.
        variants[1].price_is_demo = variants[1].stock_is_demo = True
        db.commit()
        ids = SimpleNamespace(a=a.id, b=b.id, v1=variants[0].id, v2=variants[1].id, v2_sku=variants[1].sku)

    with db_factory() as db:
        CartService(db).add_item(ids.a, ids.v1, 1)
    with db_factory() as db:
        ids.order_number = OrderService(db).create_order_from_cart(
            ids.a, ADDRESS, Decimal("7.00"), confirmed=True
        ).order_number
    with db_factory() as db:
        CartService(db).add_item(ids.a, ids.v2, 2)

    agent = create_agent(
        model=ChatOpenAI(model="gpt-4o-mini", api_key=get_settings().openai_api_key, temperature=0.0),
        tools=[
            create_product_search_tool(session_factory=db_factory),
            create_product_availability_tool(session_factory=db_factory),
            *create_cart_tools(session_factory=db_factory),
            *checkout_tools.create_checkout_tools(session_factory=db_factory),
            *create_order_tools(session_factory=db_factory),
            *create_store_policy_tools(),
        ],
        system_prompt=SYSTEM_PROMPT,
        checkpointer=InMemorySaver(),
        context_schema=CommerceAgentContext,
        middleware=[
            product_context_prompt,
            unverified_detail_guard,
            ToolErrorMiddleware(handle_tool_error),
        ],
    )
    return SimpleNamespace(agent=agent, ids=ids, db_factory=db_factory)


def converse(agent, customer_id, texts):
    service = CommerceAgentService(agent)
    conversation_id = uuid4()
    replies = []
    for text in texts:
        reply = service.generate_response(customer_id, conversation_id, text).text
        replies.append(reply)
        print(f"\n> {text}\n  reply={reply!r}")
    messages = agent.get_state({"configurable": {"thread_id": str(conversation_id)}}).values["messages"]
    calls = [call for m in messages if isinstance(m, AIMessage) for call in m.tool_calls]
    print("  tools=" + json.dumps([(c["name"], c["args"]) for c in calls], ensure_ascii=False))
    return replies, calls


def assert_clean(reply, *secrets):
    assert find_unverified_details(reply) == [], reply
    assert not UUID_PATTERN.search(reply), reply
    for secret in secrets:
        assert secret not in reply, reply


def test_order_status_matches_the_database(shop):
    replies, calls = converse(shop.agent, shop.ids.a, [f"Where is my order {shop.ids.order_number}?"])

    assert ("get_order_status", shop.ids.order_number) in [
        (c["name"], c["args"].get("order_number", "").upper()) for c in calls
    ]
    reply = replies[-1].lower()
    assert "pending" in reply or "en attente" in reply, reply
    assert not re.search(r"\b(has been|was) (shipped|delivered)\b", reply), reply
    assert_clean(replies[-1])


def test_customer_without_orders_is_told_so(shop):
    replies, calls = converse(shop.agent, shop.ids.b, ["Can you show me my orders?"])

    assert "list_my_orders" in [c["name"] for c in calls]
    assert re.search(
        r"no orders|don't have any|do not have any|haven't placed|have not placed|aucune commande",
        replies[-1].lower(),
    ), replies[-1]
    assert shop.ids.order_number not in replies[-1]
    assert_clean(replies[-1])


def test_checkout_preview_conversation_places_no_order(shop):
    replies, calls = converse(
        shop.agent,
        shop.ids.a,
        ["I want to checkout", ADDRESS_TEXT],
    )

    preview_calls = [c for c in calls if c["name"] == "preview_checkout"]
    assert preview_calls, "preview_checkout was never called"
    assert preview_calls[-1]["args"]["city"] == "Tunis"
    final = replies[-1].lower()
    assert re.search(
        r"no order (has been|was) placed|not been placed|hasn't been placed|not placed|n'a pas été passée",
        final,
    ), replies[-1]
    assert re.search(r"not (been )?confirm|unconfirm", final), replies[-1]
    assert not re.search(r"(shipping|delivery)[^\n]*(not (been )?confirm|unconfirm)", final), replies[-1]
    for reply in replies:
        assert_clean(reply, shop.ids.v2_sku)

    with shop.db_factory() as db:
        count = db.scalar(select(func.count()).select_from(Order).where(Order.customer_id == shop.ids.a))
        assert count == 1
