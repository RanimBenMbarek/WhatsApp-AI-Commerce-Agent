from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from app.agents.prompts import format_product_context
from app.schemas.commerce import ContextProduct, ProductContext
from app.services.incoming_message_service import IncomingMessageService
from app.services.whatsapp_webhook_parser import IncomingWhatsAppMessage

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
FIRST_ID = uuid4()
SECOND_ID = uuid4()
THIRD_ID = uuid4()


def product(product_id, name):
    return SimpleNamespace(id=product_id, name=name)


@pytest.fixture
def repositories():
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
        messages.return_value.get_latest_inbound_interactive.return_value = None

        display = SimpleNamespace(
            id=uuid4(),
            created_at=NOW,
            message_metadata={
                "product_ids": [str(FIRST_ID), str(SECOND_ID), str(THIRD_ID)]
            },
        )
        messages.return_value.get_latest_product_display.return_value = display
        messages.return_value.get_product_display.return_value = None
        products.return_value.get_active_by_ids.return_value = [
            product(THIRD_ID, "Third Dress"),
            product(FIRST_ID, "First Dress"),
            product(SECOND_ID, "Wrap Dress"),
        ]

        yield SimpleNamespace(
            service=IncomingMessageService(MagicMock()),
            messages=messages.return_value,
            products=products.return_value,
            display=display,
        )


def process_text(repositories, context_message_id=None):
    return repositories.service.process(
        IncomingWhatsAppMessage(
            message_id="wamid.text123",
            sender_whatsapp_id="21612345678",
            text="Does it come in size M?",
            context_message_id=context_message_id,
        )
    )


def selection_on(display_id, product_id, created_at=NOW + timedelta(minutes=1)):
    return SimpleNamespace(
        created_at=created_at,
        message_metadata={
            "kind": "product_selection",
            "carousel_message_id": str(display_id),
            "context_message_id": "wamid.selected-carousel",
            "product_id": str(product_id),
        },
    )


def older_display(product_ids):
    return SimpleNamespace(
        id=uuid4(),
        created_at=NOW - timedelta(hours=1),
        message_metadata={"product_ids": [str(product_id) for product_id in product_ids]},
    )


def test_context_lists_shown_products_in_display_order(repositories):
    context = process_text(repositories).product_context

    assert context == ProductContext(
        shown_products=(
            ContextProduct(1, FIRST_ID, "First Dress"),
            ContextProduct(2, SECOND_ID, "Wrap Dress"),
            ContextProduct(3, THIRD_ID, "Third Dress"),
        ),
        selected_product=None,
    )


def test_context_includes_selection_from_latest_display(repositories):
    repositories.messages.get_latest_inbound_interactive.return_value = selection_on(
        repositories.display.id, SECOND_ID
    )

    context = process_text(repositories).product_context

    assert context.selected_product == ContextProduct(2, SECOND_ID, "Wrap Dress")
    repositories.messages.get_latest_inbound_interactive.assert_called_once_with(
        conversation_id=repositories.service.conversation_repository
        .get_open_for_customer.return_value.id,
        kind="product_selection",
    )


def test_selection_made_before_latest_display_is_ignored(repositories):
    repositories.messages.get_latest_inbound_interactive.return_value = selection_on(
        uuid4(), SECOND_ID, created_at=NOW - timedelta(minutes=5)
    )

    context = process_text(repositories).product_context

    assert context.selected_product is None
    repositories.messages.get_product_display.assert_not_called()


def test_later_selection_from_older_carousel_keeps_that_carousel_in_focus(repositories):
    older = older_display([THIRD_ID, FIRST_ID])
    repositories.messages.get_product_display.return_value = older
    repositories.messages.get_latest_inbound_interactive.return_value = selection_on(
        older.id, FIRST_ID
    )

    context = process_text(repositories).product_context

    repositories.messages.get_product_display.assert_called_once_with(
        conversation_id=repositories.service.conversation_repository
        .get_open_for_customer.return_value.id,
        external_message_id="wamid.selected-carousel",
    )
    assert [product.position for product in context.shown_products] == [1, 2]
    assert context.selected_product == ContextProduct(2, FIRST_ID, "First Dress")


def test_swipe_reply_puts_the_replied_display_in_focus(repositories):
    older = older_display([THIRD_ID])
    repositories.messages.get_product_display.return_value = older

    result = process_text(repositories, context_message_id="wamid.older-carousel")

    repositories.messages.get_product_display.assert_called_once_with(
        conversation_id=result.conversation_id,
        external_message_id="wamid.older-carousel",
    )
    assert result.product_context.shown_products == (
        ContextProduct(1, THIRD_ID, "Third Dress"),
    )
    assert repositories.messages.add_inbound_if_new.call_args.kwargs["metadata"] == {
        "contact_name": None,
        "context_message_id": "wamid.older-carousel",
    }


def test_reply_to_a_message_without_products_uses_latest_display(repositories):
    context = process_text(
        repositories, context_message_id="wamid.plain-text"
    ).product_context

    assert [product.product_id for product in context.shown_products] == [
        FIRST_ID,
        SECOND_ID,
        THIRD_ID,
    ]


def test_inactive_product_is_dropped_but_positions_are_kept(repositories):
    repositories.products.get_active_by_ids.return_value = [
        product(FIRST_ID, "First Dress"),
        product(THIRD_ID, "Third Dress"),
    ]
    repositories.messages.get_latest_inbound_interactive.return_value = selection_on(
        repositories.display.id, SECOND_ID
    )

    context = process_text(repositories).product_context

    assert context.shown_products == (
        ContextProduct(1, FIRST_ID, "First Dress"),
        ContextProduct(3, THIRD_ID, "Third Dress"),
    )
    assert context.selected_product is None


def test_no_context_without_a_product_display(repositories):
    repositories.messages.get_latest_product_display.return_value = None

    assert process_text(repositories).product_context is None
    repositories.products.get_active_by_ids.assert_not_called()


def test_duplicate_message_does_not_load_context(repositories):
    repositories.messages.add_inbound_if_new.return_value = None

    result = process_text(repositories)

    assert result.is_duplicate is True
    assert result.product_context is None
    repositories.messages.get_latest_product_display.assert_not_called()


def test_format_product_context_with_selection():
    context = ProductContext(
        shown_products=(
            ContextProduct(1, FIRST_ID, "First Dress"),
            ContextProduct(2, SECOND_ID, "Wrap Dress"),
        ),
        selected_product=ContextProduct(2, SECOND_ID, "Wrap Dress"),
    )

    assert format_product_context(context) == "\n".join(
        [
            "",
            "## Current product context",
            "",
            "Products the customer is looking at, in display order:",
            f"1. First Dress (product_id: {FIRST_ID})",
            f"2. Wrap Dress (product_id: {SECOND_ID})",
            "",
            f"Selected product: Wrap Dress (product_id: {SECOND_ID})",
        ]
    )


def test_format_product_context_without_selection():
    context = ProductContext(
        shown_products=(ContextProduct(1, FIRST_ID, "First Dress"),),
    )

    assert format_product_context(context).endswith("Selected product: none")


@pytest.mark.parametrize("context", [None, ProductContext(shown_products=())])
def test_format_product_context_is_empty_without_products(context):
    assert format_product_context(context) == ""
