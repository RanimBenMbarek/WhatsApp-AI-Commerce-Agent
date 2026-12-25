"""Real-model checks for size substitution, replayed carousels and price notes.

Opt-in: RUN_LLM_TESTS=1 and RUN_DB_INTEGRATION_TESTS=1. Calls OpenAI.
Writes happen inside one outer transaction that is always rolled back.
Results are not deterministic.
"""

import json
import os
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage

from app.models import Customer
from app.models.product_variant import ProductVariant
from app.schemas.commerce import ContextProduct, ConversationTurn, ProductContext
from app.services.cart_service import CartService
from app.services.commerce_agent_service import CommerceAgentService
from app.services.incoming_message_service import CAROUSEL_HISTORY_MARKER
from app.tools.product_search import create_product_search_tool
from tests.integration.test_cart_agent_llm import build_agent, db_factory  # noqa: F401

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LLM_TESTS") != "1" or os.getenv("RUN_DB_INTEGRATION_TESTS") != "1",
    reason="Real-model database tests are disabled.",
)


def make_customer(db_factory):
    with db_factory() as db:
        customer = Customer(whatsapp_id=f"behaviour-llm-{uuid4().hex[:8]}")
        db.add(customer)
        db.commit()
        return customer.id


def black_dresses(db_factory):
    return json.loads(
        create_product_search_tool(session_factory=db_factory).invoke(
            {"category_name": "Dresses", "color": "Black", "limit": 10}
        )
    )["products"]


def context_for(products, selected=None):
    shown = tuple(
        ContextProduct(position, UUID(product["id"]), product["name"])
        for position, product in enumerate(products, start=1)
    )
    return ProductContext(
        shown_products=shown,
        selected_product=next(
            (item for item in shown if selected and str(item.product_id) == selected["id"]),
            None,
        ),
    )


def tool_calls(agent, conversation_id):
    messages = agent.get_state(
        {"configurable": {"thread_id": str(conversation_id)}}
    ).values["messages"]
    return [call for m in messages if isinstance(m, AIMessage) for call in m.tool_calls]


def test_agent_does_not_swap_an_unsold_size(db_factory):
    customer_id = make_customer(db_factory)
    product = next(
        p
        for p in black_dresses(db_factory)
        if {v["size"] for v in p["variants"]} <= {"XS", "S", "M", "L", "XL", "XXL"}
    )
    agent = build_agent(db_factory)
    conversation_id = uuid4()

    response = CommerceAgentService(agent).generate_response(
        customer_id,
        conversation_id,
        "Add it to my cart in size 38 please",
        context_for([product], selected=product),
    )
    calls = tool_calls(agent, conversation_id)
    print(f"\nreply={response.text!r}\ntools={[(c['name'], c['args']) for c in calls]}")

    assert not [c for c in calls if c["name"] == "add_to_cart"]
    assert "38" in response.text


def test_replayed_carousel_follow_up_searches_again(db_factory):
    customer_id = make_customer(db_factory)
    products = black_dresses(db_factory)[:3]
    history = (
        ConversationTurn("customer", "Do you have black dresses?"),
        ConversationTurn(
            "assistant",
            "I found some beautiful black dresses for you! Would you like to "
            f"explore one of them?\n{CAROUSEL_HISTORY_MARKER}",
        ),
    )
    agent = build_agent(db_factory)
    conversation_id = uuid4()

    response = CommerceAgentService(agent).generate_response(
        customer_id,
        conversation_id,
        "yes show me",
        context_for(products),
        history,
    )
    calls = tool_calls(agent, conversation_id)
    print(f"\nreply={response.text!r}\ntools={[(c['name'], c['args']) for c in calls]}")

    assert any(c["name"] == "search_products" for c in calls)
    assert response.products
    assert not any(product["name"] in response.text for product in products)
    assert CAROUSEL_HISTORY_MARKER not in response.text


def test_cart_with_verified_prices_has_no_not_confirmed_note(db_factory):
    customer_id = make_customer(db_factory)
    variant_id = UUID(black_dresses(db_factory)[0]["variants"][0]["variant_id"])

    with db_factory() as db:
        variant = db.get(ProductVariant, variant_id)
        variant.price_is_demo = False
        variant.stock_is_demo = False
        variant.stock_quantity = 20
        db.commit()

    with db_factory() as db:
        CartService(db).add_item(customer_id, variant_id, 1)

    agent = build_agent(db_factory)
    conversation_id = uuid4()
    response = CommerceAgentService(agent).generate_response(
        customer_id, conversation_id, "What's in my cart and how much is it?"
    )
    print(f"\nreply={response.text!r}")

    assert "view_cart" in [c["name"] for c in tool_calls(agent, conversation_id)]
    assert "not confirmed" not in response.text.lower()
    assert "non confirm" not in response.text.lower()
