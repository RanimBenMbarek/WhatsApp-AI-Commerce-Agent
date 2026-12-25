from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agents.commerce_agent import recent_messages
from app.agents.memory import to_psycopg_conninfo
from app.services.incoming_message_service import IncomingMessageService
from app.services.whatsapp_webhook_parser import IncomingWhatsAppMessage


def turn(number, with_tool=False):
    messages = [HumanMessage(f"question {number}")]

    if with_tool:
        call_id = f"call-{number}"
        messages += [
            AIMessage("", tool_calls=[{"name": "search_products", "args": {}, "id": call_id}]),
            ToolMessage("{}", tool_call_id=call_id),
        ]

    return messages + [AIMessage(f"answer {number}")]


def test_short_history_is_sent_whole():
    messages = turn(1) + turn(2)

    assert recent_messages(messages, 20) == messages


def test_long_history_starts_at_a_customer_message():
    messages = turn(1, with_tool=True) + turn(2, with_tool=True) + turn(3)

    trimmed = recent_messages(messages, 5)

    assert isinstance(trimmed[0], HumanMessage)
    assert trimmed == turn(3)


def test_tool_results_keep_their_call():
    messages = turn(1) + turn(2, with_tool=True) + turn(3, with_tool=True)

    trimmed = recent_messages(messages, 6)

    assert trimmed == turn(3, with_tool=True)
    assert all(
        any(call["id"] == message.tool_call_id for m in trimmed if isinstance(m, AIMessage) for call in m.tool_calls)
        for message in trimmed
        if isinstance(message, ToolMessage)
    )


def test_current_turn_is_kept_even_when_longer_than_the_limit():
    messages = turn(1) + turn(2, with_tool=True)

    assert recent_messages(messages, 2) == turn(2, with_tool=True)


def test_sqlalchemy_url_becomes_a_libpq_url():
    url = "postgresql+psycopg://user:secret@db.example.com:5432/postgres"

    assert to_psycopg_conninfo(url) == "postgresql://user:secret@db.example.com:5432/postgres"


def test_inactive_conversations_are_closed_before_the_lookup():
    calls = []

    with (
        patch("app.services.incoming_message_service.CustomerRepository") as customers,
        patch("app.services.incoming_message_service.ConversationRepository") as conversations,
        patch("app.services.incoming_message_service.MessageRepository") as messages,
        patch("app.services.incoming_message_service.ProductRepository"),
        patch(
            "app.services.incoming_message_service.get_settings",
            return_value=SimpleNamespace(conversation_timeout_hours=24),
        ),
    ):
        customer = SimpleNamespace(id=uuid4())
        customers.return_value.get_or_create.return_value = customer
        repository = conversations.return_value
        repository.close_inactive_for_customer.side_effect = lambda **kwargs: calls.append(("close", kwargs))
        repository.get_open_for_customer.side_effect = lambda **kwargs: calls.append(("get", kwargs)) or SimpleNamespace(id=uuid4())
        messages.return_value.add_inbound_if_new.return_value = None

        IncomingMessageService(MagicMock()).process(
            IncomingWhatsAppMessage(message_id="wamid.1", sender_whatsapp_id="21600000000", text="Hi")
        )

    assert calls == [
        ("close", {"customer_id": customer.id, "timeout_hours": 24}),
        ("get", {"customer_id": customer.id}),
    ]
