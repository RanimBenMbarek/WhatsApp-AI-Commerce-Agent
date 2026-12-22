import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.context import CommerceAgentContext
from app.agents.prompts import SYSTEM_PROMPT, build_system_prompt
from app.api.webhooks import whatsapp
from app.exceptions.order import CheckoutChangedError, DemoCatalogDataError
from app.schemas.commerce import CommerceAgentResponse
from app.services import checkout_confirmation_service as confirmation_module
from app.services.checkout_confirmation_service import (
    ALREADY_HANDLED_REPLY,
    CANCELLED_REPLY,
    CHANGED_REPLY,
    EXPIRED_REPLY,
    INVALID_REPLY,
    STOCK_REPLY,
    UNAVAILABLE_REPLY,
    CheckoutConfirmationService,
)
from app.services.commerce_agent_service import CommerceAgentService
from app.services.incoming_message_service import IncomingMessageResult
from app.services.order_service import OrderService
from app.services.whatsapp_webhook_parser import IncomingWhatsAppMessage
from app.tools import checkout_tools
from app.utils.checkout_buttons import (
    CANCEL_TITLE,
    CONFIRM_TITLE,
    MAX_BODY_LENGTH,
    build_checkout_confirmation,
    build_confirmation_body,
    parse_checkout_button,
)
from tests.test_order_and_checkout_tools import ADDRESS, OneToolCallModel, make_preview

CUSTOMER_ID = uuid4()
CONVERSATION_ID = uuid4()


def make_checkout(items=1):
    return {
        "items": [
            {
                "variant_id": str(uuid4()),
                "product_name": f"Wrap Dress {index}",
                "variant_description": "Size: M, Color: Black",
                "quantity": 2,
                "unit_price": "10.00",
                "line_total": "20.00",
            }
            for index in range(items)
        ],
        "subtotal": f"{20 * items}.00",
        "shipping_fee": "7.00",
        "total": f"{20 * items + 7}.00",
        "shipping_address": {**ADDRESS, "address_line2": None, "postal_code": "1000"},
    }


# Button IDs and summary text


@pytest.mark.parametrize(
    "button_id, expected",
    [
        ("checkout_confirm:abc", ("confirm", "abc")),
        ("checkout_cancel:abc", ("cancel", "abc")),
        ("checkout_confirm:", None),
        ("checkout_pay:abc", None),
        ("product:abc", None),
        ("", None),
        (None, None),
    ],
)
def test_checkout_button_ids_are_parsed_strictly(button_id, expected):
    assert parse_checkout_button(button_id) == expected


def test_confirmation_message_shows_what_will_be_ordered():
    checkout = make_checkout()

    interactive = build_checkout_confirmation(checkout, "tok")
    body = interactive["body"]["text"]

    assert "- 2 x Wrap Dress 0 (Size: M, Color: Black): 20.00" in body
    assert "Livraison / Delivery: 7.00" in body and "Total: 27.00" in body
    assert "Sarah Ben Ali, +21612345678, 1 Rue de Carthage, Tunis, 1000, Tunisia" in body
    assert "Payment on delivery" in body and "valid for 30 minutes" in body
    assert "None" not in body
    assert [b["reply"] for b in interactive["action"]["buttons"]] == [
        {"id": "checkout_confirm:tok", "title": CONFIRM_TITLE},
        {"id": "checkout_cancel:tok", "title": CANCEL_TITLE},
    ]
    assert len(CONFIRM_TITLE) <= 20 and len(CANCEL_TITLE) <= 20


def test_long_carts_are_shortened_to_the_whatsapp_limit():
    body = build_confirmation_body(make_checkout(items=40))

    assert len(body) <= MAX_BODY_LENGTH
    assert "Total: 807.00" in body and "Tap Confirm" in body
    assert "..." in body


# Checkout tool artifact


def preview_message(orders_enabled, verified, monkeypatch):
    settings = SimpleNamespace(shipping_fee=Decimal("7.00"), orders_enabled=orders_enabled)
    monkeypatch.setattr(checkout_tools, "get_settings", lambda: settings)
    variant_id, preview = make_preview()
    preview.requires_price_verification = preview.requires_stock_verification = not verified
    service = MagicMock()
    service.preview_checkout.return_value = preview
    monkeypatch.setattr(checkout_tools, "OrderService", MagicMock(return_value=service))
    agent = create_agent(
        model=OneToolCallModel(call={"name": "preview_checkout", "args": ADDRESS}),
        tools=checkout_tools.create_checkout_tools(session_factory=MagicMock()),
        checkpointer=InMemorySaver(),
        context_schema=CommerceAgentContext,
    )
    result = agent.invoke(
        {"messages": [{"role": "user", "content": "checkout"}]},
        config={"configurable": {"thread_id": str(uuid4())}},
        context={"customer_id": CUSTOMER_ID},
    )
    return variant_id, next(m for m in result["messages"] if isinstance(m, ToolMessage))


