import json
import logging
from uuid import uuid4

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import ToolErrorMiddleware
from langchain.tools import tool
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field
from sqlalchemy.exc import OperationalError

from app.agents.commerce_agent import (
    PRODUCTS_FALLBACK,
    REWRITE_MARKER,
    SAFE_REPLY,
    TOOL_FAILURE_MESSAGE,
    find_unverified_details,
    handle_tool_error,
    presents_products_without_search,
    product_context_prompt,
    unverified_detail_guard,
)
from app.agents.context import CommerceAgentContext
from app.agents.prompts import SYSTEM_PROMPT
from app.schemas.commerce import ContextProduct, ProductContext
from app.services.commerce_agent_service import CommerceAgentService
from app.services.policy_service import StorePolicyService
from app.tools.store_policy_tool import create_store_policy_tools


class ScriptedModel(BaseChatModel):
    """Returns the scripted replies in order, repeating the last one."""

    replies: list[AIMessage]
    calls: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls.append(list(messages))
        reply = self.replies[min(len(self.calls), len(self.replies)) - 1]
        return ChatResult(generations=[ChatGeneration(message=reply.model_copy())])


@tool
def search_products(query: str) -> str:
    """Search products."""
    return json.dumps({"count": 1, "products": [{"id": "p1", "name": "Wrap Dress"}]})


@tool
def view_cart() -> str:
    """View the cart."""
    raise OperationalError("select * from carts where phone='+21600000000'", {}, Exception("db down"))


def build_agent(model, tools=(search_products,)):
    return create_agent(
        model=model,
        tools=list(tools),
        system_prompt=SYSTEM_PROMPT,
        checkpointer=InMemorySaver(),
        context_schema=CommerceAgentContext,
        middleware=[
            product_context_prompt,
            unverified_detail_guard,
            ToolErrorMiddleware(handle_tool_error),
        ],
    )


def tool_call(name: str, args: dict | None = None) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args or {}, "id": "call-1"}])


def ask(agent, text="How much is it?", product_context=None):
    return CommerceAgentService(agent).generate_response(
        uuid4(), uuid4(), text, product_context
    )


@pytest.mark.parametrize(
    "text, expected",
    [
        ("It costs $86.89", ["a currency"]),
        ("It costs 86.89 €", ["a currency"]),
        ("It costs 86.89 EUR", ["a currency"]),
        ("Le prix est 86.89 TND", ["a currency"]),
        ("Le prix est 86.89 DT", ["a currency"]),
        ("About 90 dinars", ["a currency"]),
        ("About 90 euros", ["a currency"]),
        ("Visit https://zayn.example", ["a website or URL"]),
        ("Visit www.zayn-store.tn", ["a website or URL"]),
        ("See zaynfashion.com for details", ["a website or URL"]),
        ("Email support@zayn.tn", ["a website or URL", "an email address"]),
    ],
)
def test_unverified_details_are_detected(text, expected):
    assert find_unverified_details(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "It is 86.89 (not confirmed).",
        "Is size M available for the *Contrast Trim Off-Shoulder Dress*?",
        "Your order ORD-04032953CD3E cannot be tracked in this chat yet.",
        "Désolé, je ne peux pas confirmer cette information.",
        "I found some lovely options! ✨ Would you like to explore one?",
    ],
)
def test_normal_replies_are_not_flagged(text):
    assert find_unverified_details(text) == []


def test_reply_with_currency_is_rewritten_once():
    model = ScriptedModel(
        replies=[
            AIMessage(content="It costs $86.89!"),
            AIMessage(content="It is 86.89, but this price is not confirmed."),
        ]
    )
    agent = build_agent(model)

    response = ask(agent)

    assert response.text == "It is 86.89, but this price is not confirmed."
    assert len(model.calls) == 2
    rewrite_request = model.calls[1][-1]
    assert isinstance(rewrite_request, SystemMessage)
    assert rewrite_request.content.startswith(REWRITE_MARKER)
    assert "a currency" in rewrite_request.content
    assert all("$86.89" not in str(message.content) for message in model.calls[1])


