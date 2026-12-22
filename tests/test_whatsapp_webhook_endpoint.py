
import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.webhooks.whatsapp import router
from app.services.whatsapp_webhook_parser import IncomingWhatsAppMessage
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4
from unittest.mock import AsyncMock, MagicMock, call, patch

from app.schemas.commerce import CommerceAgentResponse
from app.services.incoming_message_service import IncomingMessageResult


APP_SECRET = "test-app-secret"

def create_test_client():
    app = FastAPI()

    app.state.settings = SimpleNamespace(
        meta_app_secret=APP_SECRET,
        whatsapp_verify_token="test-verify-token",
    )

    # The webhook accesses the shared agent from application state.
    app.state.commerce_agent = MagicMock()

    app.include_router(router)

    return TestClient(app)


def make_body(payload: dict) -> bytes:
    return json.dumps(payload).encode("utf-8")


def make_signature(body: bytes) -> str:
    digest = hmac.new(
        key=APP_SECRET.encode("utf-8"),
        msg=body,
        digestmod=hashlib.sha256,
    ).hexdigest()

    return f"sha256={digest}"


def make_payload() -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "contacts": [
                                {
                                    "wa_id": "21612345678",
                                    "profile": {"name": "Sarah"},
                                }
                            ],
                            "messages": [
                                {
                                    "id": "wamid.test123",
                                    "from": "21612345678",
                                    "type": "text",
                                    "text": {"body": "Hello!"},
                                }
                            ],
                        },
                    }
                ]
            }
        ],
    }

def make_incoming_result(is_duplicate: bool = False):
    return IncomingMessageResult(
        customer_id=uuid4(),
        conversation_id=uuid4(),
        message_id=None if is_duplicate else uuid4(),
        is_duplicate=is_duplicate,
    )


def test_search_results_are_sent_as_carousel():
    client = create_test_client()
    payload = make_payload()
    body = make_body(payload)

    incoming_message = IncomingWhatsAppMessage(
        message_id="wamid.images123",
        sender_whatsapp_id="21612345678",
        text="Show me some dresses",
        contact_name="Sarah",
    )

    result = make_incoming_result()

    products = [
        {"id": "id-1", "name": "Product without image", "images": [], "variants": []},
        {
            "id": "id-2",
            "name": "Summer Dress",
            "images": ["https://example.com/dress1.jpg"],
            "variants": [],
        },
        {
            "id": "id-3",
            "name": "Pink Shoes",
            "images": [],
            "variants": [{"images": ["https://example.com/shoes.jpg"]}],
        },
    ]

    with (
        patch(
            "app.api.webhooks.whatsapp.parse_incoming_messages",
            return_value=[incoming_message],
        ),
        patch(
            "app.api.webhooks.whatsapp.process_incoming_message",
            return_value=result,
        ),
        patch(
            "app.api.webhooks.whatsapp.CommerceAgentService"
        ) as agent_class,
        patch(
            "app.api.webhooks.whatsapp.WhatsAppMessagingService"
        ),
        patch(
            "app.api.webhooks.whatsapp.OutgoingMessageService"
        ) as outgoing_class,
    ):
        agent_class.return_value.generate_response.return_value = (
            CommerceAgentResponse(
                text="Here are some products!",
                products=products,
            )
        )

        outgoing_service = outgoing_class.return_value
        outgoing_service.send_and_save = AsyncMock()
        outgoing_service.send_image_and_save = AsyncMock()
        outgoing_service.send_product_carousel_and_save = AsyncMock()

        response = client.post(
            "/webhooks/whatsapp",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": make_signature(body),
            },
        )

    assert response.status_code == 200
    assert response.json()["replies_sent"] == 1

    outgoing_service.send_product_carousel_and_save.assert_awaited_once_with(
        conversation_id=result.conversation_id,
        recipient=incoming_message.sender_whatsapp_id,
        body_text="Here are some products!",
        products=[products[1], products[2]],
    )
    outgoing_service.send_and_save.assert_not_awaited()
    outgoing_service.send_image_and_save.assert_not_awaited()

