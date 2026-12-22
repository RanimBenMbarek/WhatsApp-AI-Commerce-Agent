
from types import SimpleNamespace
from unittest import result
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from app.services.incoming_message_service import IncomingMessageService
from app.services.whatsapp_webhook_parser import IncomingWhatsAppMessage


@pytest.fixture
def service():
    db = MagicMock()

    with (
        patch(
            "app.services.incoming_message_service.CustomerRepository"
        ) as customer_repo_class,
        patch(
            "app.services.incoming_message_service.ConversationRepository"
        ) as conversation_repo_class,
        patch(
            "app.services.incoming_message_service.MessageRepository"
        ) as message_repo_class,
    ):
        message_repo_class.return_value.get_latest_product_display.return_value = None
        service = IncomingMessageService(db)

        yield (
            service,
            db,
            customer_repo_class.return_value,
            conversation_repo_class.return_value,
            message_repo_class.return_value,
        )


@pytest.fixture
def incoming_message():
    return IncomingWhatsAppMessage(
        message_id="wamid.test123",
        sender_whatsapp_id="21612345678",
        text="Hello, do you have this dress?",
        contact_name="Sarah",
    )


def test_process_new_message(service, incoming_message):
    (
        service,
        db,
        customer_repo,
        conversation_repo,
        message_repo,
    ) = service

    customer = SimpleNamespace(id=uuid4())
    conversation = SimpleNamespace(id=uuid4())
    saved_message_id = uuid4()

    customer_repo.get_or_create.return_value = customer

    conversation_repo.get_open_for_customer.return_value = None
    conversation_repo.create.return_value = conversation

    message_repo.add_inbound_if_new.return_value = saved_message_id

    result = service.process(incoming_message)

    assert result.customer_id == customer.id
    assert result.conversation_id == conversation.id
    assert result.message_id == saved_message_id
    assert result.is_duplicate is False

    customer_repo.get_or_create.assert_called_once_with(
        whatsapp_id="21612345678",
        name="Sarah",
    )

    conversation_repo.create.assert_called_once_with(
        customer_id=customer.id,
    )

    message_repo.add_inbound_if_new.assert_called_once()

    conversation_repo.update_activity.assert_called_once_with(
        conversation.id,
    )

    db.commit.assert_called_once()
    db.rollback.assert_not_called()


def test_process_message_in_existing_conversation(
    service,
    incoming_message,
):
    (
        service,
        db,
        customer_repo,
        conversation_repo,
        message_repo,
    ) = service

    customer = SimpleNamespace(id=uuid4())
    conversation = SimpleNamespace(id=uuid4())
    saved_message_id = uuid4()

    customer_repo.get_or_create.return_value = customer

    conversation_repo.get_open_for_customer.return_value = conversation

    message_repo.add_inbound_if_new.return_value = saved_message_id

    result = service.process(incoming_message)

    assert result.customer_id == customer.id
    assert result.conversation_id == conversation.id
    assert result.message_id == saved_message_id
    assert result.is_duplicate is False

    conversation_repo.create.assert_not_called()

    conversation_repo.update_activity.assert_called_once_with(
        conversation.id,
    )

    db.commit.assert_called_once()
    db.rollback.assert_not_called()


def test_process_duplicate_message(service, incoming_message):
    (
        service,
        db,
        customer_repo,
        conversation_repo,
        message_repo,
    ) = service

    customer = SimpleNamespace(id=uuid4())
    conversation = SimpleNamespace(id=uuid4())

    customer_repo.get_or_create.return_value = customer

    conversation_repo.get_open_for_customer.return_value = conversation

    message_repo.add_inbound_if_new.return_value = None

    result = service.process(incoming_message)

    assert result.customer_id == customer.id
    assert result.conversation_id == conversation.id
    assert result.message_id is None
    assert result.is_duplicate is True

    conversation_repo.update_activity.assert_not_called()

    db.commit.assert_called_once()
    db.rollback.assert_not_called()


def test_process_rolls_back_on_error(service, incoming_message):
    (
        service,
        db,
        customer_repo,
        conversation_repo,
        message_repo,
    ) = service

    customer = SimpleNamespace(id=uuid4())
    conversation = SimpleNamespace(id=uuid4())

    customer_repo.get_or_create.return_value = customer

    conversation_repo.get_open_for_customer.return_value = conversation

    message_repo.add_inbound_if_new.side_effect = RuntimeError(
        "Database error"
    )

    with pytest.raises(RuntimeError, match="Database error"):
        service.process(incoming_message)

    db.rollback.assert_called_once()
    db.commit.assert_not_called()
