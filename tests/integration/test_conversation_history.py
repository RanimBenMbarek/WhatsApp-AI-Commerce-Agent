"""Conversation history is rebuilt from the real messages table.

Opt-in: RUN_DB_INTEGRATION_TESTS=1. Everything runs inside one outer
transaction that is always rolled back.
"""

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import engine
from app.models import Customer, Message
from app.repositories.conversation_repository import ConversationRepository
from app.schemas.commerce import ConversationTurn
from app.services.incoming_message_service import IncomingMessageService
from app.services.whatsapp_webhook_parser import IncomingWhatsAppMessage

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_INTEGRATION_TESTS") != "1",
    reason="Database integration tests are disabled.",
)


@pytest.fixture
def db():
    if get_settings().environment.lower() != "development":
        pytest.fail("Database integration tests only run in development.")

    connection = engine.connect()
    outer = connection.begin()
    session = Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        autoflush=False,
        expire_on_commit=False,
    )

    yield session

    session.close()
    outer.rollback()
    connection.close()

    with Session(engine) as check:
        assert check.execute(
            text("select count(*) from customers where whatsapp_id like 'history-%'")
        ).scalar() == 0


def test_history_is_loaded_oldest_first_without_media_or_the_current_message(db):
    whatsapp_id = f"history-{uuid4().hex[:8]}"
    customer = Customer(whatsapp_id=whatsapp_id)
    db.add(customer)
    db.flush()
    conversation = ConversationRepository(db).create(customer_id=customer.id)
    db.commit()

    start = datetime.now(timezone.utc) - timedelta(hours=2)
    for index in range(25):
        db.add(
            Message(
                conversation_id=conversation.id,
                external_message_id=f"wamid.history-{uuid4().hex}",
                direction="inbound" if index % 2 == 0 else "outbound",
                sender_type="customer" if index % 2 == 0 else "assistant",
                content=f"message {index}",
                message_type="text",
                created_at=start + timedelta(minutes=index),
            )
        )
    for offset, (message_type, content) in enumerate(
        [("image", "https://cdn.example/dress.jpg"), ("other", "[sticker]")]
    ):
        db.add(
            Message(
                conversation_id=conversation.id,
                external_message_id=f"wamid.history-{uuid4().hex}",
                direction="outbound" if message_type == "image" else "inbound",
                sender_type="assistant" if message_type == "image" else "customer",
                content=content,
                message_type=message_type,
                created_at=start + timedelta(minutes=30 + offset),
            )
        )
    db.commit()

    result = IncomingMessageService(db).process(
        IncomingWhatsAppMessage(
            message_id=f"wamid.history-current-{uuid4().hex}",
            sender_whatsapp_id=whatsapp_id,
            text="What did I ask before?",
        )
    )

    assert result.conversation_id == conversation.id
    assert len(result.history) == 20
    assert result.history[0] == ConversationTurn("assistant", "message 5")
    assert result.history[-1] == ConversationTurn("customer", "message 24")
    assert all(turn.text.startswith("message ") for turn in result.history)
    assert "What did I ask before?" not in [turn.text for turn in result.history]
