from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.exceptions.order import DemoCatalogDataError, OrderQuantityLimitError
from app.scripts.import_verified_catalog import VerifiedVariant, read_csv
from app.services.order_service import MAX_ORDER_LINE_QUANTITY, OrderService

REQUIRED_SETTINGS = {
    "supabase_url": "https://example.invalid",
    "supabase_service_role_key": "test",
    "database_url": "postgresql://test",
    "openai_api_key": "test",
}


def make_settings(**values):
    return Settings(_env_file=None, **REQUIRED_SETTINGS, **values)


@pytest.mark.parametrize("fee", ["0", "7", "7.5", "7.50"])
def test_valid_shipping_fees_are_accepted(fee):
    assert make_settings(shipping_fee=fee).shipping_fee == Decimal(fee)


@pytest.mark.parametrize("fee", ["-1", "7.555", "NaN", "Infinity"])
def test_invalid_shipping_fees_stop_startup(fee):
    with pytest.raises(ValidationError, match="(?i)shipping_fee"):
        make_settings(shipping_fee=fee)


def test_shipping_fee_is_optional_and_orders_are_disabled_by_default():
    settings = make_settings()

    assert settings.shipping_fee is None
    assert settings.orders_enabled is False


def write_csv(tmp_path, content, encoding="utf-8"):
    path = tmp_path / "catalog.csv"
    path.write_text(content, encoding=encoding)
    return path


def test_valid_csv_is_parsed(tmp_path):
    path = write_csv(tmp_path, "sku,price,stock_quantity\nA-1,49.90,3\n B-2 , 10 ,0\n")

    assert read_csv(path) == (
        [
            VerifiedVariant("A-1", Decimal("49.90"), 3),
            VerifiedVariant("B-2", Decimal("10"), 0),
        ],
        [],
    )


def test_excel_byte_order_mark_is_accepted(tmp_path):
    path = write_csv(tmp_path, "sku,price,stock_quantity\nA-1,49.90,3\n", encoding="utf-8-sig")

    rows, errors = read_csv(path)

    assert errors == [] and rows[0].sku == "A-1"


def test_missing_columns_are_reported(tmp_path):
    path = write_csv(tmp_path, "sku,price\nA-1,49.90\n")

    assert read_csv(path) == ([], ["The header must contain: sku, price, stock_quantity."])


def test_every_invalid_row_is_reported_with_its_line(tmp_path):
    path = write_csv(
        tmp_path,
        "sku,price,stock_quantity\n"
        "A-1,49.90,3\n"
        ",10,1\n"
        "A-1,12,1\n"
        "B-2,0,1\n"
        "C-3,9.999,1\n"
        "D-4,abc,1\n"
        "E-5,10,-1\n"
        "F-6,10,2.5\n",
    )

    rows, errors = read_csv(path)

    assert rows == [VerifiedVariant("A-1", Decimal("49.90"), 3)]
    assert errors == [
        "Line 3: SKU is missing.",
        "Line 4: SKU A-1 appears more than once.",
        "Line 5: price must be above 0 with at most 2 decimals.",
        "Line 6: price must be above 0 with at most 2 decimals.",
        "Line 7: price must be above 0 with at most 2 decimals.",
        "Line 8: stock_quantity must be a whole number, 0 or more.",
        "Line 9: stock_quantity must be a whole number, 0 or more.",
    ]


def test_empty_file_is_reported(tmp_path):
    path = write_csv(tmp_path, "sku,price,stock_quantity\n")

    assert read_csv(path) == ([], ["The file has no data rows."])


ADDRESS = {
    "full_name": "Test",
    "phone": "+21600000000",
    "address_line1": "1 Test Street",
    "city": "Tunis",
    "country": "Tunisia",
}


def order_service_with_cart(quantity, stock_quantity=20):
    service = OrderService(MagicMock())
    service.cart_repository = MagicMock()
    service.order_repository = MagicMock()
    variant = SimpleNamespace(
        id=uuid4(),
        is_active=True,
        product=SimpleNamespace(name="Wrap Dress", status="active"),
        sku="DRESS-1",
        size="M",
        color="Black",
        price=Decimal("10.00"),
        price_is_demo=False,
        stock_is_demo=False,
        stock_quantity=stock_quantity,
    )
    cart = SimpleNamespace(
        items=[SimpleNamespace(variant_id=variant.id, variant=variant, quantity=quantity)],
        status="active",
    )
    service.cart_repository.get_active_cart_for_customer.return_value = cart
    service.order_repository.create.side_effect = lambda order: setattr(order, "id", uuid4())
    service.order_repository.get_by_id.return_value = SimpleNamespace(id=uuid4())
    return service, cart, variant


def test_order_locks_cart_and_variants_and_reduces_stock():
    service, cart, variant = order_service_with_cart(quantity=3, stock_quantity=5)
    customer_id = uuid4()

    service.create_order_from_cart(customer_id, ADDRESS, Decimal("7.00"), confirmed=True)

    service.cart_repository.get_active_cart_for_customer.assert_called_once_with(
        customer_id, lock=True
    )
    service.cart_repository.lock_variants.assert_called_once_with([variant.id])
    assert variant.stock_quantity == 2
    assert cart.status == "converted"
    service.db.commit.assert_called_once()


def test_order_above_stock_is_refused_and_rolled_back():
    service, cart, variant = order_service_with_cart(quantity=3, stock_quantity=2)

    with pytest.raises(DemoCatalogDataError, match="exceeds verified stock"):
        service.create_order_from_cart(uuid4(), ADDRESS, Decimal("7.00"), confirmed=True)

    assert variant.stock_quantity == 2
    assert cart.status == "active"
    service.db.rollback.assert_called_once()
    service.db.commit.assert_not_called()


def test_order_line_above_the_cap_is_refused():
    service, cart, _ = order_service_with_cart(quantity=MAX_ORDER_LINE_QUANTITY + 1)

    with pytest.raises(OrderQuantityLimitError, match=f"maximum of {MAX_ORDER_LINE_QUANTITY}"):
        service.create_order_from_cart(uuid4(), ADDRESS, Decimal("7.00"), confirmed=True)

    assert cart.status == "active"


def test_order_line_at_the_cap_is_accepted():
    service, cart, _ = order_service_with_cart(quantity=MAX_ORDER_LINE_QUANTITY)

    service.create_order_from_cart(uuid4(), ADDRESS, Decimal("7.00"), confirmed=True)

    assert cart.status == "converted"


def test_checkout_preview_also_applies_the_cap():
    service, _, _ = order_service_with_cart(quantity=MAX_ORDER_LINE_QUANTITY + 1)

    with pytest.raises(OrderQuantityLimitError):
        service.preview_checkout(uuid4(), ADDRESS, Decimal("7.00"))
