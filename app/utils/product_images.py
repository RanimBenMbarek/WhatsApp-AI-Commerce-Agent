
def _first_valid_image_url(image_urls) -> str | None:
    """Return the first non-empty image URL from a list."""
    if not isinstance(image_urls, list):
        return None

    return next(
        (
            url.strip()
            for url in image_urls
            if isinstance(url, str) and url.strip()
        ),
        None,
    )


def get_product_image_url(product: dict) -> str | None:
    """Get a product image, falling back to its variant images."""
    image_url = _first_valid_image_url(product.get("images"))

    if image_url:
        return image_url

    variants = product.get("variants", [])

    if isinstance(variants, list):
        for variant in variants:
            if not isinstance(variant, dict):
                continue

            image_url = _first_valid_image_url(variant.get("images"))

            if image_url:
                return image_url

    return None

def get_product_image_caption(product: dict) -> str:
    """Build a concise WhatsApp product caption."""

    parts = []

    name = product.get("name")
    if isinstance(name, str) and name.strip():
        parts.append(name.strip())

    variants = product.get("variants", [])

    if isinstance(variants, list) and variants:
        variant = variants[0]

        if isinstance(variant, dict):
            details = []

            color = variant.get("color")
            if isinstance(color, str) and color.strip():
                details.append(f"Color: {color.strip()}")

            size = variant.get("size")
            if isinstance(size, str) and size.strip():
                details.append(f"Size: {size.strip()}")

            if details:
                parts.append(" · ".join(details))

            price = variant.get("price")
            if (
                not variant.get("price_is_demo", True)
                and price is not None
            ):
                parts.append(f"Price: {price}")

    return "\n".join(parts)