def test_valid_signature_persists_incoming_message():
    client = create_test_client()
    payload = make_payload()
    body = make_body(payload)

    incoming_message = IncomingWhatsAppMessage(
        message_id="wamid.test123",
        sender_whatsapp_id="21612345678",
        text="Hello!",
        contact_name="Sarah",
    )

    result = make_incoming_result()

    with (
        patch(
            "app.api.webhooks.whatsapp.parse_incoming_messages",
            return_value=[incoming_message],
        ),
        patch(
            "app.api.webhooks.whatsapp.process_incoming_message",
            return_value=result,
        ) as process_message,
        patch(
            "app.api.webhooks.whatsapp.CommerceAgentService"
        ) as agent_class,
        patch(
            "app.api.webhooks.whatsapp.WhatsAppMessagingService"
        ),
        patch(
            "app.api.webhooks.whatsapp.OutgoingMessageService"
        ) as outgoing_class,
    ):
        agent_class.return_value.generate_response.return_value = (
            CommerceAgentResponse(
                text="Hello Sarah! How can I help?",
                products=[],
            )
        )
        outgoing_class.return_value.send_and_save = AsyncMock()

        response = client.post(
            "/webhooks/whatsapp",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": make_signature(body),
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "status": "received",
        "messages_received": 1,
        "messages_saved": 1,
        "duplicates_ignored": 0,
        "replies_sent": 1,
    }

    process_message.assert_called_once_with(incoming_message)

    agent_class.return_value.generate_response.assert_called_once_with(
        result.customer_id,
        result.conversation_id,
        incoming_message.text,
        result.product_context,
        result.history,
    )

    outgoing_class.return_value.send_and_save.assert_awaited_once_with(
        conversation_id=result.conversation_id,
        recipient=incoming_message.sender_whatsapp_id,
        message_text="Hello Sarah! How can I help?",
    )

def test_invalid_signature_is_rejected():
    client= create_test_client()
    payload = make_payload()
    body = make_body(payload)

    response = client.post(
        "/webhooks/whatsapp",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": "sha256=invalid",
        },
    )

    assert response.status_code == 403

def test_duplicate_message_is_ignored():
    client = create_test_client()
    payload = make_payload()
    body = make_body(payload)

    incoming_message = IncomingWhatsAppMessage(
        message_id="wamid.test123",
        sender_whatsapp_id="21612345678",
        text="Hello!",
        contact_name="Sarah",
    )

    result = make_incoming_result(is_duplicate=True)

    with (
        patch(
            "app.api.webhooks.whatsapp.parse_incoming_messages",
            return_value=[incoming_message],
        ),
        patch(
            "app.api.webhooks.whatsapp.process_incoming_message",
            return_value=result,
        ) as process_message,
        patch(
            "app.api.webhooks.whatsapp.CommerceAgentService"
        ) as agent_class,
        patch(
            "app.api.webhooks.whatsapp.WhatsAppMessagingService"
        ),
        patch(
            "app.api.webhooks.whatsapp.OutgoingMessageService"
        ) as outgoing_class,
    ):
        response = client.post(
            "/webhooks/whatsapp",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": make_signature(body),
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "status": "received",
        "messages_received": 1,
        "messages_saved": 0,
        "duplicates_ignored": 1,
        "replies_sent": 0,
    }

    process_message.assert_called_once_with(incoming_message)

    agent_class.return_value.generate_reply.assert_not_called()
    outgoing_class.return_value.send_and_save.assert_not_called()

def test_missing_signature_is_rejected():
    client = create_test_client()
    response = client.post(
        "/webhooks/whatsapp",
        json=make_payload(),
    )

    assert response.status_code == 403

def test_valid_webhook_verification():
    client = create_test_client()

    response = client.get(
        "/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "test-verify-token",
            "hub.challenge": "test-challenge-123",
        },
    )

    assert response.status_code == 200
    assert response.text == "test-challenge-123"


def test_invalid_webhook_verification_token():
    client = create_test_client()

    response = client.get(
        "/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "wrong-token",
            "hub.challenge": "test-challenge-123",
        },
    )

    assert response.status_code == 403


