
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models import Customer, Conversation, Message
from app.services.incoming_message_service import IncomingMessageService
from app.services.whatsapp_webhook_parser import IncomingWhatsAppMessage


@pytest.fixture
def integration_db():
    # Require explicit permission to run against a real database.
    if os.getenv("RUN_DB_INTEGRATION_TESTS") != "1":
        pytest.skip("Database integration tests are disabled.")

    settings = get_settings()

    if settings.environment.lower() != "development":
        pytest.fail(
            "Database integration tests are only allowed "
            "in the development environment."
        )

    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()


def test_incoming_message_persistence_and_deduplication(integration_db):
    db = integration_db

    unique_id = uuid4().hex

    whatsapp_id = f"test-{unique_id}"
    external_message_id = f"wamid.test.{unique_id}"

    incoming_message = IncomingWhatsAppMessage(
        message_id=external_message_id,
        sender_whatsapp_id=whatsapp_id,
        text="Integration test message",
        contact_name="Test Customer",
    )

    try:
        service = IncomingMessageService(db)

        # First delivery: customer, conversation and message are created.
        first_result = service.process(incoming_message)

        assert first_result is not None

        customer = db.scalar(
            select(Customer).where(
                Customer.whatsapp_id == whatsapp_id
            )
        )

        assert customer is not None
        assert customer.name == "Test Customer"

        conversation = db.scalar(
            select(Conversation).where(
                Conversation.customer_id == customer.id,
                Conversation.channel == "whatsapp",
                Conversation.status == "open",
            )
        )

        assert conversation is not None

        saved_message = db.scalar(
            select(Message).where(
                Message.external_message_id == external_message_id
            )
        )

        assert saved_message is not None
        assert saved_message.conversation_id == conversation.id
        assert saved_message.direction == "inbound"
        assert saved_message.sender_type == "customer"
        assert saved_message.content == "Integration test message"

        # Second delivery: the same WhatsApp message must not be inserted again.
        second_result = service.process(incoming_message)

        assert second_result.is_duplicate is True
        assert second_result.message_id is None
        assert second_result.conversation_id == first_result.conversation_id

        messages = db.scalars(
            select(Message).where(
                Message.external_message_id == external_message_id
            )
        ).all()

        assert len(messages) == 1

    finally:
        # The service commits internally, so explicitly clean up
        # the test records in dependency order.
        db.rollback()

        customer = db.scalar(
            select(Customer).where(
                Customer.whatsapp_id == whatsapp_id
            )
        )

        if customer is not None:
            conversation_ids = db.scalars(
                select(Conversation.id).where(
                    Conversation.customer_id == customer.id
                )
            ).all()

            if conversation_ids:
                db.execute(
                    delete(Message).where(
                        Message.conversation_id.in_(conversation_ids)
                    )
                )

                db.execute(
                    delete(Conversation).where(
                        Conversation.id.in_(conversation_ids)
                    )
                )

            db.execute(
                delete(Customer).where(
                    Customer.id == customer.id
                )
            )

            db.commit()
