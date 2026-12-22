import json
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import ToolErrorMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from app.agents.commerce_agent import TOOL_FAILURE_MESSAGE, handle_tool_error
from app.agents.context import CommerceAgentContext
from app.exceptions.cart import CartNotFoundError
from app.exceptions.order import OrderNotFoundError
from app.models.order import OrderStatus, PaymentMethod, PaymentStatus
from app.schemas.order import CheckoutItemPreview, CheckoutPreview, ShippingAddress
from app.tools import checkout_tools, order_tools

CUSTOMER_ID = uuid4()
ADDRESS = {
    "full_name": "Sarah Ben Ali",
    "phone": "+21612345678",
    "address_line1": "1 Rue de Carthage",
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


def run_tool(tools, name, args, customer_id=CUSTOMER_ID):
    agent = create_agent(
        model=OneToolCallModel(call={"name": name, "args": args}),
        tools=tools,
        checkpointer=InMemorySaver(),
        context_schema=CommerceAgentContext,
        middleware=[ToolErrorMiddleware(handle_tool_error)],
    )
    result = agent.invoke(
        {"messages": [{"role": "user", "content": name}]},
        config={"configurable": {"thread_id": str(uuid4())}},
        context={"customer_id": customer_id},
    )
    content = next(m for m in result["messages"] if isinstance(m, ToolMessage)).content
    return json.loads(content) if content.startswith("{") else content


def make_order(**overrides):
    now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    values = {
        "id": uuid4(),
        "customer_id": CUSTOMER_ID,
        "order_number": "ORD-1A2B3C4D5E6F",
        "status": OrderStatus.PENDING,
        "payment_status": PaymentStatus.UNPAID,
        "payment_method": PaymentMethod.ON_DELIVERY,
        "created_at": now,
        "subtotal": Decimal("86.89"),
        "shipping_fee": Decimal("7.00"),
        "total": Decimal("93.89"),
        "carrier": None,
        "tracking_number": None,
        "shipped_at": None,
        "delivered_at": None,
        "items": [
            SimpleNamespace(
                id=uuid4(),
                variant_id=uuid4(),
                sku="SKU-SECRET",
                product_name="Wrap Dress",
                variant_description="Size: M, Color: Black",
                quantity=1,
                unit_price=Decimal("86.89"),
                line_total=Decimal("86.89"),
            )
        ],
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.fixture
def order_service(monkeypatch):
    service = MagicMock()
    monkeypatch.setattr(order_tools, "OrderService", MagicMock(return_value=service))
    return service


@pytest.fixture
def tools():
    factory = MagicMock()
    factory.return_value.__enter__.return_value = MagicMock()
    return order_tools.create_order_tools(session_factory=factory) + (
        checkout_tools.create_checkout_tools(session_factory=factory)
    )


def assert_no_internal_ids(result, order):
    text = json.dumps(result)
    for value in (str(order.id), str(order.customer_id), str(order.items[0].variant_id), "SKU-SECRET"):
        assert value not in text


def test_list_my_orders_uses_context_customer_and_hides_ids(order_service, tools):
    order = make_order()
    order_service.list_orders.return_value = [order]

    result = run_tool(tools, "list_my_orders", {})

    order_service.list_orders.assert_called_once_with(CUSTOMER_ID, limit=10)
    assert result["count"] == 1
    summary = result["orders"][0]
    assert summary["order_number"] == "ORD-1A2B3C4D5E6F"
    assert summary["status"] == "pending"
    assert summary["ordered_on"] == "2026-12-05"
    assert summary["items"][0]["product_name"] == "Wrap Dress"
    assert "tracking_number" not in summary and "carrier" not in summary
    assert_no_internal_ids(result, order)


def test_list_my_orders_with_no_orders(order_service, tools):
    order_service.list_orders.return_value = []

    assert run_tool(tools, "list_my_orders", {}) == {"success": True, "count": 0, "orders": []}


def test_get_order_status_normalizes_number_and_shows_tracking(order_service, tools):
    order = make_order(
        status=OrderStatus.SHIPPED,
        carrier="Aramex",
        tracking_number="TRK123",
        shipped_at=datetime(2026, 12, 6, tzinfo=timezone.utc),
    )
    order_service.get_order_by_number.return_value = order

    result = run_tool(tools, "get_order_status", {"order_number": " ord-1a2b 3c4d5e6f "})

    order_service.get_order_by_number.assert_called_once_with("ORD-1A2B3C4D5E6F", CUSTOMER_ID)
    assert result["found"] is True
    assert result["order"]["status"] == "shipped"
    assert result["order"]["carrier"] == "Aramex"
    assert result["order"]["tracking_number"] == "TRK123"
    assert result["order"]["shipped_on"] == "2026-12-06"
    assert_no_internal_ids(result, order)


def test_unknown_and_foreign_orders_get_the_same_answer(order_service, tools):
    order_service.get_order_by_number.side_effect = OrderNotFoundError("Order not found.")

    result = run_tool(tools, "get_order_status", {"order_number": "ORD-OTHERCUSTOMER"})

    assert result == {
        "success": True,
        "found": False,
        "message": order_tools.ORDER_NOT_FOUND_MESSAGE,
    }


@pytest.mark.parametrize(
    "name, args",
    [
        ("list_my_orders", {}),
        ("get_order_status", {"order_number": "ORD-1"}),
        ("preview_checkout", ADDRESS),
    ],
)
def test_tools_require_an_identified_customer(order_service, tools, name, args):
    result = run_tool(tools, name, args, customer_id=None)

    assert result["success"] is False
    order_service.list_orders.assert_not_called()
    order_service.get_order_by_number.assert_not_called()


@pytest.fixture
def checkout(monkeypatch):
    settings = SimpleNamespace(shipping_fee=Decimal("7.00"), orders_enabled=False)
    monkeypatch.setattr(checkout_tools, "get_settings", lambda: settings)
    service = MagicMock()
    monkeypatch.setattr(checkout_tools, "OrderService", MagicMock(return_value=service))
    return SimpleNamespace(settings=settings, service=service)


def make_preview():
    variant_id = uuid4()
    return variant_id, CheckoutPreview(
        items=[
            CheckoutItemPreview(
                variant_id=variant_id,
                product_name="Wrap Dress",
                sku="SKU-SECRET",
                variant_description="Size: M, Color: Black",
                quantity=2,
                unit_price=Decimal("86.89"),
                line_total=Decimal("173.78"),
            )
        ],
        subtotal=Decimal("173.78"),
        shipping_fee=Decimal("7.00"),
        total=Decimal("180.78"),
        shipping_address=ShippingAddress(**ADDRESS),
        payment_method="on_delivery",
        requires_price_verification=True,
        requires_stock_verification=True,
    )


def test_checkout_preview_uses_context_customer_and_on_delivery_only(checkout, tools):
    variant_id, preview = make_preview()
    checkout.service.preview_checkout.return_value = preview

    result = run_tool(tools, "preview_checkout", ADDRESS)

    kwargs = checkout.service.preview_checkout.call_args.kwargs
    assert kwargs["customer_id"] == CUSTOMER_ID
    assert kwargs["shipping_fee"] == Decimal("7.00")
    assert kwargs["payment_method"] == PaymentMethod.ON_DELIVERY
    assert result["success"] is True
    assert result["order_placed"] is False
    assert "No order has been placed" in result["notice"]
    assert result["preview"]["total"] == "180.78"
    assert result["preview"]["requires_price_verification"] is True
    assert result["preview"]["items"][0]["product_name"] == "Wrap Dress"
    text = json.dumps(result)
    assert str(variant_id) not in text and "SKU-SECRET" not in text


def test_checkout_preview_has_no_payment_method_argument(tools):
    preview_tool = next(tool for tool in tools if tool.name == "preview_checkout")

    assert "payment_method" not in preview_tool.tool_call_schema.model_json_schema()["properties"]


def test_checkout_preview_without_shipping_fee_is_unavailable(checkout, tools):
    checkout.settings.shipping_fee = None

    result = run_tool(tools, "preview_checkout", ADDRESS)

    assert result["success"] is False
    assert "shipping fee has not been configured" in result["error"]
    checkout.service.preview_checkout.assert_not_called()


def test_checkout_preview_reports_business_errors(checkout, tools):
    checkout.service.preview_checkout.side_effect = CartNotFoundError("No active cart was found.")

    assert run_tool(tools, "preview_checkout", ADDRESS) == {
        "success": False,
        "error": "No active cart was found.",
    }


def test_checkout_preview_names_invalid_fields_only(checkout, tools, monkeypatch):
    from app.services.order_service import OrderService as RealOrderService

    monkeypatch.setattr(checkout_tools, "OrderService", RealOrderService)

    result = run_tool(tools, "preview_checkout", {**ADDRESS, "phone": ""})

    assert result == {"success": False, "error": "Missing or invalid delivery details: phone"}


def test_unexpected_checkout_error_reaches_the_tool_error_middleware(checkout, tools):
    checkout.service.preview_checkout.side_effect = RuntimeError("TypeError-like bug")

    assert run_tool(tools, "preview_checkout", ADDRESS) == TOOL_FAILURE_MESSAGE
