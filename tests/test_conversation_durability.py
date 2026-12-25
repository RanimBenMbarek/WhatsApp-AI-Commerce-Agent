import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from app.agents.context import CommerceAgentContext
from app.api.webhooks.whatsapp import UNSUPPORTED_MESSAGE_REPLY, router
from app.schemas.commerce import ConversationTurn
from app.services.commerce_agent_service import CommerceAgentService
from app.services.incoming_message_service import (
    CAROUSEL_HISTORY_MARKER,
    HISTORY_MESSAGE_LIMIT,
    MAX_HISTORY_MESSAGE_LENGTH,
    IncomingMessageResult,
    IncomingMessageService,
)
from app.services.whatsapp_webhook_parser import (
    IncomingWhatsAppMessage,
    parse_incoming_messages,
)
from app.utils.product_cards import PRODUCT_CAROUSEL_KIND

SENDER = "21612345678"


def webhook_payload(*messages):
    return {
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"field": "messages", "value": {"messages": list(messages)}}]}],
    }


@pytest.mark.parametrize(
    "message_type, body",
    [
        ("audio", {"id": "m1", "voice": True}),
        ("video", {"id": "m1"}),
        ("document", {"id": "m1", "filename": "invoice.pdf"}),
        ("sticker", {"id": "m1"}),
        ("location", {"latitude": 36.8, "longitude": 10.18}),
        ("contacts", None),
        ("unsupported", None),
    ],
)
def test_non_text_messages_are_marked_unsupported(message_type, body):
    message = {"id": "wamid.1", "from": SENDER, "type": message_type}
    if body is not None:
        message[message_type] = body

    (parsed,) = parse_incoming_messages(webhook_payload(message))

    assert parsed.unsupported_type == message_type
    assert parsed.text == f"[{message_type}]"
    assert parsed.button_payload is None


def test_photo_caption_is_kept_as_text():
    message = {
        "id": "wamid.1",
        "from": SENDER,
        "type": "image",
        "image": {"id": "m1", "caption": "Do you have this in black?"},
    }

    (parsed,) = parse_incoming_messages(webhook_payload(message))

    assert parsed.unsupported_type == "image"
    assert parsed.text == "Do you have this in black?"


def test_reactions_are_still_ignored():
    message = {
        "id": "wamid.1",
        "from": SENDER,
        "type": "reaction",
        "reaction": {"message_id": "wamid.0", "emoji": "👍"},
    }

    assert parse_incoming_messages(webhook_payload(message)) == []


@pytest.fixture
def repositories():
    with (
        patch("app.services.incoming_message_service.CustomerRepository") as customers,
        patch("app.services.incoming_message_service.ConversationRepository") as conversations,
        patch("app.services.incoming_message_service.MessageRepository") as messages,
        patch("app.services.incoming_message_service.ProductRepository"),
    ):
        customers.return_value.get_or_create.return_value = SimpleNamespace(id=uuid4())
        conversations.return_value.get_open_for_customer.return_value = SimpleNamespace(id=uuid4())
        messages.return_value.add_inbound_if_new.return_value = uuid4()
        messages.return_value.get_latest_inbound_interactive.return_value = None
        messages.return_value.get_latest_product_display.return_value = None
        messages.return_value.get_recent_history.return_value = []
        yield SimpleNamespace(service=IncomingMessageService(MagicMock()), messages=messages.return_value)


@pytest.mark.parametrize(
    "whatsapp_type, stored_type",
    [("image", "image"), ("audio", "audio"), ("location", "location"), ("sticker", "other"), ("contacts", "other")],
)
def test_unsupported_message_is_stored_with_an_allowed_type(repositories, whatsapp_type, stored_type):
    result = repositories.service.process(
        IncomingWhatsAppMessage(
            message_id="wamid.1",
            sender_whatsapp_id=SENDER,
            text=f"[{whatsapp_type}]",
            unsupported_type=whatsapp_type,
        )
    )

    saved = repositories.messages.add_inbound_if_new.call_args.kwargs
    assert saved["message_type"] == stored_type
    assert saved["metadata"]["whatsapp_type"] == whatsapp_type
    assert result.history == () and result.product_context is None
    repositories.messages.get_recent_history.assert_not_called()
    repositories.messages.get_latest_product_display.assert_not_called()


def test_text_message_loads_history_without_itself(repositories):
    current_id = repositories.messages.add_inbound_if_new.return_value
    repositories.messages.get_recent_history.return_value = [
        SimpleNamespace(direction="inbound", content="Show me black dresses", message_metadata=None),
        SimpleNamespace(
            direction="outbound",
            content="Here are some black dresses",
            message_metadata={"kind": PRODUCT_CAROUSEL_KIND, "product_ids": []},
        ),
        SimpleNamespace(
            direction="outbound",
            content="x" * (MAX_HISTORY_MESSAGE_LENGTH + 50),
            message_metadata={},
        ),
    ]

    result = repositories.service.process(
        IncomingWhatsAppMessage(message_id="wamid.2", sender_whatsapp_id=SENDER, text="And in red?")
    )

    kwargs = repositories.messages.get_recent_history.call_args.kwargs
    assert kwargs["exclude_message_id"] == current_id
    assert kwargs["limit"] == HISTORY_MESSAGE_LIMIT == 20
    assert result.history == (
        ConversationTurn("customer", "Show me black dresses"),
        ConversationTurn("assistant", f"Here are some black dresses\n{CAROUSEL_HISTORY_MARKER}"),
        ConversationTurn("assistant", "x" * MAX_HISTORY_MESSAGE_LENGTH),
    )


