
import asyncio

import httpx
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.whatsapp_messaging_service import (
    WhatsAppApiError,
    WhatsAppMessagingService,
)


@pytest.fixture
def settings():
    mock_settings = MagicMock()
    mock_settings.whatsapp_access_token = "test-token"
    mock_settings.whatsapp_phone_number_id = "123456789"
    return mock_settings


def test_send_image_message_with_caption(settings):
    service = WhatsAppMessagingService(settings)

    mock_response = MagicMock()
    mock_response.is_error = False
    mock_response.json.return_value = {
        "messages": [{"id": "wamid.test123"}]
    }

    with patch(
        "app.services.whatsapp_messaging_service.httpx.AsyncClient"
    ) as mock_client_class:
        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_client

        result = asyncio.run(
            service.send_image_message(
                recipient="21612345678",
                image_url="https://cdn.shopify.com/test-dress.jpg",
                caption="Black Ribbed Midi Dress",
            )
        )

    assert result["messages"][0]["id"] == "wamid.test123"

    payload = mock_client.post.call_args.kwargs["json"]

    assert payload["messaging_product"] == "whatsapp"
    assert payload["recipient_type"] == "individual"
    assert payload["type"] == "image"
    assert payload["to"] == "21612345678"
    assert payload["image"]["link"] == "https://cdn.shopify.com/test-dress.jpg"
    assert payload["image"]["caption"] == "Black Ribbed Midi Dress"


def test_send_image_message_without_caption(settings):
    service = WhatsAppMessagingService(settings)

    mock_response = MagicMock()
    mock_response.is_error = False
    mock_response.json.return_value = {
        "messages": [{"id": "wamid.test456"}]
    }

    with patch(
        "app.services.whatsapp_messaging_service.httpx.AsyncClient"
    ) as mock_client_class:
        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_client

        asyncio.run(
            service.send_image_message(
                recipient="21612345678",
                image_url="https://cdn.shopify.com/test-dress.jpg",
            )
        )

    payload = mock_client.post.call_args.kwargs["json"]

    assert payload["type"] == "image"
    assert payload["image"]["link"] == "https://cdn.shopify.com/test-dress.jpg"
    assert "caption" not in payload["image"]


def test_send_image_message_requires_access_token(settings):
    settings.whatsapp_access_token = None

    service = WhatsAppMessagingService(settings)

    with pytest.raises(ValueError, match="access token"):
        asyncio.run(
            service.send_image_message(
                recipient="21612345678",
                image_url="https://cdn.shopify.com/test-dress.jpg",
            )
        )


def test_send_image_message_requires_phone_number_id(settings):
    settings.whatsapp_phone_number_id = None

    service = WhatsAppMessagingService(settings)

    with pytest.raises(ValueError, match="phone number ID"):
        asyncio.run(
            service.send_image_message(
                recipient="21612345678",
                image_url="https://cdn.shopify.com/test-dress.jpg",
            )
        )


def test_send_interactive_message(settings):
    service = WhatsAppMessagingService(settings)
    interactive = {"type": "carousel", "body": {"text": "Hi"}, "action": {"cards": []}}

    mock_response = MagicMock()
    mock_response.is_error = False
    mock_response.json.return_value = {"messages": [{"id": "wamid.carousel1"}]}

    with patch(
        "app.services.whatsapp_messaging_service.httpx.AsyncClient"
    ) as mock_client_class:
        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client_class.return_value.__aenter__.return_value = mock_client

        result = asyncio.run(
            service.send_interactive_message(
                recipient="21612345678",
                interactive=interactive,
            )
        )

    assert result["messages"][0]["id"] == "wamid.carousel1"
    assert mock_client.post.call_args.kwargs["json"] == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": "21612345678",
        "type": "interactive",
        "interactive": interactive,
    }


def test_error_response_raises_with_meta_error_code(settings):
    service = WhatsAppMessagingService(settings)

    error_response = httpx.Response(
        400,
        json={"error": {"message": "Unsupported message type", "code": 131051}},
        request=httpx.Request("POST", "https://graph.facebook.com"),
    )

    with patch(
        "app.services.whatsapp_messaging_service.httpx.AsyncClient"
    ) as mock_client_class:
        mock_client = AsyncMock()
        mock_client.post.return_value = error_response
        mock_client_class.return_value.__aenter__.return_value = mock_client

        with pytest.raises(WhatsAppApiError) as raised:
            asyncio.run(
                service.send_interactive_message(
                    recipient="21612345678",
                    interactive={"type": "carousel"},
                )
            )

    assert raised.value.error_code == 131051
    assert isinstance(raised.value, httpx.HTTPStatusError)


def test_error_response_without_json_has_no_error_code(settings):
    service = WhatsAppMessagingService(settings)

    error_response = httpx.Response(
        502,
        text="Bad Gateway",
        request=httpx.Request("POST", "https://graph.facebook.com"),
    )

    with patch(
        "app.services.whatsapp_messaging_service.httpx.AsyncClient"
    ) as mock_client_class:
        mock_client = AsyncMock()
        mock_client.post.return_value = error_response
        mock_client_class.return_value.__aenter__.return_value = mock_client

        with pytest.raises(WhatsAppApiError) as raised:
            asyncio.run(service.send_text_message("21612345678", "Hello"))

    assert raised.value.error_code is None


def test_error_log_contains_code_but_never_the_access_token(settings, caplog):
    settings.whatsapp_access_token = "EAAsecretTOKEN123"
    service = WhatsAppMessagingService(settings)

    error_response = httpx.Response(
        401,
        json={
            "error": {
                "message": (
                    "Malformed access token EAAsecretTOKEN123 "
                    "and EAAotherTOKEN456"
                ),
                "code": 190,
                "error_subcode": 463,
            }
        },
        request=httpx.Request("POST", "https://graph.facebook.com"),
    )

    with patch(
        "app.services.whatsapp_messaging_service.httpx.AsyncClient"
    ) as mock_client_class:
        mock_client = AsyncMock()
        mock_client.post.return_value = error_response
        mock_client_class.return_value.__aenter__.return_value = mock_client

        with pytest.raises(WhatsAppApiError) as raised:
            asyncio.run(service.send_text_message("21612345678", "Hello"))

    assert raised.value.error_code == 190
    assert raised.value.error_subcode == 463
    assert "EAAsecretTOKEN123" not in caplog.text
    assert "EAAotherTOKEN456" not in caplog.text
    assert "code=190, subcode=463" in caplog.text
    assert "Malformed access token [redacted]" in caplog.text
    assert "EAA" not in str(raised.value)
