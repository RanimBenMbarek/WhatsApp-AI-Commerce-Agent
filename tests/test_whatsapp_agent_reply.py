import asyncio
from unittest.mock import AsyncMock, MagicMock, call
from uuid import uuid4

import httpx
import pytest

from app.api.webhooks.whatsapp import DEFAULT_CAROUSEL_BODY, send_agent_reply
from app.schemas.commerce import CommerceAgentResponse
from app.services.whatsapp_messaging_service import WhatsAppApiError

RECIPIENT = "21612345678"


def make_product(index: int, with_image: bool = True) -> dict:
    return {
        "id": f"id-{index}",
        "name": f"Dress {index}",
        "images": [f"https://cdn.example.com/{index}.jpg"] if with_image else [],
        "variants": [],
    }


def make_outgoing_service() -> MagicMock:
    service = MagicMock()
    service.send_and_save = AsyncMock()
    service.send_image_and_save = AsyncMock()
    service.send_product_carousel_and_save = AsyncMock()
    return service


def make_api_error(code: int) -> WhatsAppApiError:
    return WhatsAppApiError(
        httpx.Response(
            400,
            json={"error": {"code": code}},
            request=httpx.Request("POST", "https://graph.facebook.com"),
        )
    )


def send(service, text: str, products: list[dict], conversation_id=None):
    asyncio.run(
        send_agent_reply(
            outgoing_service=service,
            conversation_id=conversation_id or uuid4(),
            recipient=RECIPIENT,
            agent_response=CommerceAgentResponse(text=text, products=products),
        )
    )


def test_products_are_sent_as_carousel_with_agent_text_as_body():
    service = make_outgoing_service()
    conversation_id = uuid4()
    products = [make_product(1), make_product(2, with_image=False), make_product(3)]

    send(service, "Here are some dresses!", products, conversation_id)

    service.send_product_carousel_and_save.assert_awaited_once_with(
        conversation_id=conversation_id,
        recipient=RECIPIENT,
        body_text="Here are some dresses!",
        products=[products[0], products[2]],
    )
    service.send_and_save.assert_not_awaited()
    service.send_image_and_save.assert_not_awaited()


def test_single_product_is_sent_as_text_and_image():
    service = make_outgoing_service()

    send(service, "I found one dress!", [make_product(1)])

    service.send_product_carousel_and_save.assert_not_awaited()
    service.send_and_save.assert_awaited_once()
    service.send_image_and_save.assert_awaited_once()


def test_reply_without_products_is_text_only():
    service = make_outgoing_service()

    send(service, "Hello!", [])

    service.send_and_save.assert_awaited_once()
    service.send_product_carousel_and_save.assert_not_awaited()
    service.send_image_and_save.assert_not_awaited()


def test_long_text_is_sent_before_carousel_with_default_body():
    service = make_outgoing_service()
    long_text = "a" * 1025

    send(service, long_text, [make_product(1), make_product(2)])

    assert service.send_and_save.await_args.kwargs["message_text"] == long_text
    assert (
        service.send_product_carousel_and_save.await_args.kwargs["body_text"]
        == DEFAULT_CAROUSEL_BODY
    )


def test_unsupported_carousel_falls_back_to_text_and_two_images():
    service = make_outgoing_service()
    conversation_id = uuid4()
    service.send_product_carousel_and_save.side_effect = make_api_error(131051)

    send(
        service,
        "Here are some dresses!",
        [make_product(index) for index in range(1, 5)],
        conversation_id,
    )

    service.send_and_save.assert_awaited_once_with(
        conversation_id=conversation_id,
        recipient=RECIPIENT,
        message_text="Here are some dresses!",
    )
    assert service.send_image_and_save.await_args_list == [
        call(
            conversation_id=conversation_id,
            recipient=RECIPIENT,
            image_url=f"https://cdn.example.com/{index}.jpg",
            caption=f"Dress {index}",
            product_ids=["id-1", "id-2"],
        )
        for index in (1, 2)
    ]


def test_fallback_does_not_resend_long_text():
    service = make_outgoing_service()
    service.send_product_carousel_and_save.side_effect = make_api_error(131051)

    send(service, "a" * 1025, [make_product(1), make_product(2)])

    service.send_and_save.assert_awaited_once()
    assert service.send_image_and_save.await_count == 2


@pytest.mark.parametrize("error_code", [131009, 100, 131047, None])
def test_other_carousel_errors_are_not_masked_by_fallback(error_code):
    service = make_outgoing_service()
    service.send_product_carousel_and_save.side_effect = make_api_error(error_code)

    with pytest.raises(WhatsAppApiError):
        send(service, "Here are some dresses!", [make_product(1), make_product(2)])

    service.send_and_save.assert_not_awaited()
    service.send_image_and_save.assert_not_awaited()


def test_markdown_bold_is_converted_in_text_and_carousel_body():
    service = make_outgoing_service()

    send(service, "Your **total** is 83.98", [])
    send(service, "Here are **two** dresses", [make_product(1), make_product(2)])

    assert service.send_and_save.await_args.kwargs["message_text"] == "Your *total* is 83.98"
    assert service.send_product_carousel_and_save.await_args.kwargs["body_text"] == "Here are *two* dresses"