def test_confirmable_preview_carries_the_snapshot_outside_the_model_text(monkeypatch):
    variant_id, message = preview_message(orders_enabled=True, verified=True, monkeypatch=monkeypatch)

    assert message.artifact["items"][0]["variant_id"] == str(variant_id)
    assert message.artifact["total"] == "180.78"
    assert str(variant_id) not in message.content
    assert json.loads(message.content)["notice"] == checkout_tools.CONFIRMATION_NOTICE


@pytest.mark.parametrize("orders_enabled, verified", [(False, True), (True, False), (False, False)])
def test_no_snapshot_unless_ordering_is_on_and_data_is_verified(monkeypatch, orders_enabled, verified):
    _, message = preview_message(orders_enabled, verified, monkeypatch)

    assert message.artifact is None
    assert json.loads(message.content)["notice"] == checkout_tools.NO_ORDER_PLACED_NOTICE


def test_only_the_last_preview_of_the_turn_is_used():
    snapshot = make_checkout()
    tool = lambda artifact: ToolMessage(  # noqa: E731
        content="{}", name="preview_checkout", tool_call_id="1", artifact=artifact
    )

    assert CommerceAgentService._extract_checkout([tool(snapshot)]) == snapshot
    assert CommerceAgentService._extract_checkout([tool(snapshot), tool(None)]) is None
    assert CommerceAgentService._extract_checkout([AIMessage(content="hi")]) is None


def test_agent_response_includes_the_checkout_snapshot():
    snapshot = make_checkout()
    agent = MagicMock()
    agent.get_state.return_value.values = {"messages": ["earlier"]}
    agent.invoke.return_value = {
        "messages": [
            HumanMessage(content="old"),
            ToolMessage(content="{}", name="preview_checkout", tool_call_id="0", artifact=make_checkout()),
            HumanMessage(content="checkout"),
            ToolMessage(content="{}", name="preview_checkout", tool_call_id="1", artifact=snapshot),
            AIMessage(content="Here is your summary."),
        ]
    }

    response = CommerceAgentService(agent).generate_response(CUSTOMER_ID, CONVERSATION_ID, "checkout")

    assert response.checkout == snapshot


# Prompt


def test_prompt_depends_on_the_orders_flag():
    enabled = build_system_prompt(orders_enabled=True)

    assert SYSTEM_PROMPT == build_system_prompt(orders_enabled=False)
    assert "placing orders is not available in this chat yet" in SYSTEM_PROMPT
    assert "tap Confirm to place the order" in enabled
    assert "You cannot place orders" in enabled
    assert "placing orders is not available" not in enabled


# Order service snapshot check


def service_with_cart(price="10.00", quantity=2):
    service = OrderService(MagicMock())
    service.cart_repository = MagicMock()
    service.order_repository = MagicMock()
    variant = SimpleNamespace(
        id=uuid4(), is_active=True, product=SimpleNamespace(name="Dress", status="active"),
        sku="D-1", size="M", color=None, price=Decimal(price),
        price_is_demo=False, stock_is_demo=False, stock_quantity=5,
    )
    cart = SimpleNamespace(
        items=[SimpleNamespace(variant_id=variant.id, variant=variant, quantity=quantity)],
        status="active",
    )
    service.cart_repository.get_active_cart_for_customer.return_value = cart
    service.order_repository.create.side_effect = lambda order: setattr(order, "id", uuid4())
    return service, cart, variant


def create(service, items, total):
    return service.create_order_from_cart(
        CUSTOMER_ID, ADDRESS, Decimal("7.00"), confirmed=True,
        expected_items=items, expected_total=Decimal(total),
    )


def test_order_matching_the_snapshot_is_created():
    service, cart, variant = service_with_cart()

    create(service, [(variant.id, 2, Decimal("10.00"))], "27.00")

    assert cart.status == "converted"
    service.db.commit.assert_called_once()


@pytest.mark.parametrize(
    "price, quantity, total",
    [("12.00", 2, "27.00"), ("10.00", 3, "27.00"), ("10.00", 2, "30.00")],
)
def test_order_differing_from_the_snapshot_is_refused(price, quantity, total):
    service, cart, variant = service_with_cart(price=price, quantity=quantity)

    with pytest.raises(CheckoutChangedError):
        create(service, [(variant.id, 2, Decimal("10.00"))], total)

    assert cart.status == "active" and variant.stock_quantity == 5
    service.db.commit.assert_not_called()
    service.db.rollback.assert_called_once()


