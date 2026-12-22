import secrets
from datetime import timedelta
from typing import Any

# Stored as "interactive" messages, told apart by their metadata kind.
CHECKOUT_CONFIRMATION_KIND = "checkout_confirmation"
CHECKOUT_REPLY_KIND = "checkout_reply"

CONFIRM_ACTION = "confirm"
CANCEL_ACTION = "cancel"
BUTTON_PREFIX = "checkout_"
CONFIRMATION_TTL = timedelta(minutes=30)

# WhatsApp limits: 20 characters per button title, 1024 for the body.
CONFIRM_TITLE = "Confirmer / Confirm"
CANCEL_TITLE = "Annuler / Cancel"
MAX_BODY_LENGTH = 1024

BODY_HEADER = "Récapitulatif de commande / Order summary"
BODY_FOOTER = (
    "Paiement à la livraison / Payment on delivery\n\n"
    "Appuyez sur Confirmer pour passer la commande (valable 30 minutes).\n"
    "Tap Confirm to place the order (valid for 30 minutes)."
)

ADDRESS_FIELDS = (
    "full_name",
    "phone",
    "address_line1",
    "address_line2",
    "city",
    "postal_code",
    "country",
)


def new_confirmation_token() -> str:
    return secrets.token_urlsafe(16)


def parse_checkout_button(button_id: str | None) -> tuple[str, str] | None:
    """Return (action, token) for a checkout button ID, otherwise None."""

    if not button_id or not button_id.startswith(BUTTON_PREFIX):
        return None

    action, _, token = button_id.removeprefix(BUTTON_PREFIX).partition(":")

    if action not in (CONFIRM_ACTION, CANCEL_ACTION) or not token:
        return None

    return action, token


def build_confirmation_body(checkout: dict[str, Any]) -> str:
    """Describe exactly what Confirm will order, within WhatsApp's limit."""

    item_lines = [_item_line(item) for item in checkout["items"]]
    address = ", ".join(
        str(checkout["shipping_address"][field])
        for field in ADDRESS_FIELDS
        if checkout["shipping_address"].get(field)
    )
    totals = (
        f"Livraison / Delivery: {checkout['shipping_fee']}\n"
        f"Total: {checkout['total']}\n"
        f"Adresse / Address: {address}"
    )

    shown = len(item_lines)

    while True:
        lines = item_lines[:shown]

        if shown < len(item_lines):
            lines.append(f"+{len(item_lines) - shown} ...")

        body = "\n\n".join(
            [BODY_HEADER, "\n".join(lines), totals, BODY_FOOTER]
        )

        if len(body) <= MAX_BODY_LENGTH or shown == 0:
            return body[:MAX_BODY_LENGTH]

        shown -= 1


def build_checkout_confirmation(
    checkout: dict[str, Any],
    token: str,
) -> dict[str, Any]:
    return {
        "type": "button",
        "body": {"text": build_confirmation_body(checkout)},
        "action": {
            "buttons": [
                _button(CONFIRM_ACTION, token, CONFIRM_TITLE),
                _button(CANCEL_ACTION, token, CANCEL_TITLE),
            ]
        },
    }


def _button(action: str, token: str, title: str) -> dict[str, Any]:
    return {
        "type": "reply",
        "reply": {"id": f"{BUTTON_PREFIX}{action}:{token}", "title": title},
    }


def _item_line(item: dict[str, Any]) -> str:
    name = item["product_name"]

    if item.get("variant_description"):
        name += f" ({item['variant_description']})"

    return f"- {item['quantity']} x {name}: {item['line_total']}"
