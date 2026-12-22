from typing import Any
from uuid import UUID

from app.utils.product_captions import _format_variant_price
from app.utils.product_images import get_product_image_url

# messages.message_type is limited by a database check constraint, so
# product interactions are stored as "interactive" with a metadata kind.
PRODUCT_CAROUSEL_KIND = "product_carousel"
PRODUCT_SELECTION_KIND = "product_selection"
REJECTED_PRODUCT_SELECTION_KIND = "rejected_product_selection"

PRODUCT_BUTTON_PREFIX = "product:"
# WhatsApp echoes a quick-reply tap as a customer message, so the title
# is worded as something the customer would say.
PRODUCT_BUTTON_TITLE = "I like this one"

MIN_CAROUSEL_CARDS = 2
MAX_CAROUSEL_CARDS = 10
MAX_CAROUSEL_BODY_LENGTH = 1024
MAX_CARD_NAME_LENGTH = 100
MAX_CARD_BODY_LENGTH = 160

NAME_SUBTITLE_SEPARATORS = (" — ", " – ", " | ", " - ")
MIN_SHORT_NAME_LENGTH = 15


def parse_product_button_payload(payload: str) -> UUID | None:
    """Return the product UUID encoded in a product button payload."""

    if not payload.startswith(PRODUCT_BUTTON_PREFIX):
        return None

    try:
        return UUID(payload.removeprefix(PRODUCT_BUTTON_PREFIX))
    except ValueError:
        return None


def select_carousel_products(
    products: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return the products that can be shown as carousel cards."""

    return [
        product
        for product in products
        if product.get("id") and get_product_image_url(product)
    ][:MAX_CAROUSEL_CARDS]


def build_product_carousel(
    body_text: str,
    products: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build the `interactive` object of a WhatsApp media carousel."""

    return {
        "type": "carousel",
        "body": {"text": body_text},
        "action": {
            "cards": [
                _build_card(index, product)
                for index, product in enumerate(products)
            ]
        },
    }


def _build_card(index: int, product: dict[str, Any]) -> dict[str, Any]:
    # Meta's documented quick-reply carousel example uses "cta_url" as the
    # card type; the live test on v25.0 confirmed this shape is accepted.
    return {
        "card_index": index,
        "type": "cta_url",
        "header": {
            "type": "image",
            "image": {"link": get_product_image_url(product)},
        },
        "body": {"text": _card_body(product)},
        "action": {
            "buttons": [
                {
                    "type": "quick_reply",
                    "quick_reply": {
                        "id": f"{PRODUCT_BUTTON_PREFIX}{product['id']}",
                        "title": PRODUCT_BUTTON_TITLE,
                    },
                }
            ]
        },
    }


def _card_body(product: dict[str, Any]) -> str:
    lines = [f"*{_short_name(product.get('name') or '')}*"]

    variants = [
        variant
        for variant in product.get("variants") or []
        if isinstance(variant, dict)
    ]

    if variants and all(
        variant.get("price_is_demo") is False for variant in variants
    ):
        price = _format_variant_price(variants)

        if price:
            lines.append(price)

    body = "\n".join(lines)
    colors = _colors_line(
        product.get("colors") or [],
        MAX_CARD_BODY_LENGTH - len(body) - 1,
    )

    return f"{body}\n{colors}" if colors else body


def _colors_line(colors: list[str], max_length: int) -> str | None:
    """List the colors, shortening to "+N" so the line fits."""

    label = "Color" if len(colors) == 1 else "Colors"

    for shown in range(len(colors), 0, -1):
        line = f"{label}: {', '.join(colors[:shown])}"

        if shown < len(colors):
            line += f" +{len(colors) - shown}"

        if len(line) <= max_length:
            return line

    return None


def _short_name(name: str) -> str:
    name = " ".join(name.split())

    for separator in NAME_SUBTITLE_SEPARATORS:
        head = name.split(separator)[0]

        if head != name and len(head) >= MIN_SHORT_NAME_LENGTH:
            name = head
            break

    return name[:MAX_CARD_NAME_LENGTH]
