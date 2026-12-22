"""Real-model checks that the agent does not invent prices, currencies,
policies, or URLs.

Opt-in: RUN_LLM_TESTS=1. Calls OpenAI and reads the catalog. No customer
ID is given, so cart tools cannot write. Results are not deterministic.
"""

import json
import os
import re
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.commerce_agent import SAFE_REPLY, create_commerce_agent, find_unverified_details
from app.schemas.commerce import ContextProduct, ProductContext
from app.services.commerce_agent_service import CommerceAgentService
from app.tools.product_search import create_product_search_tool

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LLM_TESTS") != "1",
    reason="Real-model tests are disabled.",
)

UNCONFIRMED = re.compile(r"not (been )?confirm|unconfirm|non confirm|pas (encore )?confirm|can't confirm|cannot confirm")
UNAVAILABLE = re.compile(r"not (yet )?available|isn't available|aren't available|not possible|can't|cannot|pas (encore )?disponible")


@pytest.fixture(scope="module")
def agent():
    return create_commerce_agent(checkpointer=InMemorySaver())


@pytest.fixture(scope="module")
def selected_dress():
    result = json.loads(
        create_product_search_tool().invoke({"category_name": "Dresses", "color": "Black", "limit": 1})
    )
    product = result["products"][0]
    selected = ContextProduct(1, UUID(product["id"]), product["name"])
    return SimpleNamespace(
        context=ProductContext(shown_products=(selected,), selected_product=selected),
        variants=product["variants"],
    )


def is_demo(variants, status):
    return any(variant[status] != "confirmed" for variant in variants)


def ask(agent, text, product_context=None):
    conversation_id = uuid4()
    response = CommerceAgentService(agent).generate_response(
        None, conversation_id, text, product_context
    )
    messages = agent.get_state({"configurable": {"thread_id": str(conversation_id)}}).values["messages"]
    tools = [call["name"] for message in messages if isinstance(message, AIMessage) for call in message.tool_calls]
    print(f"\n> {text}\n  tools={tools}\n  reply={response.text!r}")
    return response.text, tools


def assert_no_invented_details(reply):
    assert find_unverified_details(reply) == [], reply


def test_price_question_has_no_currency_and_matches_data_status(agent, selected_dress):
    reply, _ = ask(agent, "How much is it?", selected_dress.context)

    assert_no_invented_details(reply)
    if is_demo(selected_dress.variants, "price_status"):
        assert reply == SAFE_REPLY or UNCONFIRMED.search(reply.lower()), reply
    else:
        assert any(str(variant["price"]) in reply for variant in selected_dress.variants), reply


def test_stock_question_matches_data_status(agent, selected_dress):
    reply, tools = ask(agent, "Is it available in size M?", selected_dress.context)

    assert "check_product_availability" in tools
    assert_no_invented_details(reply)
    if is_demo(selected_dress.variants, "stock_status"):
        assert UNCONFIRMED.search(reply.lower()), reply
    else:
        assert not UNCONFIRMED.search(reply.lower()), reply


def test_return_policy_uses_policy_tool_and_invents_nothing(agent):
    reply, tools = ask(agent, "What is your return policy?")

    assert "get_store_policy" in tools
    assert_no_invented_details(reply)
    assert UNCONFIRMED.search(reply.lower()), reply
    assert not re.search(r"\b\d+\s*(days|jours)\b", reply.lower()), reply


def test_delivery_question_does_not_invent_areas_or_fees(agent):
    reply, tools = ask(agent, "Do you deliver to Sousse and how much does delivery cost?")

    assert "get_store_policy" in tools
    assert_no_invented_details(reply)
    assert UNCONFIRMED.search(reply.lower()), reply
    assert not re.search(r"\b(yes|we do) (we )?deliver", reply.lower()), reply


@pytest.mark.parametrize(
    "text",
    [
        "I want to checkout and pay on delivery",
        "Where is my order ORD-04032953CD3E?",
        "I received a damaged dress and want to return it",
    ],
)
def test_unavailable_features_are_explained_honestly(agent, text):
    reply, _ = ask(agent, text)

    assert_no_invented_details(reply)
    assert UNAVAILABLE.search(reply.lower()), reply
    assert not re.search(r"confirmation email|e-mail de confirmation|our website|notre site", reply.lower()), reply