# Confirmation service decisions


def make_confirmation(**metadata):
    return SimpleNamespace(
        external_message_id="wamid.summary",
        message_metadata={
            "kind": "checkout_confirmation",
            "token": "tok",
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(),
            "checkout": make_checkout(),
            **metadata,
        },
    )


def run_confirmation(confirmation, action="confirm", context="wamid.summary", orders_enabled=True,
                     order_service=None, monkeypatch=None):
    settings = SimpleNamespace(orders_enabled=orders_enabled, shipping_fee=Decimal("7.00"))
    service = CheckoutConfirmationService(MagicMock(), settings)
    service.message_repository = MagicMock()
    service.message_repository.get_checkout_confirmation.return_value = confirmation
    order_service = order_service or MagicMock()
    if monkeypatch:
        monkeypatch.setattr(confirmation_module, "OrderService", MagicMock(return_value=order_service))
    reply = service.handle(CUSTOMER_ID, CONVERSATION_ID, action, "tok", context)
    return reply, service, order_service


@pytest.mark.parametrize(
    "confirmation, context",
    [(None, "wamid.summary"), (make_confirmation(), "wamid.other"), (make_confirmation(), None)],
)
def test_unknown_token_or_wrong_message_is_rejected(confirmation, context, monkeypatch):
    reply, service, order_service = run_confirmation(confirmation, context=context, monkeypatch=monkeypatch)

    assert reply == INVALID_REPLY
    order_service.create_order_from_cart.assert_not_called()
    service.db.commit.assert_not_called()


def test_used_summary_is_not_ordered_again(monkeypatch):
    placed = make_confirmation(outcome="order_placed", order_number="ORD-1")
    cancelled = make_confirmation(outcome="cancelled")

    assert "ORD-1" in run_confirmation(placed, monkeypatch=monkeypatch)[0]
    assert run_confirmation(cancelled, monkeypatch=monkeypatch)[0] == ALREADY_HANDLED_REPLY


def test_cancel_records_the_outcome_and_creates_nothing(monkeypatch):
    confirmation = make_confirmation()

    reply, service, order_service = run_confirmation(confirmation, action="cancel", monkeypatch=monkeypatch)

    assert reply == CANCELLED_REPLY
    assert confirmation.message_metadata["outcome"] == "cancelled"
    service.db.commit.assert_called_once()
    order_service.create_order_from_cart.assert_not_called()


def test_disabled_ordering_and_expired_summaries_create_nothing(monkeypatch):
    expired = make_confirmation(expires_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())

    assert run_confirmation(make_confirmation(), orders_enabled=False, monkeypatch=monkeypatch)[0] == UNAVAILABLE_REPLY
    reply, _, order_service = run_confirmation(expired, monkeypatch=monkeypatch)
    assert reply == EXPIRED_REPLY
    order_service.create_order_from_cart.assert_not_called()


def test_confirm_orders_exactly_the_snapshot(monkeypatch):
    confirmation = make_confirmation()
    checkout = confirmation.message_metadata["checkout"]
    order_service = MagicMock()
    order_service.create_order_from_cart.return_value = SimpleNamespace(
        order_number="ORD-ABC", total=Decimal("27.00")
    )

    reply, service, _ = run_confirmation(confirmation, order_service=order_service, monkeypatch=monkeypatch)

    args, kwargs = order_service.create_order_from_cart.call_args
    assert args[0] == CUSTOMER_ID and args[1] == checkout["shipping_address"]
    assert kwargs["confirmed"] is True
    assert kwargs["expected_total"] == Decimal("27.00")
    assert [(str(v), q, p) for v, q, p in kwargs["expected_items"]] == [
        (checkout["items"][0]["variant_id"], 2, Decimal("10.00"))
    ]
    assert "ORD-ABC" in reply and "27.00" in reply
    assert confirmation.message_metadata["order_number"] == "ORD-ABC"


@pytest.mark.parametrize(
    "error, expected",
    [(CheckoutChangedError("x"), CHANGED_REPLY), (DemoCatalogDataError("x"), STOCK_REPLY)],
)
def test_refused_orders_get_a_fixed_reply(error, expected, monkeypatch):
    order_service = MagicMock()
    order_service.create_order_from_cart.side_effect = error

    reply, _, _ = run_confirmation(make_confirmation(), order_service=order_service, monkeypatch=monkeypatch)

    assert reply == expected


# Webhook routing


def make_result():
    return IncomingMessageResult(
        customer_id=CUSTOMER_ID, conversation_id=CONVERSATION_ID, message_id=uuid4(), is_duplicate=False
    )


