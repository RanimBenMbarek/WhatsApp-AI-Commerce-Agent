
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.exceptions.order import (
    CheckoutNotConfirmedError,
    DemoCatalogDataError,
)
from app.models.order import (
    Order,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
)
from app.services.order_service import OrderService

@pytest.fixture
def setup_order_service():
    """Create an OrderService with mocked database dependencies."""
    db = MagicMock()
    service = OrderService(db)

    service.cart_repository = MagicMock()
    service.order_repository = MagicMock()

    customer_id = uuid4()

    variant = SimpleNamespace(
        id=uuid4(),
        is_active=True,
        product=SimpleNamespace(
            name="Test Dress",
            status="active",
        ),
        sku="DRESS-001",
        size="M",
        color="Black",
        price=Decimal("10.00"),
        price_is_demo=False,
        stock_is_demo=False,
        stock_quantity=10,
    )

    item = SimpleNamespace(
        variant_id=variant.id,
        variant=variant,
        quantity=2,
    )

    cart = SimpleNamespace(
        items=[item],
        status="active",
    )

    service.cart_repository.get_active_cart_for_customer.return_value = cart

    def create_order_side_effect(order):
        # Simulate the ID assigned by the database when the order is flushed.
        order.id = uuid4()

    service.order_repository.create.side_effect = create_order_side_effect

    service.order_repository.get_by_id.side_effect = (
        lambda order_id, requested_customer_id: (
            service.order_repository.create.call_args.args[0]
            if requested_customer_id == customer_id
            else None
        )
    )

    return SimpleNamespace(
        db=db,
        service=service,
        customer_id=customer_id,
        variant=variant,
        item=item,
        cart=cart,
    )


def valid_shipping_address():
    return {
        "full_name": "Test Customer",
        "phone": "+33123456789",
        "address_line1": "10 Test Street",
        "city": "Paris",
        "country": "France",
    }


def create_order(context, **overrides):
    arguments = {
        "customer_id": context.customer_id,
        "shipping_address": valid_shipping_address(),
        "shipping_fee": Decimal("5.00"),
        "confirmed": True,
    }
    arguments.update(overrides)

    return context.service.create_order_from_cart(**arguments)


def test_payment_method_defaults_to_on_delivery(setup_order_service):
    context = setup_order_service

    order = create_order(context)

    assert order.payment_method == PaymentMethod.ON_DELIVERY
    assert order.payment_status == PaymentStatus.UNPAID
    assert order.status == OrderStatus.PENDING


def test_by_card_payment_method_is_accepted(setup_order_service):
    context = setup_order_service

    order = create_order(
        context,
        payment_method=PaymentMethod.BY_CARD,
    )

    assert order.payment_method == PaymentMethod.BY_CARD
    # Selecting card does not mean that payment has succeeded.
    assert order.payment_status == PaymentStatus.UNPAID


def test_invalid_payment_method_is_rejected(setup_order_service):
    context = setup_order_service

    with pytest.raises(ValueError, match="Invalid payment method"):
        create_order(context, payment_method="bitcoin")

    context.service.cart_repository.get_active_cart_for_customer.assert_not_called()
    context.db.commit.assert_not_called()


def test_checkout_requires_explicit_confirmation(setup_order_service):
    context = setup_order_service

    with pytest.raises(CheckoutNotConfirmedError):
        create_order(context, confirmed=False)

    context.service.cart_repository.get_active_cart_for_customer.assert_not_called()
    context.service.order_repository.create.assert_not_called()
    context.db.commit.assert_not_called()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("price_is_demo", True),
        ("stock_is_demo", True),
    ],
)
def test_demo_catalog_data_prevents_order_creation(
    setup_order_service,
    field,
    value,
):
    context = setup_order_service
    setattr(context.variant, field, value)

    with pytest.raises(DemoCatalogDataError):
        create_order(context)

    context.service.order_repository.create.assert_not_called()
    context.db.commit.assert_not_called()
    context.db.rollback.assert_called_once()


