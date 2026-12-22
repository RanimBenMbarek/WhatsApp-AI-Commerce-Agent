import os
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models import Conversation, Customer, Message
from app.repositories.message_repository import MessageRepository
from app.repositories.product_repository import ProductRepository
from app.services.incoming_message_service import IncomingMessageService
from app.services.whatsapp_webhook_parser import IncomingWhatsAppMessage


@pytest.fixture
def integration_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS") != "1":
        pytest.skip("Database integration tests are disabled.")

    if get_settings().environment.lower() != "development":
        pytest.fail(
            "Database integration tests are only allowed "
            "in the development environment."
        )

    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()


def delete_test_customers(db, whatsapp_ids: list[str]) -> None:
    db.rollback()

    customer_ids = db.scalars(
        select(Customer.id).where(Customer.whatsapp_id.in_(whatsapp_ids))
    ).all()

    if not customer_ids:
        return

    conversation_ids = db.scalars(
        select(Conversation.id).where(Conversation.customer_id.in_(customer_ids))
    ).all()

    db.execute(delete(Message).where(Message.conversation_id.in_(conversation_ids)))
    db.execute(delete(Conversation).where(Conversation.id.in_(conversation_ids)))
    db.execute(delete(Customer).where(Customer.id.in_(customer_ids)))
    db.commit()


def make_message(sender: str, **fields) -> IncomingWhatsAppMessage:
    return IncomingWhatsAppMessage(
        message_id=f"wamid.test.{uuid4().hex}",
        sender_whatsapp_id=sender,
        contact_name="Test Customer",
        **{"text": "Hello", **fields},
    )


def test_tap_resolves_to_product_from_same_conversation_carousel(integration_db):
    db = integration_db
    unique_id = uuid4().hex
    customer_wa_id = f"test-{unique_id}"
    other_customer_wa_id = f"test-other-{unique_id}"
    carousel_wamid = f"wamid.test.carousel.{unique_id}"

    products = ProductRepository(db).search_active_products(limit=2)
    if len(products) < 2:
        pytest.skip("At least two active products are required.")

    product_ids = [str(product.id) for product in products]
    db.rollback()

    try:
        service = IncomingMessageService(db)
        conversation_id = service.process(
            make_message(customer_wa_id)
        ).conversation_id

        MessageRepository(db).add_outbound_if_new(
            conversation_id=conversation_id,
            external_message_id=carousel_wamid,
            content="Here are some products!",
            metadata={"kind": "product_carousel", "product_ids": product_ids},
            message_type="interactive",
        )
        db.commit()

        tap = make_message(
            customer_wa_id,
            text="Select",
            button_payload=f"product:{product_ids[1]}",
            context_message_id=carousel_wamid,
        )
        result = service.process(tap)

        assert result.conversation_id == conversation_id
        assert result.product_selection is not None
        assert str(result.product_selection.product_id) == product_ids[1]
        assert result.product_selection.card_index == 1

        stored_tap = db.scalar(
            select(Message).where(Message.external_message_id == tap.message_id)
        )
        assert stored_tap.message_type == "interactive"
        assert stored_tap.message_metadata["kind"] == "product_selection"
        assert stored_tap.message_metadata["product_id"] == product_ids[1]
        assert stored_tap.message_metadata["carousel_message_id"] == str(
            result.product_selection.carousel_message_id
        )

        foreign_tap = make_message(
            other_customer_wa_id,
            text="Select",
            button_payload=f"product:{product_ids[1]}",
            context_message_id=carousel_wamid,
        )
        foreign_result = service.process(foreign_tap)

        assert foreign_result.conversation_id != conversation_id
        assert foreign_result.product_selection is None

        stored_foreign_tap = db.scalar(
            select(Message).where(
                Message.external_message_id == foreign_tap.message_id
            )
        )
        assert stored_foreign_tap.message_type == "interactive"
        assert (
            stored_foreign_tap.message_metadata["kind"]
            == "rejected_product_selection"
        )

    finally:
        delete_test_customers(db, [customer_wa_id, other_customer_wa_id])