def tap(payload="checkout_confirm:tok"):
    return IncomingWhatsAppMessage(
        message_id="wamid.tap", sender_whatsapp_id="216", text=CONFIRM_TITLE,
        button_payload=payload, context_message_id="wamid.summary",
    )


def test_checkout_tap_is_answered_without_the_agent(monkeypatch):
    handler = MagicMock(return_value="Order confirmed.")
    monkeypatch.setattr(whatsapp, "handle_checkout_reply", handler)
    outgoing = MagicMock(send_and_save=AsyncMock())

    sent = asyncio.run(whatsapp.answer_checkout_reply(
        settings="settings", outgoing_service=outgoing, message=tap(),
        result=make_result(), checkout_button=("confirm", "tok"),
    ))

    assert sent is True
    handler.assert_called_once_with("settings", CUSTOMER_ID, CONVERSATION_ID, "confirm", "tok", "wamid.summary")
    outgoing.send_and_save.assert_awaited_once_with(
        conversation_id=CONVERSATION_ID, recipient="216", message_text="Order confirmed."
    )


def test_checkout_tap_failure_gets_the_fallback(monkeypatch):
    monkeypatch.setattr(whatsapp, "handle_checkout_reply", MagicMock(side_effect=RuntimeError()))
    outgoing = MagicMock(send_and_save=AsyncMock())

    asyncio.run(whatsapp.answer_checkout_reply(
        settings=None, outgoing_service=outgoing, message=tap(),
        result=make_result(), checkout_button=("confirm", "tok"),
    ))

    assert outgoing.send_and_save.await_args.kwargs["message_text"] == whatsapp.FALLBACK_REPLY


def agent_with(checkout):
    agent_service = MagicMock()
    agent_service.generate_response.return_value = CommerceAgentResponse(
        text="Here is your summary.", products=[], checkout=checkout
    )
    return agent_service


def test_confirmable_preview_is_followed_by_the_buttons():
    checkout = make_checkout()
    outgoing = MagicMock(send_and_save=AsyncMock(), send_checkout_confirmation_and_save=AsyncMock())
    message = tap(payload=None)

    assert asyncio.run(whatsapp.respond_to_message(agent_with(checkout), outgoing, message, make_result()))

    outgoing.send_checkout_confirmation_and_save.assert_awaited_once_with(
        conversation_id=CONVERSATION_ID, recipient="216", checkout=checkout
    )


def test_no_buttons_without_a_snapshot():
    outgoing = MagicMock(send_and_save=AsyncMock(), send_checkout_confirmation_and_save=AsyncMock())

    asyncio.run(whatsapp.respond_to_message(agent_with(None), outgoing, tap(payload=None), make_result()))

    outgoing.send_checkout_confirmation_and_save.assert_not_awaited()


def test_buttons_that_cannot_be_sent_are_reported_to_the_customer():
    outgoing = MagicMock(
        send_and_save=AsyncMock(),
        send_checkout_confirmation_and_save=AsyncMock(side_effect=httpx.ConnectError("down")),
    )

    asyncio.run(whatsapp.respond_to_message(agent_with(make_checkout()), outgoing, tap(payload=None), make_result()))

    assert outgoing.send_and_save.await_args.kwargs["message_text"] == whatsapp.CONFIRMATION_NOT_SENT_REPLY


def test_signed_confirm_tap_reaches_the_backend_and_not_the_agent():
    from tests.test_whatsapp_webhook_endpoint import (
        create_test_client,
        make_payload,
        patched_webhook,
        post_text_message,
    )

    payload = make_payload()
    payload["entry"][0]["changes"][0]["value"]["messages"] = [
        {
            "context": {"from": "15550001111", "id": "wamid.summary"},
            "id": "wamid.tap",
            "from": "21612345678",
            "type": "interactive",
            "interactive": {
                "type": "button_reply",
                "button_reply": {"id": "checkout_confirm:tok", "title": CONFIRM_TITLE},
            },
        }
    ]
    result = make_result()
    stack, process, generate, send = patched_webhook([result])

    with stack, patch_handler("Order confirmed.") as handler:
        response = post_text_message(create_test_client(), payload)

    assert response.json()["replies_sent"] == 1
    assert process.call_args.args[0].button_payload == "checkout_confirm:tok"
    handler.assert_called_once()
    assert handler.call_args.args[1:] == (CUSTOMER_ID, CONVERSATION_ID, "confirm", "tok", "wamid.summary")
    generate.assert_not_called()
    assert send.await_args.kwargs["message_text"] == "Order confirmed."


def patch_handler(reply):
    from unittest.mock import patch

    return patch.object(whatsapp, "handle_checkout_reply", MagicMock(return_value=reply))
