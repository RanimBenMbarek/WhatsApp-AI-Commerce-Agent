
import json
from uuid import uuid4
from unittest.mock import Mock

from langchain_core.messages import HumanMessage, AIMessage, ToolMessage

from app.services.commerce_agent_service import CommerceAgentService


def make_search_tool_message(products):
    return ToolMessage(
        content=json.dumps({"count": len(products), "products": products}),
        name="search_products",
        tool_call_id="search_call",
    )


def test_generate_response_extracts_products_from_current_turn():
    old_product = {"id": "old-product", "name": "Old Dress"}
    current_product = {"id": "new-product", "name": "New Dress"}

    agent = Mock()
    agent.invoke.return_value = {
        "messages": [
            HumanMessage(content="Show me dresses"),
            make_search_tool_message([old_product]),
            AIMessage(content="Here are some dresses."),
            HumanMessage(content="Show me new dresses"),
            make_search_tool_message([current_product]),
            AIMessage(content="Here are the new dresses."),
        ]
    }

    service = CommerceAgentService(agent)

    response = service.generate_response(
        customer_id=uuid4(),
        conversation_id=uuid4(),
        message_text="Show me new dresses",
    )

    assert response.text == "Here are the new dresses."
    assert response.products == [current_product]


def test_generate_response_returns_empty_products_when_no_search_occurs():
    agent = Mock()
    agent.invoke.return_value = {
        "messages": [
            HumanMessage(content="Do you have the black one in size M?"),
            AIMessage(content="Let me check the availability."),
        ]
    }

    service = CommerceAgentService(agent)

    response = service.generate_response(
        customer_id=uuid4(),
        conversation_id=uuid4(),
        message_text="Do you have the black one in size M?",
    )

    assert response.text == "Let me check the availability."
    assert response.products == []