def test_reply_that_stays_unsafe_is_replaced():
    model = ScriptedModel(replies=[AIMessage(content="Order on www.zayn.com")])
    agent = build_agent(model)

    response = ask(agent, "Where can I order?")

    assert response.text == SAFE_REPLY
    assert len(model.calls) == 2


def test_rewrite_is_allowed_again_on_the_next_customer_message():
    model = ScriptedModel(
        replies=[
            AIMessage(content="It costs $10"),
            AIMessage(content="It is 10 (not confirmed)."),
            AIMessage(content="It costs €12"),
            AIMessage(content="It is 12 (not confirmed)."),
        ]
    )
    agent = build_agent(model)
    service = CommerceAgentService(agent)
    customer_id, conversation_id = uuid4(), uuid4()

    service.generate_response(customer_id, conversation_id, "First?")
    second = service.generate_response(customer_id, conversation_id, "Second?")

    assert second.text == "It is 12 (not confirmed)."


def test_clean_reply_is_not_changed():
    model = ScriptedModel(replies=[AIMessage(content="It is 86.89 (not confirmed).")])

    assert ask(build_agent(model)).text == "It is 86.89 (not confirmed)."
    assert len(model.calls) == 1


def test_products_from_search_survive_a_rewrite():
    model = ScriptedModel(
        replies=[
            tool_call("search_products", {"query": "dress"}),
            AIMessage(content="Prices start at $40!"),
            AIMessage(content="I found some lovely options!"),
        ]
    )

    response = ask(build_agent(model), "Show me dresses")

    assert response.text == "I found some lovely options!"
    assert [product["id"] for product in response.products] == ["p1"]


def test_tool_exception_becomes_a_safe_tool_result(caplog):
    model = ScriptedModel(
        replies=[tool_call("view_cart"), AIMessage(content="Sorry, I couldn't load your cart.")]
    )
    agent = build_agent(model, tools=(search_products, view_cart))

    with caplog.at_level(logging.ERROR):
        response = ask(agent, "What's in my cart?")

    assert response.text == "Sorry, I couldn't load your cart."
    tool_result = model.calls[1][-1]
    assert isinstance(tool_result, ToolMessage)
    assert tool_result.content == TOOL_FAILURE_MESSAGE
    assert "tool=view_cart, error_type=OperationalError" in caplog.text
    assert "21600000000" not in caplog.text
    assert "select" not in caplog.text


def test_invalid_tool_arguments_still_reach_the_model():
    @tool
    def check(product_id: int) -> str:
        """Check a product."""
        return "ok"

    model = ScriptedModel(
        replies=[tool_call("check", {"product_id": "not-a-number"}), AIMessage(content="Which product?")]
    )

    ask(build_agent(model, tools=(check,)))

    tool_result = model.calls[1][-1]
    assert isinstance(tool_result, ToolMessage)
    assert "product_id" in tool_result.content
    assert tool_result.content != TOOL_FAILURE_MESSAGE


def test_unconfigured_policy_does_not_suggest_inventing_contacts(tmp_path):
    policy_file = tmp_path / "policies.json"
    policy_file.write_text(json.dumps({"returns": {"status": "not_configured", "answer": None}}))
    (get_store_policy,) = create_store_policy_tools(StorePolicyService(policy_file))

    result = get_store_policy.invoke({"topic": "returns"})

    assert "has not been configured" in result
    assert "not confirmed" in result
    assert "Do not invent contact details" in result
    assert "contact store support" not in result