def test_successful_checkout_creates_order_and_converts_cart(
    setup_order_service,
):
    context = setup_order_service

    order = create_order(context)

    assert order.customer_id == context.customer_id
    assert order.subtotal == Decimal("20.00")
    assert order.shipping_fee == Decimal("5.00")
    assert order.total == Decimal("25.00")
    assert order.shipping_address == valid_shipping_address()

    context.service.order_repository.create.assert_called_once_with(order)
    context.service.order_repository.add_items.assert_called_once()

    saved_items = context.service.order_repository.add_items.call_args.args[0]
    assert len(saved_items) == 1
    assert saved_items[0].product_name == "Test Dress"
    assert saved_items[0].sku == "DRESS-001"
    assert saved_items[0].quantity == 2
    assert saved_items[0].unit_price == Decimal("10.00")
    assert saved_items[0].line_total == Decimal("20.00")

    assert context.cart.status == "converted"
    context.db.commit.assert_called_once()
    context.db.rollback.assert_not_called()


def test_invoice_failure_does_not_undo_created_order(setup_order_service):
    context = setup_order_service
    invoice_service = MagicMock()
    invoice_service.generate_invoice_pdf.side_effect = RuntimeError(
        "PDF generation failed"
    )

    result = context.service.create_order_with_invoice(
        customer_id=context.customer_id,
        shipping_address=valid_shipping_address(),
        shipping_fee=Decimal("5.00"),
        confirmed=True,
        invoice_service=invoice_service,
    )

    assert result.order is not None
    assert result.order.total == Decimal("25.00")
    assert result.invoice_pdf is None
    assert result.invoice_error == "Invoice generation failed."

    # Order creation committed before invoice generation was attempted.
    context.db.commit.assert_called_once()
    context.db.rollback.assert_not_called()
    invoice_service.generate_invoice_pdf.assert_called_once_with(
        order_id=result.order.id,
        customer_id=context.customer_id,
    )

def test_checkout_preview_calculates_totals_without_writing(
    setup_order_service,
):
    context = setup_order_service

    preview = context.service.preview_checkout(
        customer_id=context.customer_id,
        shipping_address=valid_shipping_address(),
        shipping_fee=Decimal("5.00"),
    )

    assert preview.subtotal == Decimal("20.00")
    assert preview.shipping_fee == Decimal("5.00")
    assert preview.total == Decimal("25.00")
    assert preview.payment_method.value == "on_delivery"
    assert preview.requires_price_verification is False
    assert preview.requires_stock_verification is False
    assert len(preview.items) == 1
    assert preview.items[0].quantity == 2

    context.service.order_repository.create.assert_not_called()
    context.service.order_repository.add_items.assert_not_called()
    context.db.commit.assert_not_called()


def test_checkout_preview_flags_demo_price_and_stock(
    setup_order_service,
):
    context = setup_order_service
    context.variant.price_is_demo = True
    context.variant.stock_is_demo = True

    preview = context.service.preview_checkout(
        customer_id=context.customer_id,
        shipping_address=valid_shipping_address(),
        shipping_fee=Decimal("5.00"),
    )

    assert preview.requires_price_verification is True
    assert preview.requires_stock_verification is True

    context.service.order_repository.create.assert_not_called()
    context.db.commit.assert_not_called()


def test_checkout_preview_accepts_card_payment(
    setup_order_service,
):
    context = setup_order_service

    preview = context.service.preview_checkout(
        customer_id=context.customer_id,
        shipping_address=valid_shipping_address(),
        shipping_fee=Decimal("5.00"),
        payment_method="by_card",
    )

    assert preview.payment_method.value == "by_card"
    context.db.commit.assert_not_called()


def test_checkout_preview_rejects_invalid_payment_method(
    setup_order_service,
):
    context = setup_order_service

    with pytest.raises(ValueError, match="Invalid payment method"):
        context.service.preview_checkout(
            customer_id=context.customer_id,
            shipping_address=valid_shipping_address(),
            shipping_fee=Decimal("5.00"),
            payment_method="bitcoin",
        )

    context.service.order_repository.create.assert_not_called()
    context.db.commit.assert_not_called()
