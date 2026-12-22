
from dataclasses import dataclass


@dataclass(frozen=True)
class IncomingWhatsAppMessage:
    message_id: str
    sender_whatsapp_id: str
    text: str
    contact_name: str | None = None
    button_payload: str | None = None
    context_message_id: str | None = None
    unsupported_type: str | None = None


# Messages the agent cannot read. They get a fixed reply instead of an
# agent answer; reactions are deliberately not listed and stay ignored.
UNSUPPORTED_MESSAGE_TYPES = frozenset(
    {
        "image",
        "audio",
        "video",
        "document",
        "sticker",
        "location",
        "contacts",
        "unsupported",
    }
)


@dataclass(frozen=True)
class FailedDeliveryStatus:
    message_id: str
    error_codes: tuple[int, ...]
    error_titles: tuple[str, ...]


def parse_failed_statuses(payload: dict) -> list[FailedDeliveryStatus]:
    """Extract failed delivery statuses, without recipient details."""

    failed_statuses = []
    entries = payload.get("entry", [])

    if not isinstance(entries, list):
        return failed_statuses

    values = [
        change["value"]
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("changes"), list)
        for change in entry["changes"]
        if isinstance(change, dict)
        and change.get("field") == "messages"
        and isinstance(change.get("value"), dict)
    ]

    for value in values:
        statuses = value.get("statuses", [])

        if not isinstance(statuses, list):
            continue

        for status in statuses:
            if not isinstance(status, dict) or status.get("status") != "failed":
                continue

            errors = [
                error
                for error in status.get("errors") or []
                if isinstance(error, dict)
            ]

            failed_statuses.append(
                FailedDeliveryStatus(
                    message_id=str(status.get("id")),
                    error_codes=tuple(
                        error["code"]
                        for error in errors
                        if isinstance(error.get("code"), int)
                    ),
                    error_titles=tuple(
                        error["title"]
                        for error in errors
                        if isinstance(error.get("title"), str)
                    ),
                )
            )

    return failed_statuses


def parse_incoming_messages(
    payload: dict,
) -> list[IncomingWhatsAppMessage]:
    """Extract incoming messages from a Meta WhatsApp webhook.

    Text and button messages are read normally; other customer messages,
    such as photos or voice notes, are marked with unsupported_type.
    """

    parsed_messages = []

    entries = payload.get("entry", [])

    if not isinstance(entries, list):
        return parsed_messages

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        changes = entry.get("changes", [])

        if not isinstance(changes, list):
            continue

        for change in changes:
            if not isinstance(change, dict):
                continue

            if change.get("field") != "messages":
                continue

            value = change.get("value", {})

            if not isinstance(value, dict):
                continue

            contact_names = {}

            contacts = value.get("contacts", [])

            if isinstance(contacts, list):
                for contact in contacts:
                    if not isinstance(contact, dict):
                        continue

                    whatsapp_id = contact.get("wa_id")
                    profile = contact.get("profile", {})

                    if (
                        isinstance(whatsapp_id, str)
                        and isinstance(profile, dict)
                        and isinstance(profile.get("name"), str)
                    ):
                        contact_names[whatsapp_id] = profile["name"]

            messages = value.get("messages", [])

            if not isinstance(messages, list):
                continue

            for message in messages:
                if not isinstance(message, dict):
                    continue

                message_type = message.get("type")
                button_payload = None
                unsupported_type = None

                if message_type == "text":
                    text_data = message.get("text", {})

                    if not isinstance(text_data, dict):
                        continue

                    message_text = text_data.get("body")

                # Carousel quick-reply taps arrive as "button" messages
                # (verified live on v25.0), not as interactive button_reply.
                elif message_type == "button":
                    button = message.get("button", {})

                    if not isinstance(button, dict):
                        continue

                    message_text = button.get("text")
                    button_payload = button.get("payload")

                    if not isinstance(button_payload, str) or not button_payload:
                        continue

                # Reply buttons, such as Confirm under a checkout summary.
                elif message_type == "interactive":
                    interactive = message.get("interactive", {})
                    reply = (
                        interactive.get("button_reply")
                        if isinstance(interactive, dict)
                        and interactive.get("type") == "button_reply"
                        else None
                    )

                    if not isinstance(reply, dict):
                        continue

                    message_text = reply.get("title")
                    button_payload = reply.get("id")

                    if not isinstance(button_payload, str) or not button_payload:
                        continue

                elif message_type in UNSUPPORTED_MESSAGE_TYPES:
                    unsupported_type = message_type
                    media = message.get(message_type)
                    caption = media.get("caption") if isinstance(media, dict) else None
                    message_text = (
                        caption
                        if isinstance(caption, str) and caption.strip()
                        else f"[{message_type}]"
                    )

                else:
                    continue

                message_id = message.get("id")
                sender_id = message.get("from")

                context = message.get("context")
                context_message_id = (
                    context.get("id") if isinstance(context, dict) else None
                )

                if not isinstance(context_message_id, str):
                    context_message_id = None

                if not all(
                    isinstance(item, str) and item.strip()
                    for item in (message_id, sender_id, message_text)
                ):
                    continue

                parsed_messages.append(
                    IncomingWhatsAppMessage(
                        message_id=message_id,
                        sender_whatsapp_id=sender_id,
                        text=message_text,
                        contact_name=contact_names.get(sender_id),
                        button_payload=button_payload,
                        context_message_id=context_message_id,
                        unsupported_type=unsupported_type,
                    )
                )

    return parsed_messages
