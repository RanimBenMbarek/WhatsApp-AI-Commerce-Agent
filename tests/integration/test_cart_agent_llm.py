"""Real-model check that the agent adds the exact variant to the cart.

Opt-in: RUN_LLM_TESTS=1 and RUN_DB_INTEGRATION_TESTS=1. Calls OpenAI.
Cart writes happen inside one outer transaction that is always rolled back.
The agent is assembled like create_commerce_agent, with tools bound to
that transaction. Results are not deterministic.
"""

import json
import os
import re
from uuid import UUID, uuid4

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import ToolErrorMiddleware
from langchain_core.messages import AIMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.orm import Session

from app.agents.commerce_agent import (
    handle_tool_error,
    product_context_prompt,
    unverified_detail_guard,
)
from app.agents.context import CommerceAgentContext
from app.agents.prompts import SYSTEM_PROMPT
from app.core.config import get_settings
from app.db.session import engine
from app.models import Customer
from app.models.product_variant import ProductVariant
from app.schemas.commerce import ContextProduct, ProductContext
from app.services.cart_service import CartService
from app.services.commerce_agent_service import CommerceAgentService
from app.tools.cart_tools import create_cart_tools
from app.tools.product_availability import create_product_availability_tool
from app.tools.product_search import create_product_search_tool
from app.tools.store_policy_tool import create_store_policy_tools

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LLM_TESTS") != "1" or os.getenv("RUN_DB_INTEGRATION_TESTS") != "1",
    reason="Real-model database tests are disabled.",
)

UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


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


def build_agent(db_factory):
    return create_agent(
        model=ChatOpenAI(
            model="gpt-4o-mini",
            api_key=get_settings().openai_api_key,
            temperature=0.0,
        ),
        tools=[
            create_product_search_tool(session_factory=db_factory),
            create_product_availability_tool(session_factory=db_factory),
            *create_cart_tools(session_factory=db_factory),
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


def test_agent_adds_the_exact_variant_and_shows_the_cart_without_ids(db_factory):
    with db_factory() as db:
        customer = Customer(whatsapp_id=f"cart-llm-{uuid4().hex[:8]}")
        db.add(customer)
        db.commit()
        customer_id = customer.id

    products = json.loads(
        create_product_search_tool(session_factory=db_factory).invoke(
            {"category_name": "Dresses", "color": "Black", "limit": 10}
        )
    )["products"]
    target = next(p for p in products if any(v["size"] == "M" for v in p["variants"]))
    rest = [p for p in products if p is not target]
    shown = [rest[0], target, rest[1]]
    context = ProductContext(
        shown_products=tuple(
            ContextProduct(position, UUID(product["id"]), product["name"])
            for position, product in enumerate(shown, start=1)
        )
    )

    agent = build_agent(db_factory)
    service = CommerceAgentService(agent)
    conversation_id = uuid4()
    replies, tool_calls = [], []

    for text in (
        "Is the second one available in size M?",
        "Add it to my cart",
        "What's in my cart?",
    ):
        response = service.generate_response(customer_id, conversation_id, text, context)
        replies.append(response.text)
        print(f"\n> {text}\n  reply={response.text!r}")

    messages = agent.get_state({"configurable": {"thread_id": str(conversation_id)}}).values["messages"]
    tool_calls = [call for m in messages if isinstance(m, AIMessage) for call in m.tool_calls]
    print("  tools=" + json.dumps([(c["name"], c["args"]) for c in tool_calls]))

    added = [call["args"]["variant_id"] for call in tool_calls if call["name"] == "add_to_cart"]
    assert added, "add_to_cart was never called"

    with db_factory() as db:
        variant = db.get(ProductVariant, UUID(added[-1]))
        assert variant is not None
        assert str(variant.product_id) == target["id"]
        assert variant.size == "M"

        cart = CartService(db).get_or_create_active_cart(customer_id)
        assert [(str(item.variant_id), item.quantity) for item in cart.items] == [(added[-1], 1)]

    assert "view_cart" in [call["name"] for call in tool_calls]
    cart_reply = replies[-1]
    assert target["name"].split()[0].lower() in cart_reply.lower(), cart_reply
    for reply in replies:
        assert not UUID_PATTERN.search(reply), reply
        assert variant.sku not in reply, reply