def test_configured_policy_is_returned_verbatim(tmp_path):
    policy_file = tmp_path / "policies.json"
    policy_file.write_text(
        json.dumps({"delivery": {"status": "configured", "answer": "Delivery in 3 days."}})
    )
    (get_store_policy,) = create_store_policy_tools(StorePolicyService(policy_file))

    assert get_store_policy.invoke({"topic": "delivery"}) == (
        "Official delivery policy: Delivery in 3 days."
    )


def test_prompt_forbids_invented_details_and_lists_unavailable_features():
    assert "Never write a currency symbol, currency code, or currency name." in SYSTEM_PROMPT
    assert "get_store_policy" in SYSTEM_PROMPT
    assert "not available in this chat yet" in SYSTEM_PROMPT
    assert "Never mention a website, URL, email address" in SYSTEM_PROMPT


def test_prompt_forbids_size_swaps_listed_products_and_wrong_price_notes():
    assert "Never substitute or convert a size or color." in SYSTEM_PROMPT
    assert "Never list product names as text instead." in SYSTEM_PROMPT
    assert '"[Product carousel shown]"' in SYSTEM_PROMPT
    assert 'without "not confirmed"' in SYSTEM_PROMPT


SHOWN = ProductContext(
    shown_products=(
        ContextProduct(1, uuid4(), "Ribbed Slit Wrap Dress"),
        ContextProduct(2, uuid4(), "Puff Sleeve Midi Dress"),
    )
)


@pytest.mark.parametrize(
    "text",
    [
        "Here are some lovely black dresses for you to check out! ✨",
        "I found some beautiful options for you!",
        "J'ai trouvé quelques robes noires pour vous.",
        "Voici quelques articles qui pourraient vous plaire.",
        "You could try the Ribbed Slit Wrap Dress or the Puff Sleeve Midi Dress.",
    ],
)
def test_products_presented_without_a_tool_call_are_flagged(text):
    assert presents_products_without_search(text, [], SHOWN)


@pytest.mark.parametrize(
    "text",
    [
        "Here are the available sizes: S, M, L.",
        "The Ribbed Slit Wrap Dress comes in S, M and L.",
        "Would you like to see dresses or skirts?",
        "Here is the dress you selected.",
    ],
)
def test_normal_replies_without_tools_are_not_flagged(text):
    assert not presents_products_without_search(text, [], SHOWN)


def test_replies_after_a_tool_call_are_not_flagged():
    turn = [tool_call("view_cart"), ToolMessage("{}", tool_call_id="call-1")]

    assert not presents_products_without_search(
        "Here are the items in your cart.", turn, SHOWN
    )


def test_products_announced_without_search_lead_to_a_search():
    model = ScriptedModel(
        replies=[
            AIMessage(content="Here are some lovely black dresses! Would you like to explore one?"),
            tool_call("search_products", {"query": "black dress"}),
            AIMessage(content="Here are some lovely black dresses! Would you like to explore one?"),
        ]
    )

    response = ask(build_agent(model), "yes show me", SHOWN)

    rewrite_request = model.calls[1][-1]
    assert isinstance(rewrite_request, SystemMessage)
    assert "search_products" in rewrite_request.content
    assert [product["id"] for product in response.products] == ["p1"]
    assert response.text.startswith("Here are some lovely black dresses")


def test_products_still_announced_without_search_become_a_question():
    model = ScriptedModel(replies=[AIMessage(content="I found some lovely options for you!")])

    response = ask(build_agent(model), "yes show me", SHOWN)

    assert response.text == PRODUCTS_FALLBACK
    assert response.products == []
    assert len(model.calls) == 2


def test_both_problems_are_named_in_one_rewrite():
    model = ScriptedModel(
        replies=[
            AIMessage(content="Here are some dresses from $40!"),
            AIMessage(content="Which dresses would you like to see?"),
        ]
    )

    response = ask(build_agent(model), "yes show me", SHOWN)

    rewrite_request = model.calls[1][-1].content
    assert "a currency" in rewrite_request
    assert "products without searching" in rewrite_request
    assert response.text == "Which dresses would you like to see?"