def test_duplicate_message_loads_no_history(repositories):
    repositories.messages.add_inbound_if_new.return_value = None

    result = repositories.service.process(
        IncomingWhatsAppMessage(message_id="wamid.2", sender_whatsapp_id=SENDER, text="Hi")
    )

    assert result.history == ()
    repositories.messages.get_recent_history.assert_not_called()


class RecordingModel(BaseChatModel):
    calls: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "recording"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls.append(list(messages))
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="ok"))])


def make_agent(model, checkpointer=None):
    return create_agent(
        model=model,
        tools=[],
        checkpointer=checkpointer or InMemorySaver(),
        context_schema=CommerceAgentContext,
    )


HISTORY = (
    ConversationTurn("customer", "Show me black dresses"),
    ConversationTurn("assistant", "I found some lovely options!"),
)


def conversation_texts(messages):
    return [(type(m).__name__, m.content) for m in messages if isinstance(m, (HumanMessage, AIMessage))]


def test_history_is_replayed_when_agent_memory_is_empty():
    model = RecordingModel()
    service = CommerceAgentService(make_agent(model))

    service.generate_response(uuid4(), uuid4(), "What did I ask before?", history=HISTORY)

    assert conversation_texts(model.calls[0]) == [
        ("HumanMessage", "Show me black dresses"),
        ("AIMessage", "I found some lovely options!"),
        ("HumanMessage", "What did I ask before?"),
    ]


def test_history_is_not_replayed_when_agent_remembers_the_conversation():
    model = RecordingModel()
    service = CommerceAgentService(make_agent(model))
    customer_id, conversation_id = uuid4(), uuid4()

    service.generate_response(customer_id, conversation_id, "Show me black dresses")
    service.generate_response(customer_id, conversation_id, "And in red?", history=HISTORY)

    assert conversation_texts(model.calls[1]) == [
        ("HumanMessage", "Show me black dresses"),
        ("AIMessage", "ok"),
        ("HumanMessage", "And in red?"),
    ]


def test_restart_with_a_new_checkpointer_restores_context():
    first_model, second_model = RecordingModel(), RecordingModel()
    conversation_id = uuid4()

    CommerceAgentService(make_agent(first_model)).generate_response(
        uuid4(), conversation_id, "Show me black dresses"
    )
    response = CommerceAgentService(make_agent(second_model)).generate_response(
        uuid4(), conversation_id, "What did I ask before?", history=HISTORY
    )

    assert response.text == "ok"
    assert ("HumanMessage", "Show me black dresses") in conversation_texts(second_model.calls[0])


SECRET = "test-app-secret"


def post_signed(client, payload):
    import hashlib
    import hmac

    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return client.post(
        "/webhooks/whatsapp",
        content=body,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": signature},
    )


def webhook_client():
    app = FastAPI()
    app.state.settings = SimpleNamespace(meta_app_secret=SECRET, whatsapp_verify_token="v")
    app.state.commerce_agent = MagicMock()
    app.include_router(router)
    return TestClient(app)


def result(is_duplicate=False):
    return IncomingMessageResult(
        customer_id=uuid4(),
        conversation_id=uuid4(),
        message_id=None if is_duplicate else uuid4(),
        is_duplicate=is_duplicate,
    )


VOICE_NOTE = {"id": "wamid.voice", "from": SENDER, "type": "audio", "audio": {"id": "m1", "voice": True}}


def run_webhook(results, send_effects=None):
    client = webhook_client()
    with (
        patch("app.api.webhooks.whatsapp.process_incoming_message", side_effect=results),
        patch("app.api.webhooks.whatsapp.CommerceAgentService") as agent_class,
        patch("app.api.webhooks.whatsapp.WhatsAppMessagingService"),
        patch("app.api.webhooks.whatsapp.OutgoingMessageService") as outgoing_class,
    ):
        send = outgoing_class.return_value.send_and_save = AsyncMock(
            side_effect=send_effects or [uuid4(), uuid4()]
        )
        responses = [post_signed(client, webhook_payload(VOICE_NOTE)) for _ in results]
    return responses, agent_class.return_value.generate_response, send


def test_voice_note_gets_one_fixed_reply_without_the_agent():
    (response,), generate, send = run_webhook([result()])

    assert response.status_code == 200
    assert response.json()["replies_sent"] == 1
    generate.assert_not_called()
    send.assert_awaited_once()
    assert send.call_args.kwargs["message_text"] == UNSUPPORTED_MESSAGE_REPLY
    assert send.call_args.kwargs["recipient"] == SENDER
    assert "Désolé" in UNSUPPORTED_MESSAGE_REPLY and "Sorry" in UNSUPPORTED_MESSAGE_REPLY


def test_resent_voice_note_gets_no_second_reply():
    (first, resend), generate, send = run_webhook([result(), result(is_duplicate=True)])

    assert resend.json()["duplicates_ignored"] == 1
    send.assert_awaited_once()
    generate.assert_not_called()


def test_failed_fixed_reply_is_logged(caplog):
    from sqlalchemy.exc import OperationalError

    (response,), _, send = run_webhook(
        [result()], send_effects=[OperationalError("insert", {}, Exception("db down"))]
    )

    assert response.status_code == 200
    assert response.json()["replies_sent"] == 0
    assert "Fixed reply could not be sent or saved" in caplog.text
    assert SENDER not in caplog.text
