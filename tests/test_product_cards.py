from uuid import UUID

from app.utils.product_cards import (
    MAX_CARD_BODY_LENGTH,
    MAX_CAROUSEL_CARDS,
    _card_body,
    build_product_carousel,
    parse_product_button_payload,
    select_carousel_products,
)


def make_product(
    product_id: str = "3f6c2a9e-8b1d-4c57-9e0a-1d2b3c4d5e6f",
    name: str = "Satin Midi Dress",
    images: list[str] | None = None,
    variants: list[dict] | None = None,
) -> dict:
    return {
        "id": product_id,
        "name": name,
        "images": ["https://cdn.example.com/dress.jpg"] if images is None else images,
        "variants": variants or [],
    }


def test_carousel_matches_verified_payload_shape():
    products = [
        make_product(product_id="id-1", name="First Dress"),
        make_product(product_id="id-2", name="Second Dress"),
    ]

    carousel = build_product_carousel("Here you go!", products)

    assert carousel["type"] == "carousel"
    assert carousel["body"] == {"text": "Here you go!"}

    cards = carousel["action"]["cards"]
    assert [card["card_index"] for card in cards] == [0, 1]

    assert cards[1] == {
        "card_index": 1,
        "type": "cta_url",
        "header": {
            "type": "image",
            "image": {"link": "https://cdn.example.com/dress.jpg"},
        },
        "body": {"text": "*Second Dress*"},
        "action": {
            "buttons": [
                {
                    "type": "quick_reply",
                    "quick_reply": {"id": "product:id-2", "title": "I like this one"},
                }
            ]
        },
    }


def test_card_uses_variant_image_when_product_has_none():
    product = make_product(
        images=[],
        variants=[{"images": ["https://cdn.example.com/variant.jpg"]}],
    )

    card = build_product_carousel("Body", [product, product])["action"]["cards"][0]

    assert card["header"]["image"]["link"] == "https://cdn.example.com/variant.jpg"


def test_card_name_drops_subtitle_after_separator():
    product = make_product(
        name="1 Carat Moissanite 925 Sterling Silver Ring — Minimalist Solitaire"
    )

    card = build_product_carousel("Body", [product, product])["action"]["cards"][0]

    assert card["body"]["text"] == "*1 Carat Moissanite 925 Sterling Silver Ring*"


def test_card_name_keeps_short_prefix_before_separator():
    product = make_product(name="T-Shirt - Cotton Basic")

    card = build_product_carousel("Body", [product, product])["action"]["cards"][0]

    assert card["body"]["text"] == "*T-Shirt - Cotton Basic*"


def test_card_hides_unconfirmed_prices():
    product = make_product(
        variants=[
            {"price": "49.90", "price_is_demo": False},
            {"price": "59.90", "price_is_demo": True},
        ]
    )

    card = build_product_carousel("Body", [product, product])["action"]["cards"][0]

    assert card["body"]["text"] == "*Satin Midi Dress*"


def test_card_shows_confirmed_price():
    product = make_product(
        variants=[
            {"price": "49.90", "price_is_demo": False},
            {"price": "49.90", "price_is_demo": False},
        ]
    )

    card = build_product_carousel("Body", [product, product])["action"]["cards"][0]

    assert card["body"]["text"] == "*Satin Midi Dress*\nCatalog price: 49.9"


def test_select_carousel_products_skips_products_without_image_or_id():
    with_image = make_product(product_id="id-1")
    without_image = make_product(product_id="id-2", images=[])
    without_id = make_product(product_id="")

    selected = select_carousel_products([without_image, with_image, without_id])

    assert selected == [with_image]


def test_select_carousel_products_caps_card_count():
    products = [make_product(product_id=f"id-{index}") for index in range(12)]

    selected = select_carousel_products(products)

    assert len(selected) == MAX_CAROUSEL_CARDS
    assert selected[0]["id"] == "id-0"


def test_parse_product_button_payload():
    product_id = "36d970b5-dab1-4eed-98e7-ae2704bf35db"

    assert parse_product_button_payload(f"product:{product_id}") == UUID(product_id)
    assert parse_product_button_payload(product_id) is None
    assert parse_product_button_payload("product:not-a-uuid") is None
    assert parse_product_button_payload("product:") is None


def test_card_lists_all_colors_of_the_product():
    product = {**make_product(), "colors": ["Black", "Gray", "Khaki"]}

    assert _card_body(product).endswith("\nColors: Black, Gray, Khaki")
    assert _card_body({**make_product(), "colors": ["Black"]}).endswith("\nColor: Black")
    assert "Color" not in _card_body(make_product())


def test_color_line_is_shortened_to_the_card_limit():
    product = {
        **make_product(name="X" * 100),
        "colors": ["Black", "Beige", "Dark Green", "Fuchsia Pink", "Light Blue", "White", "Navy"],
        "variants": [{"price": "50.59", "price_is_demo": False}],
    }

    body = _card_body(product)

    assert len(body) <= MAX_CARD_BODY_LENGTH
    assert body.split("\n")[-1].startswith("Colors: Black")
    assert body.endswith(" +" + body.rsplit("+", 1)[1])
