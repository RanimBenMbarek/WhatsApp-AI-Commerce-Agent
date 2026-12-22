from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from app.api.webhooks.whatsapp import (
    PRODUCT_SELECTION_FAILED_INPUT,
    build_agent_input,
)
from app.services.incoming_message_service import (
    IncomingMessageResult,
    IncomingMessageService,
    ProductSelection,
)
from app.services.whatsapp_webhook_parser import IncomingWhatsAppMessage

SELECTED_ID = uuid4()
OTHER_ID = uuid4()


@pytest.fixture
def service():
    with (
        patch("app.services.incoming_message_service.CustomerRepository") as customers,
        patch("app.services.incoming_message_service.ConversationRepository") as conversations,
        patch("app.services.incoming_message_service.MessageRepository") as messages,
        patch("app.services.incoming_message_service.ProductRepository") as products,
    ):
        customers.return_value.get_or_create.return_value = SimpleNamespace(id=uuid4())
        conversations.return_value.get_open_for_customer.return_value = SimpleNamespace(
            id=uuid4()
        )
        messages.return_value.add_inbound_if_new.return_value = uuid4()

        carousel = SimpleNamespace(
            id=uuid4(),
            message_metadata={
                "kind": "product_carousel",
                "product_ids": [str(OTHER_ID), str(SELECTED_ID)],
            },
        )
        messages.return_value.get_product_display.return_value = carousel
        messages.return_value.get_latest_product_display.return_value = None
        products.return_value.get_variants_by_conditions.return_value = (
            SimpleNamespace(id=SELECTED_ID, name="Wrap Dress"),
            [],
        )

        yield SimpleNamespace(
            service=IncomingMessageService(MagicMock()),
            conversations=conversations.return_value,
            messages=messages.return_value,
            products=products.return_value,
            carousel=carousel,
        )


def make_tap(
    payload: str = f"product:{SELECTED_ID}",
    context_message_id: str | None = "wamid.carousel123",
) -> IncomingWhatsAppMessage:
    return IncomingWhatsAppMessage(
        message_id="wamid.tap123",
        sender_whatsapp_id="21612345678",
        text="Select",
        contact_name="Sarah",
        button_payload=payload,
        context_message_id=context_message_id,
    )


def saved_message(fixture) -> dict:
    return fixture.messages.add_inbound_if_new.call_args.kwargs


def test_valid_tap_is_stored_as_product_selection(service):
    result = service.service.process(make_tap())

    assert result.product_selection == ProductSelection(
        product_id=SELECTED_ID,
        product_name="Wrap Dress",
        carousel_message_id=service.carousel.id,
        card_index=1,
    )

    conversation_id = service.conversations.get_open_for_customer.return_value.id
    service.messages.get_product_display.assert_called_once_with(
        conversation_id=conversation_id,
        external_message_id="wamid.carousel123",
    )
    service.products.get_variants_by_conditions.assert_called_once_with(
        product_id=SELECTED_ID,
    )

    saved = saved_message(service)
    assert saved["message_type"] == "interactive"
    assert saved["content"] == "Select"
    assert saved["metadata"] == {
        "contact_name": "Sarah",
        "button_payload": f"product:{SELECTED_ID}",
        "context_message_id": "wamid.carousel123",
        "product_id": str(SELECTED_ID),
        "carousel_message_id": str(service.carousel.id),
        "card_index": 1,
        "kind": "product_selection",
    }


def test_tap_on_carousel_from_another_conversation_is_rejected(service):
    service.messages.get_product_display.return_value = None

    result = service.service.process(make_tap())

    assert result.product_selection is None
    assert saved_message(service)["metadata"]["kind"] == "rejected_product_selection"
    service.products.get_variants_by_conditions.assert_not_called()


def test_tap_on_message_that_is_not_a_carousel_is_rejected(service):
    service.carousel.message_metadata = {"product_ids": [str(SELECTED_ID)]}

    result = service.service.process(make_tap())

    assert result.product_selection is None
    service.products.get_variants_by_conditions.assert_not_called()


def test_product_not_in_tapped_carousel_is_rejected(service):
    result = service.service.process(make_tap(payload=f"product:{uuid4()}"))

    assert result.product_selection is None
    assert saved_message(service)["metadata"]["kind"] == "rejected_product_selection"
    service.products.get_variants_by_conditions.assert_not_called()


def test_inactive_product_is_rejected(service):
    service.products.get_variants_by_conditions.return_value = (None, [])

    result = service.service.process(make_tap())

    assert result.product_selection is None
    assert saved_message(service)["metadata"]["kind"] == "rejected_product_selection"


@pytest.mark.parametrize(
    "tap",
    [
        make_tap(context_message_id=None),
        make_tap(payload="product:not-a-uuid"),
        make_tap(payload=str(SELECTED_ID)),
    ],
    ids=["missing-context", "malformed-uuid", "missing-prefix"],
)
def test_unverifiable_tap_is_rejected_without_lookup(service, tap):
    result = service.service.process(tap)

    assert result.product_selection is None
    assert saved_message(service)["metadata"]["kind"] == "rejected_product_selection"
    service.messages.get_product_display.assert_not_called()


def test_text_message_is_stored_unchanged(service):
    message = IncomingWhatsAppMessage(
        message_id="wamid.text123",
        sender_whatsapp_id="21612345678",
        text="Hello",
        contact_name="Sarah",
    )

    result = service.service.process(message)

    assert result.product_selection is None
    assert saved_message(service)["message_type"] == "text"
    assert saved_message(service)["metadata"] == {"contact_name": "Sarah"}
    service.messages.get_product_display.assert_not_called()


def make_result(selection: ProductSelection | None = None) -> IncomingMessageResult:
    return IncomingMessageResult(
        customer_id=uuid4(),
        conversation_id=uuid4(),
        message_id=uuid4(),
        is_duplicate=False,
        product_selection=selection,
    )


def test_agent_input_for_text_is_the_text():
    message = IncomingWhatsAppMessage(
        message_id="wamid.1",
        sender_whatsapp_id="21612345678",
        text="Show me black dresses",
    )

    assert build_agent_input(message, make_result()) == "Show me black dresses"


def test_agent_input_for_selection_contains_verified_product():
    selection = ProductSelection(
        product_id=SELECTED_ID,
        product_name="Wrap Dress",
        carousel_message_id=uuid4(),
        card_index=1,
    )

    agent_input = build_agent_input(make_tap(), make_result(selection))

    assert agent_input == (
        f"[Product selected from carousel] Wrap Dress (product_id: {SELECTED_ID})"
    )


def test_agent_input_for_rejected_selection_does_not_leak_payload():
    agent_input = build_agent_input(
        make_tap(payload=f"product:{OTHER_ID}"),
        make_result(),
    )

    assert agent_input == PRODUCT_SELECTION_FAILED_INPUT
    assert str(OTHER_ID) not in agent_input
