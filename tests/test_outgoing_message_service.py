
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.services.outgoing_message_service import OutgoingMessageService


@pytest.fixture
def whatsapp_service():
    service = MagicMock()
    service.send_text_message = AsyncMock()
    service.send_image_message = AsyncMock()
    return service


@pytest.fixture
def database():
    db = MagicMock()
    session_context = MagicMock()
    session_context.__enter__.return_value = db

    with (
        patch(
            "app.services.outgoing_message_service.SessionLocal",
            return_value=session_context,
        ),
        patch(
            "app.services.outgoing_message_service.MessageRepository"
        ) as repository_class,
    ):
        yield db, repository_class.return_value


def test_send_and_save_text_message(whatsapp_service, database):
    db, message_repository = database

    conversation_id = uuid4()
    saved_message_id = uuid4()

    whatsapp_service.send_text_message.return_value = {
        "messages": [{"id": "wamid.text123"}]
    }
    message_repository.add_outbound_if_new.return_value = saved_message_id

    service = OutgoingMessageService(whatsapp_service)

    result = asyncio.run(
        service.send_and_save(
            conversation_id=conversation_id,
            recipient="21612345678",
            message_text="Hello!",
        )
    )

    assert result == saved_message_id

    whatsapp_service.send_text_message.assert_awaited_once_with(
        recipient="21612345678",
        message="Hello!",
    )

    message_repository.add_outbound_if_new.assert_called_once_with(
        conversation_id=conversation_id,
        external_message_id="wamid.text123",
        content="Hello!",
        message_type="text",
        metadata={
            "whatsapp_response": {
                "messages": [{"id": "wamid.text123"}]
            }
        },
    )

    db.commit.assert_called_once()
    db.rollback.assert_not_called()


def test_send_and_save_image_message(whatsapp_service, database):
    db, message_repository = database

    conversation_id = uuid4()
    saved_message_id = uuid4()
    image_url = "https://cdn.shopify.com/test-dress.jpg"

    whatsapp_service.send_image_message.return_value = {
        "messages": [{"id": "wamid.image123"}]
    }
    message_repository.add_outbound_if_new.return_value = saved_message_id

    service = OutgoingMessageService(whatsapp_service)

    result = asyncio.run(
        service.send_image_and_save(
            conversation_id=conversation_id,
            recipient="21612345678",
            image_url=image_url,
            caption="Black Ribbed Midi Dress",
        )
    )

    assert result == saved_message_id

    whatsapp_service.send_image_message.assert_awaited_once_with(
        recipient="21612345678",
        image_url=image_url,
        caption="Black Ribbed Midi Dress",
    )

    message_repository.add_outbound_if_new.assert_called_once_with(
        conversation_id=conversation_id,
        external_message_id="wamid.image123",
        content=image_url,
        message_type="image",
        metadata={
            "caption": "Black Ribbed Midi Dress",
            "whatsapp_response": {
                "messages": [{"id": "wamid.image123"}]
            },
        },
    )

    db.commit.assert_called_once()
    db.rollback.assert_not_called()


def test_send_and_save_rejects_response_without_message_id(
    whatsapp_service,
    database,
):
    db, message_repository = database

    whatsapp_service.send_text_message.return_value = {
        "messages": []
    }

    service = OutgoingMessageService(whatsapp_service)

    with pytest.raises(
        ValueError,
        match="does not contain a message ID",
    ):
        asyncio.run(
            service.send_and_save(
                conversation_id=uuid4(),
                recipient="21612345678",
                message_text="Hello!",
            )
        )

    message_repository.add_outbound_if_new.assert_not_called()
    db.commit.assert_not_called()


def test_send_and_save_rolls_back_on_duplicate_message(
    whatsapp_service,
    database,
):
    db, message_repository = database

    whatsapp_service.send_text_message.return_value = {
        "messages": [{"id": "wamid.duplicate123"}]
    }
    message_repository.add_outbound_if_new.return_value = None

    service = OutgoingMessageService(whatsapp_service)

    with pytest.raises(
        ValueError,
        match="already exists",
    ):
        asyncio.run(
            service.send_and_save(
                conversation_id=uuid4(),
                recipient="21612345678",
                message_text="Hello!",
            )
        )

    db.rollback.assert_called_once()
    db.commit.assert_not_called()


def test_send_and_save_product_carousel(whatsapp_service, database):
    db, message_repository = database

    conversation_id = uuid4()
    saved_message_id = uuid4()
    products = [
        {"id": "id-1", "name": "First Dress", "images": ["https://cdn.example.com/1.jpg"]},
        {"id": "id-2", "name": "Second Dress", "images": ["https://cdn.example.com/2.jpg"]},
    ]
    whatsapp_response = {"messages": [{"id": "wamid.carousel123"}]}

    whatsapp_service.send_interactive_message = AsyncMock(
        return_value=whatsapp_response
    )
    message_repository.add_outbound_if_new.return_value = saved_message_id

    service = OutgoingMessageService(whatsapp_service)

    result = asyncio.run(
        service.send_product_carousel_and_save(
            conversation_id=conversation_id,
            recipient="21612345678",
            body_text="Here are some dresses!",
            products=products,
        )
    )

    assert result == saved_message_id

    interactive = whatsapp_service.send_interactive_message.await_args.kwargs[
        "interactive"
    ]
    assert interactive["type"] == "carousel"
    assert interactive["body"] == {"text": "Here are some dresses!"}
    assert [
        card["action"]["buttons"][0]["quick_reply"]["id"]
        for card in interactive["action"]["cards"]
    ] == ["product:id-1", "product:id-2"]

    message_repository.add_outbound_if_new.assert_called_once_with(
        conversation_id=conversation_id,
        external_message_id="wamid.carousel123",
        content="Here are some dresses!",
        message_type="interactive",
        metadata={
            "kind": "product_carousel",
            "product_ids": ["id-1", "id-2"],
            "whatsapp_response": whatsapp_response,
        },
    )
    db.commit.assert_called_once()