def test_invalid_json_payload():
    client = create_test_client()

    body = b'{"object":'

    signature = "sha256=" + hmac.new(
        key=APP_SECRET.encode("utf-8"),
        msg=body,
        digestmod=hashlib.sha256,
    ).hexdigest()

    response = client.post(
        "/webhooks/whatsapp",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": signature,
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid JSON payload."


def test_non_object_json_payload():
    client= create_test_client()

    body = json.dumps(["not", "an", "object"]).encode("utf-8")

    response = client.post(
        "/webhooks/whatsapp",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": make_signature(body),
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid webhook payload."


def test_carousel_tap_sends_verified_selection_to_agent():
    from app.services.incoming_message_service import ProductSelection

    client = create_test_client()
    product_id = uuid4()

    payload = make_payload()
    payload["entry"][0]["changes"][0]["value"]["messages"] = [
        {
            "context": {"from": "15550001111", "id": "wamid.carousel123"},
            "from": "21612345678",
            "id": "wamid.tap123",
            "type": "button",
            "button": {"payload": f"product:{product_id}", "text": "Select"},
        }
    ]
    body = make_body(payload)

    result = IncomingMessageResult(
        customer_id=uuid4(),
        conversation_id=uuid4(),
        message_id=uuid4(),
        is_duplicate=False,
        product_selection=ProductSelection(
            product_id=product_id,
            product_name="Wrap Dress",
            carousel_message_id=uuid4(),
            card_index=1,
        ),
    )

    with (
        patch(
            "app.api.webhooks.whatsapp.process_incoming_message",
            return_value=result,
        ) as process_message,
        patch("app.api.webhooks.whatsapp.CommerceAgentService") as agent_class,
        patch("app.api.webhooks.whatsapp.WhatsAppMessagingService"),
        patch("app.api.webhooks.whatsapp.OutgoingMessageService") as outgoing_class,
    ):
        agent_class.return_value.generate_response.return_value = (
            CommerceAgentResponse(text="Great choice!", products=[])
        )
        outgoing_class.return_value.send_and_save = AsyncMock()

        response = client.post(
            "/webhooks/whatsapp",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": make_signature(body),
            },
        )

    assert response.status_code == 200
    assert response.json()["replies_sent"] == 1

    parsed_message = process_message.call_args.args[0]
    assert parsed_message.button_payload == f"product:{product_id}"
    assert parsed_message.context_message_id == "wamid.carousel123"

    agent_class.return_value.generate_response.assert_called_once_with(
        result.customer_id,
        result.conversation_id,
        f"[Product selected from carousel] Wrap Dress (product_id: {product_id})",
        result.product_context,
        result.history,
    )


def test_failed_delivery_status_is_logged_without_recipient(caplog):
    client = create_test_client()
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "statuses": [
                                {
                                    "id": "wamid.failed",
                                    "status": "failed",
                                    "recipient_id": "21612345678",
                                    "errors": [
                                        {"code": 131047, "title": "Re-engagement message"}
                                    ],
                                }
                            ]
                        },
                    }
                ]
            }
        ],
    }
    body = make_body(payload)

    with patch(
        "app.api.webhooks.whatsapp.process_incoming_message"
    ) as process_message:
        response = client.post(
            "/webhooks/whatsapp",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": make_signature(body),
            },
        )

    assert response.status_code == 200
    assert response.json()["messages_received"] == 0
    process_message.assert_not_called()
    assert "delivery failed: message_id=wamid.failed" in caplog.text
    assert "error_codes=(131047,)" in caplog.text
    assert "21612345678" not in caplog.text


def post_text_message(client, payload=None):
    body = make_body(payload or make_payload())
    return client.post(
        "/webhooks/whatsapp",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": make_signature(body),
        },
    )


def patched_webhook(process_results, agent_error=None, send_effects=None):
    """Patch the webhook's services; returns the patch context and mocks."""

    from contextlib import ExitStack

    stack = ExitStack()
    process = stack.enter_context(
        patch(
            "app.api.webhooks.whatsapp.process_incoming_message",
            side_effect=process_results,
        )
    )
    agent_class = stack.enter_context(
        patch("app.api.webhooks.whatsapp.CommerceAgentService")
    )
    stack.enter_context(patch("app.api.webhooks.whatsapp.WhatsAppMessagingService"))
    outgoing_class = stack.enter_context(
        patch("app.api.webhooks.whatsapp.OutgoingMessageService")
    )

    generate = agent_class.return_value.generate_response
    if agent_error is not None:
        generate.side_effect = agent_error
    else:
        generate.return_value = CommerceAgentResponse(text="Hello!", products=[])

    outgoing_class.return_value.send_and_save = AsyncMock(
        side_effect=send_effects or [uuid4()]
    )
    return stack, process, generate, outgoing_class.return_value.send_and_save


def meta_error(code: int):
    import httpx

    from app.services.whatsapp_messaging_service import WhatsAppApiError

    return WhatsAppApiError(
        httpx.Response(
            400,
            json={"error": {"code": code}},
            request=httpx.Request("POST", "https://graph.facebook.com"),
        )
    )


