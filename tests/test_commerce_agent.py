
from unittest.mock import MagicMock
from langgraph.checkpoint.memory import InMemorySaver
from app.agents import commerce_agent


def test_agent_registers_search_and_availability_tools(monkeypatch):
    fake_settings = MagicMock()
    fake_settings.openai_api_key = "test-key"

    monkeypatch.setattr(
        commerce_agent,
        "get_settings",
        lambda: fake_settings,
    )

    fake_search_tool = MagicMock()
    fake_search_tool.name = "search_products"

    fake_availability_tool = MagicMock()
    fake_availability_tool.name = "check_product_availability"

    monkeypatch.setattr(
        commerce_agent,
        "create_product_search_tool",
        lambda: fake_search_tool,
    )
    monkeypatch.setattr(
        commerce_agent,
        "create_product_availability_tool",
        lambda: fake_availability_tool,
    )

    fake_agent = MagicMock()

    create_agent_mock = MagicMock(return_value=fake_agent)
    monkeypatch.setattr(
        commerce_agent,
        "create_agent",
        create_agent_mock,
    )
    monkeypatch.setattr(
        commerce_agent,
        "ChatOpenAI",
        MagicMock(),
    )

    result = commerce_agent.create_commerce_agent()

    assert result is fake_agent

    registered_tools = create_agent_mock.call_args.kwargs["tools"]
    registered_names = {tool.name for tool in registered_tools}
    assert registered_names == {
        "search_products",
        "check_product_availability",
        "add_to_cart",
        "view_cart",
        "update_cart_item",
        "remove_from_cart",
        "preview_checkout",
        "list_my_orders",
        "get_order_status",
        "get_store_policy",
    }
    checkpointer = create_agent_mock.call_args.kwargs["checkpointer"]

    assert isinstance(checkpointer, InMemorySaver)

    middleware = create_agent_mock.call_args.kwargs["middleware"]
    assert commerce_agent.unverified_detail_guard in middleware
    assert any(
        isinstance(item, commerce_agent.ToolErrorMiddleware)
        for item in middleware
    )
