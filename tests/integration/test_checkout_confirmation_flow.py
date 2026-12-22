"""Confirm and Cancel taps against the real database.

Opt-in: RUN_DB_INTEGRATION_TESTS=1. Everything runs inside one outer
transaction that is always rolled back, so no order, cart, or message is
kept.
"""

import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import engine
from app.models import Customer
from app.models.order import Order
from app.models.product_variant import ProductVariant
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.services.cart_service import CartService
from app.services.checkout_confirmation_service import (
    ALREADY_HANDLED_REPLY,
    CANCELLED_REPLY,
    CHANGED_REPLY,
    EXPIRED_REPLY,
    INVALID_REPLY,
    UNAVAILABLE_REPLY,
    CheckoutConfirmationService,
)
from app.services.order_service import OrderService
from app.utils.checkout_buttons import CHECKOUT_CONFIRMATION_KIND

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_INTEGRATION_TESTS") != "1",
    reason="Database integration tests are disabled.",
)

ADDRESS = {
    "full_name": "Confirmation Test",
    "phone": "+21600000000",
    "address_line1": "1 Test Street",
    "city": "Tunis",
    "country": "Tunisia",
}
FEE = Decimal("7.00")
ENABLED = SimpleNamespace(orders_enabled=True, shipping_fee=FEE)


@pytest.fixture
def factory():
    if get_settings().environment.lower() != "development":
        pytest.fail("Database integration tests only run in development.")

    connection = engine.connect()
    outer = connection.begin()

    yield lambda: Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        autoflush=False,
        expire_on_commit=False,
    )

    outer.rollback()
    connection.close()

    with Session(engine) as db:
        assert db.execute(text("select count(*) from orders")).scalar() == 0
        assert db.execute(
            text("select count(*) from customers where whatsapp_id like 'confirm-%'")
        ).scalar() == 0


def make_summary(factory, expires_in=timedelta(minutes=30)):
    """A verified cart of 3 units (stock 5) and its sent summary."""

    with factory() as db:
        variant = db.scalars(
            select(ProductVariant).where(ProductVariant.is_active).order_by(ProductVariant.sku).limit(1)
        ).one()
        variant.price_is_demo = variant.stock_is_demo = False
        variant.stock_quantity = 5
        customer = Customer(whatsapp_id=f"confirm-{uuid4().hex[:8]}")
        db.add(customer)
        db.flush()
        conversation = ConversationRepository(db).create(customer_id=customer.id)
        db.commit()
        ids = SimpleNamespace(variant=variant.id, customer=customer.id, conversation=conversation.id)

    with factory() as db:
        CartService(db).add_item(ids.customer, ids.variant, 3)

    with factory() as db:
        checkout = OrderService(db).preview_checkout(ids.customer, ADDRESS, FEE).model_dump(mode="json")
        ids.token = uuid4().hex
        ids.external_id = f"wamid.{ids.token}"
        MessageRepository(db).add_outbound_if_new(
            conversation_id=ids.conversation,
            external_message_id=ids.external_id,
            content="summary",
            message_type="interactive",
            metadata={
                "kind": CHECKOUT_CONFIRMATION_KIND,
                "token": ids.token,
                "expires_at": (datetime.now(timezone.utc) + expires_in).isoformat(),
                "checkout": checkout,
            },
        )
        db.commit()

    return ids


def tap(factory, ids, action="confirm", settings=ENABLED, conversation=None, context=None):
    with factory() as db:
        return CheckoutConfirmationService(db, settings).handle(
            ids.customer,
            conversation or ids.conversation,
            action,
            ids.token,
            context or ids.external_id,
        )


def state(factory, ids):
    with factory() as db:
        orders = db.scalars(select(Order).where(Order.customer_id == ids.customer)).all()
        stock = db.get(ProductVariant, ids.variant, populate_existing=True).stock_quantity
        cart = CartService(db).cart_repository.get_active_cart_for_customer(ids.customer)
        return SimpleNamespace(
            orders=orders,
            stock=stock,
            cart_quantities=[item.quantity for item in cart.items] if cart else None,
        )


def test_confirm_places_one_order_even_when_tapped_twice(factory):
    ids = make_summary(factory)

    first = tap(factory, ids)
    second = tap(factory, ids)

    after = state(factory, ids)
    assert len(after.orders) == 1
    order_number = after.orders[0].order_number
    assert order_number in first and "Order confirmed" in first
    assert order_number in second and "already been placed" in second
    assert after.orders[0].total == after.orders[0].subtotal + FEE
    assert after.stock == 2
    assert after.cart_quantities is None


def test_cancel_keeps_the_cart_and_disables_the_summary(factory):
    ids = make_summary(factory)

    assert tap(factory, ids, action="cancel") == CANCELLED_REPLY
    assert tap(factory, ids) == ALREADY_HANDLED_REPLY

    after = state(factory, ids)
    assert after.orders == [] and after.stock == 5 and after.cart_quantities == [3]


def test_changed_cart_is_not_ordered(factory):
    ids = make_summary(factory)
    with factory() as db:
        CartService(db).add_item(ids.customer, ids.variant, 1)

    assert tap(factory, ids) == CHANGED_REPLY

    after = state(factory, ids)
    assert after.orders == [] and after.stock == 5 and after.cart_quantities == [4]
    with factory() as db:
        confirmation = MessageRepository(db).get_checkout_confirmation(ids.conversation, ids.token)
        assert "outcome" not in confirmation.message_metadata


@pytest.mark.parametrize(
    "kwargs, reply",
    [
        ({"settings": SimpleNamespace(orders_enabled=False, shipping_fee=FEE)}, UNAVAILABLE_REPLY),
        ({"conversation": uuid4()}, INVALID_REPLY),
        ({"context": "wamid.someone-else"}, INVALID_REPLY),
    ],
)
def test_refused_taps_change_nothing(factory, kwargs, reply):
    ids = make_summary(factory)

    assert tap(factory, ids, **kwargs) == reply

    after = state(factory, ids)
    assert after.orders == [] and after.stock == 5 and after.cart_quantities == [3]


def test_expired_summary_is_not_ordered(factory):
    ids = make_summary(factory, expires_in=timedelta(seconds=-1))

    assert tap(factory, ids) == EXPIRED_REPLY
    with factory() as db:
        assert db.scalar(
            select(func.count()).select_from(Order).where(Order.customer_id == ids.customer)
        ) == 0


def test_tap_is_stored_as_a_checkout_reply(factory):
    from app.models import Message
    from app.services.incoming_message_service import IncomingMessageService
    from app.services.whatsapp_webhook_parser import IncomingWhatsAppMessage

    tap_message = IncomingWhatsAppMessage(
        message_id=f"wamid.tap-{uuid4().hex}",
        sender_whatsapp_id=f"confirm-{uuid4().hex[:8]}",
        text="Confirmer / Confirm",
        button_payload="checkout_confirm:tok",
        context_message_id="wamid.summary",
    )

    with factory() as db:
        result = IncomingMessageService(db).process(tap_message)

    with factory() as db:
        stored = db.get(Message, result.message_id)
        assert stored.message_type == "interactive"
        assert stored.message_metadata["kind"] == "checkout_reply"
        assert stored.message_metadata["action"] == "confirm"
        assert result.product_selection is None and result.history == ()
