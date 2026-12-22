
from decimal import Decimal, InvalidOperation
from typing import Any


MAX_CAPTION_LENGTH = 1024


def _unique_variant_values(
    variants: list[dict[str, Any]],
    field: str,
    limit: int = 5,
) -> str | None:
    """Return unique, non-empty values from matching variants."""

    values = []
    seen = set()

    for variant in variants:
        value = variant.get(field)

        if not isinstance(value, str) or not value.strip():
            continue

        value = value.strip()

        if value.casefold() not in seen:
            seen.add(value.casefold())
            values.append(value)

    if not values:
        return None

    result = ", ".join(values[:limit])

    if len(values) > limit:
        result += ", and more"

    return result


def _format_variant_price(
    variants: list[dict[str, Any]],
) -> str | None:
    """Return a price only when all matching variant prices are verified."""

    if not variants:
        return None

    prices = []

    for variant in variants:
        raw_price = variant.get("price")

        if raw_price is None:
            return None

        if variant.get("price_is_demo") is not False:
            return "Price: not confirmed"

        try:
            price = Decimal(str(raw_price))
        except (InvalidOperation, ValueError):
            return None

        prices.append(price)

    if not prices:
        return None

    unique_prices = sorted(set(prices))

    def format_price(price: Decimal) -> str:
        return format(price.normalize(), "f")

    if len(unique_prices) == 1:
        return f"Catalog price: {format_price(unique_prices[0])}"

    return (
        f"Catalog price range: "
        f"{format_price(unique_prices[0])} - "
        f"{format_price(unique_prices[-1])}"
    )


def build_product_caption(
    product: dict[str, Any],
) -> str | None:
    """Build a WhatsApp image caption from catalog product data."""

    name = product.get("name")

    if not isinstance(name, str) or not name.strip():
        return None

    description = product.get("description")

    if not isinstance(description, str):
        description = ""

    description = " ".join(description.split())

    variants = product.get("variants", [])

    if not isinstance(variants, list):
        variants = []

    variants = [
        variant
        for variant in variants
        if isinstance(variant, dict)
    ]

    lines = [name.strip()]

    if description:
        lines.extend(["", description[:300].rstrip()])

    colors = _unique_variant_values(variants, "color")
    sizes = _unique_variant_values(variants, "size")

    if colors:
        lines.append(f"Colors: {colors}")

    if sizes:
        lines.append(f"Sizes: {sizes}")

    price = _format_variant_price(variants)

    if price:
        lines.append(price)

    caption = "\n".join(lines)

    if len(caption) > MAX_CAPTION_LENGTH:
        caption = caption[:MAX_CAPTION_LENGTH - 3].rstrip() + "..."

    return caption
