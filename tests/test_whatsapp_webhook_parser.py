import pytest

from app.services.whatsapp_webhook_parser import (
    FailedDeliveryStatus,
    IncomingWhatsAppMessage,
    parse_failed_statuses,
    parse_incoming_messages,
)


def test_parse_valid_text_message():
    payload = {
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
                                    "id": "wamid.example123",
                                    "from": "21612345678",
                                    "type": "text",
                                    "text": {
                                        "body": "Hello, do you have this dress?"
                                    },
                                }
                            ],
                        },
                    }
                ]
            }
        ],
    }

    result = parse_incoming_messages(payload)

    assert len(result) == 1
    assert result[0] == IncomingWhatsAppMessage(
        message_id="wamid.example123",
        sender_whatsapp_id="21612345678",
        text="Hello, do you have this dress?",
        contact_name="Sarah",
    )


def test_ignore_status_notification():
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
                                    "id": "wamid.example123",
                                    "status": "delivered",
                                }
                            ]
                        },
                    }
                ]
            }
        ],
    }

    result = parse_incoming_messages(payload)

    assert result == []


def test_image_message_is_marked_unsupported():
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.image123",
                                    "from": "21612345678",
                                    "type": "image",
                                    "image": {"id": "media123"},
                                }
                            ]
                        },
                    }
                ]
            }
        ],
    }

    result = parse_incoming_messages(payload)

    assert result == [
        IncomingWhatsAppMessage(
            message_id="wamid.image123",
            sender_whatsapp_id="21612345678",
            text="[image]",
            unsupported_type="image",
        )
    ]


def test_ignore_unrelated_webhook_field():
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "field": "account_update",
                        "value": {},
                    }
                ]
            }
        ]
    }

    result = parse_incoming_messages(payload)

    assert result == []


def test_handle_malformed_payload():
    payload = {
        "entry": [
            {
                "changes": "invalid",
            }
        ]
    }

    result = parse_incoming_messages(payload)

    assert result == []


def make_messages_payload(message: dict) -> dict:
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
                            "messages": [message],
                        },
                    }
                ]
            }
        ],
    }


def test_parse_carousel_button_tap():
    payload = make_messages_payload(
        {
            "context": {"from": "15550001111", "id": "wamid.carousel123"},
            "from": "21612345678",
            "from_user_id": "TN.123",
            "id": "wamid.tap123",
            "timestamp": "1796142888",
            "type": "button",
            "button": {
                "payload": "product:36d970b5-dab1-4eed-98e7-ae2704bf35db",
                "text": "Select",
            },
        }
    )

    assert parse_incoming_messages(payload) == [
        IncomingWhatsAppMessage(
            message_id="wamid.tap123",
            sender_whatsapp_id="21612345678",
            text="Select",
            contact_name="Sarah",
            button_payload="product:36d970b5-dab1-4eed-98e7-ae2704bf35db",
            context_message_id="wamid.carousel123",
        )
    ]


def test_parse_button_tap_without_context():
    payload = make_messages_payload(
        {
            "from": "21612345678",
            "id": "wamid.tap123",
            "type": "button",
            "button": {"payload": "product:abc", "text": "Select"},
        }
    )

    result = parse_incoming_messages(payload)

    assert result[0].button_payload == "product:abc"
    assert result[0].context_message_id is None


def test_ignore_button_without_payload():
    payload = make_messages_payload(
        {
            "from": "21612345678",
            "id": "wamid.tap123",
            "type": "button",
            "button": {"text": "Select"},
        }
    )

    assert parse_incoming_messages(payload) == []


def test_reply_button_tap_is_read_with_its_context():
    payload = make_messages_payload(
        {
            "context": {"from": "15550001111", "id": "wamid.summary"},
            "from": "21612345678",
            "id": "wamid.tap123",
            "type": "interactive",
            "interactive": {
                "type": "button_reply",
                "button_reply": {"id": "checkout_confirm:tok", "title": "Confirmer / Confirm"},
            },
        }
    )

    [message] = parse_incoming_messages(payload)

    assert message.button_payload == "checkout_confirm:tok"
    assert message.text == "Confirmer / Confirm"
    assert message.context_message_id == "wamid.summary"


@pytest.mark.parametrize(
    "interactive",
    [
        {"type": "list_reply", "list_reply": {"id": "x", "title": "X"}},
        {"type": "button_reply", "button_reply": {"title": "No id"}},
        {"type": "button_reply", "button_reply": "bad"},
    ],
)
def test_other_or_malformed_interactive_messages_are_ignored(interactive):
    payload = make_messages_payload(
        {"from": "21612345678", "id": "wamid.tap123", "type": "interactive", "interactive": interactive}
    )

    assert parse_incoming_messages(payload) == []


def test_text_reply_keeps_context_message_id():
    payload = make_messages_payload(
        {
            "context": {"from": "15550001111", "id": "wamid.previous"},
            "from": "21612345678",
            "id": "wamid.text123",
            "type": "text",
            "text": {"body": "Does it come in M?"},
        }
    )

    result = parse_incoming_messages(payload)

    assert result[0].text == "Does it come in M?"
    assert result[0].button_payload is None
    assert result[0].context_message_id == "wamid.previous"


def test_parse_failed_statuses_without_recipient_details():
    payload = {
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
                                        {
                                            "code": 131047,
                                            "title": "Re-engagement message",
                                        }
                                    ],
                                },
                                {"id": "wamid.read", "status": "read"},
                            ]
                        },
                    }
                ]
            }
        ]
    }

    assert parse_failed_statuses(payload) == [
        FailedDeliveryStatus(
            message_id="wamid.failed",
            error_codes=(131047,),
            error_titles=("Re-engagement message",),
        )
    ]


def test_parse_failed_statuses_handles_malformed_payloads():
    assert parse_failed_statuses({"entry": "invalid"}) == []
    assert parse_failed_statuses(
        {"entry": [{"changes": [{"field": "messages", "value": {"statuses": "x"}}]}]}
    ) == []
    assert parse_failed_statuses(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "statuses": [
                                    {"id": "wamid.1", "status": "failed", "errors": None}
                                ]
                            },
                        }
                    ]
                }
            ]
        }
    ) == [FailedDeliveryStatus("wamid.1", (), ())]