def test_follow_up_context_comes_from_database(integration_db):
    db = integration_db
    unique_id = uuid4().hex
    customer_wa_id = f"test-{unique_id}"
    carousel_wamid = f"wamid.test.carousel.{unique_id}"

    products = ProductRepository(db).search_active_products(limit=3)
    if len(products) < 3:
        pytest.skip("At least three active products are required.")

    product_ids = [str(product.id) for product in products]
    product_names = [product.name for product in products]
    db.rollback()

    try:
        service = IncomingMessageService(db)
        conversation_id = service.process(make_message(customer_wa_id)).conversation_id

        messages = MessageRepository(db)
        messages.add_outbound_if_new(
            conversation_id=conversation_id,
            external_message_id=carousel_wamid,
            content="Here are some products!",
            metadata={"kind": "product_carousel", "product_ids": product_ids[:2]},
            message_type="interactive",
        )
        db.commit()

        service.process(
            make_message(
                customer_wa_id,
                text="Select",
                button_payload=f"product:{product_ids[1]}",
                context_message_id=carousel_wamid,
            )
        )

        follow_up = IncomingMessageService(db).process(
            make_message(customer_wa_id, text="Does it come in size M?")
        )

        context = follow_up.product_context
        assert [str(product.product_id) for product in context.shown_products] == (
            product_ids[:2]
        )
        assert str(context.selected_product.product_id) == product_ids[1]
        assert context.selected_product.name == product_names[1]
        assert context.selected_product.position == 2

        messages.add_outbound_if_new(
            conversation_id=conversation_id,
            external_message_id=f"wamid.test.image.{unique_id}",
            content="https://example.com/image.jpg",
            metadata={"product_ids": [product_ids[2]]},
            message_type="image",
        )
        db.commit()

        after_new_display = IncomingMessageService(db).process(
            make_message(customer_wa_id, text="And this one?")
        )

        new_context = after_new_display.product_context
        assert [str(product.product_id) for product in new_context.shown_products] == [
            product_ids[2]
        ]
        assert new_context.selected_product is None

    finally:
        delete_test_customers(db, [customer_wa_id])


def test_reply_and_late_selection_target_the_older_carousel(integration_db):
    db = integration_db
    unique_id = uuid4().hex
    customer_wa_id = f"test-{unique_id}"
    older_wamid = f"wamid.test.older.{unique_id}"
    newer_wamid = f"wamid.test.newer.{unique_id}"

    products = ProductRepository(db).search_active_products(limit=4)
    if len(products) < 4:
        pytest.skip("At least four active products are required.")

    product_ids = [str(product.id) for product in products]
    db.rollback()

    try:
        service = IncomingMessageService(db)
        conversation_id = service.process(make_message(customer_wa_id)).conversation_id

        messages = MessageRepository(db)
        for wamid, ids in ((older_wamid, product_ids[:2]), (newer_wamid, product_ids[2:])):
            messages.add_outbound_if_new(
                conversation_id=conversation_id,
                external_message_id=wamid,
                content="Here are some products!",
                metadata={"kind": "product_carousel", "product_ids": ids},
                message_type="interactive",
            )
            db.commit()

        reply = service.process(
            make_message(
                customer_wa_id,
                text="Does the second one come in M?",
                context_message_id=older_wamid,
            )
        )
        assert [str(p.product_id) for p in reply.product_context.shown_products] == (
            product_ids[:2]
        )

        plain = service.process(make_message(customer_wa_id, text="Any others?"))
        assert [str(p.product_id) for p in plain.product_context.shown_products] == (
            product_ids[2:]
        )

        service.process(
            make_message(
                customer_wa_id,
                text="I like this one",
                button_payload=f"product:{product_ids[0]}",
                context_message_id=older_wamid,
            )
        )
        follow_up = service.process(make_message(customer_wa_id, text="Is it in stock?"))

        assert [str(p.product_id) for p in follow_up.product_context.shown_products] == (
            product_ids[:2]
        )
        assert str(follow_up.product_context.selected_product.product_id) == product_ids[0]

    finally:
        delete_test_customers(db, [customer_wa_id])