def test_agent_failure_sends_bilingual_fallback(caplog):
    from app.api.webhooks.whatsapp import FALLBACK_REPLY

    client = create_test_client()
    stack, _, _, send_and_save = patched_webhook(
        [make_incoming_result()], agent_error=RuntimeError("OpenAI timeout for Hello!")
    )

    with stack:
        response = post_text_message(client)

    assert response.status_code == 200
    assert response.json()["replies_sent"] == 0
    send_and_save.assert_awaited_once()
    assert send_and_save.call_args.kwargs["message_text"] == FALLBACK_REPLY
    assert send_and_save.call_args.kwargs["recipient"] == "21612345678"
    assert "Désolé" in FALLBACK_REPLY and "Sorry" in FALLBACK_REPLY
    assert "Agent failed to generate a reply" in caplog.text
    assert "error_type=RuntimeError" in caplog.text
    assert "Hello!" not in caplog.text
    assert "21612345678" not in caplog.text


def test_send_failure_tries_one_fallback(caplog):
    from app.api.webhooks.whatsapp import FALLBACK_REPLY

    client = create_test_client()
    stack, _, _, send_and_save = patched_webhook(
        [make_incoming_result()], send_effects=[meta_error(131000), uuid4()]
    )

    with stack:
        response = post_text_message(client)

    assert response.status_code == 200
    assert send_and_save.await_count == 2
    assert send_and_save.call_args.kwargs["message_text"] == FALLBACK_REPLY
    assert "error_code=131000" in caplog.text


def test_failed_fallback_is_logged_and_not_retried(caplog):
    client = create_test_client()
    stack, _, _, send_and_save = patched_webhook(
        [make_incoming_result()], send_effects=[meta_error(190), meta_error(190)]
    )

    with stack:
        response = post_text_message(client)

    assert response.status_code == 200
    assert send_and_save.await_count == 2
    assert "Fixed reply could not be sent or saved" in caplog.text


def test_persistence_failure_after_send_gets_no_fallback(caplog):
    from sqlalchemy.exc import OperationalError

    client = create_test_client()
    stack, _, _, send_and_save = patched_webhook(
        [make_incoming_result()],
        send_effects=[OperationalError("insert", {}, Exception("db down"))],
    )

    with stack:
        response = post_text_message(client)

    assert response.status_code == 200
    send_and_save.assert_awaited_once()
    assert "Agent reply could not be completed" in caplog.text
    assert "insert" not in caplog.text


def test_inbound_save_failure_still_returns_500_for_meta_retry():
    from sqlalchemy.exc import OperationalError

    client = TestClient(create_test_client().app, raise_server_exceptions=False)
    stack, _, generate, send_and_save = patched_webhook(
        [OperationalError("insert", {}, Exception("db down"))]
    )

    with stack:
        response = post_text_message(client)

    assert response.status_code == 500
    generate.assert_not_called()
    send_and_save.assert_not_awaited()


def test_resend_after_recovered_failure_does_not_reply_twice():
    client = create_test_client()
    stack, _, generate, send_and_save = patched_webhook(
        [make_incoming_result(), make_incoming_result(is_duplicate=True)],
        agent_error=RuntimeError("boom"),
    )

    with stack:
        first = post_text_message(client)
        resend = post_text_message(client)

    assert first.status_code == resend.status_code == 200
    assert resend.json()["duplicates_ignored"] == 1
    generate.assert_called_once()
    send_and_save.assert_awaited_once()


def test_failure_on_first_message_does_not_block_the_second():
    payload = make_payload()
    first = payload["entry"][0]["changes"][0]["value"]["messages"][0]
    payload["entry"][0]["changes"][0]["value"]["messages"].append(
        {**first, "id": "wamid.test456", "text": {"body": "Second"}}
    )
    client = create_test_client()
    stack, _, generate, send_and_save = patched_webhook(
        [make_incoming_result(), make_incoming_result()],
        send_effects=[uuid4(), uuid4()],
    )
    generate.side_effect = [
        RuntimeError("boom"),
        CommerceAgentResponse(text="Hello again!", products=[]),
    ]

    with stack:
        response = post_text_message(client, payload)

    assert response.status_code == 200
    assert response.json()["messages_saved"] == 2
    assert response.json()["replies_sent"] == 1
    assert [call.kwargs["message_text"] for call in send_and_save.call_args_list][1] == (
        "Hello again!"
    )
