
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.exceptions.cart import (
    CartNotFoundError,
    InsufficientStockError,
    InvalidQuantityError,
    VariantUnavailableError,
)
from app.services.cart_service import CartService


@pytest.fixture
def setup_service():
    db = MagicMock()
    service = CartService(db)
    service.cart_repository = MagicMock()
    return service, db, service.cart_repository


def make_variant(
    *,
    is_active=True,
    product_status="active",
    stock_quantity=10,
    stock_is_demo=False,
):
    return SimpleNamespace(
        id=uuid4(),
        is_active=is_active,
        product=SimpleNamespace(status=product_status),
        stock_quantity=stock_quantity,
        stock_is_demo=stock_is_demo,
    )


def make_cart(*items):
    return SimpleNamespace(
        id=uuid4(),
        status="active",
        items=list(items),
    )


def test_add_item_creates_cart_and_adds_variant(setup_service):
    service, db, repo = setup_service
    customer_id = uuid4()
    variant = make_variant()
    cart = make_cart()

    repo.get_variant_by_id.return_value = variant
    repo.get_active_cart_for_customer.side_effect = [None, cart]
    repo.create_active_cart.return_value = cart
    repo.get_item_by_variant.return_value = None

    result = service.add_item(customer_id, variant.id, 2)

    assert result is cart
    repo.create_active_cart.assert_called_once_with(customer_id)
    repo.add_item.assert_called_once_with(cart.id, variant.id, 2)
    db.commit.assert_called_once()
    db.rollback.assert_not_called()


def test_adding_existing_variant_increases_quantity(setup_service):
    service, db, repo = setup_service
    customer_id = uuid4()
    variant = make_variant()
    existing_item = SimpleNamespace(quantity=2)
    cart = make_cart(existing_item)

    repo.get_variant_by_id.return_value = variant
    repo.get_active_cart_for_customer.return_value = cart
    repo.get_item_by_variant.return_value = existing_item

    result = service.add_item(customer_id, variant.id, 3)

    assert result is cart
    repo.update_item_quantity.assert_called_once_with(existing_item, 5)
    repo.add_item.assert_not_called()
    db.commit.assert_called_once()


def test_add_item_rejects_zero_quantity(setup_service):
    service, db, repo = setup_service

    with pytest.raises(InvalidQuantityError):
        service.add_item(uuid4(), uuid4(), 0)

    repo.get_variant_by_id.assert_not_called()
    db.commit.assert_not_called()


def test_add_item_rejects_inactive_variant(setup_service):
    service, db, repo = setup_service
    variant = make_variant(is_active=False)
    repo.get_variant_by_id.return_value = variant

    with pytest.raises(VariantUnavailableError):
        service.add_item(uuid4(), variant.id, 1)

    db.rollback.assert_called_once()
    db.commit.assert_not_called()


def test_add_item_rejects_inactive_product(setup_service):
    service, db, repo = setup_service
    variant = make_variant(product_status="draft")
    repo.get_variant_by_id.return_value = variant

    with pytest.raises(VariantUnavailableError):
        service.add_item(uuid4(), variant.id, 1)

    db.rollback.assert_called_once()


def test_add_item_rejects_quantity_above_verified_stock(setup_service):
    service, db, repo = setup_service
    customer_id = uuid4()
    variant = make_variant(stock_quantity=3, stock_is_demo=False)
    cart = make_cart()

    repo.get_variant_by_id.return_value = variant
    repo.get_active_cart_for_customer.return_value = cart
    repo.get_item_by_variant.return_value = None

    with pytest.raises(InsufficientStockError):
        service.add_item(customer_id, variant.id, 4)

    repo.add_item.assert_not_called()
    db.rollback.assert_called_once()
    db.commit.assert_not_called()


def test_add_item_does_not_treat_demo_stock_as_verified(setup_service):
    service, db, repo = setup_service
    customer_id = uuid4()
    variant = make_variant(stock_quantity=0, stock_is_demo=True)
    cart = make_cart()

    repo.get_variant_by_id.return_value = variant
    repo.get_active_cart_for_customer.side_effect = [cart, cart]
    repo.get_item_by_variant.return_value = None

    result = service.add_item(customer_id, variant.id, 2)

    assert result is cart
    repo.add_item.assert_called_once_with(cart.id, variant.id, 2)
    db.commit.assert_called_once()


def test_update_item_quantity(setup_service):
    service, db, repo = setup_service
    customer_id = uuid4()
    variant = make_variant(stock_quantity=10)
    item = SimpleNamespace(id=uuid4(), variant=variant, quantity=2)
    cart = make_cart(item)

    repo.get_active_cart_for_customer.return_value = cart

    result = service.update_item_quantity(customer_id, item.id, 4)

    assert result is cart
    repo.update_item_quantity.assert_called_once_with(item, 4)
    db.commit.assert_called_once()


def test_update_rejects_item_not_in_customers_cart(setup_service):
    service, db, repo = setup_service
    customer_id = uuid4()
    cart = make_cart()

    repo.get_active_cart_for_customer.return_value = cart

    with pytest.raises(CartNotFoundError):
        service.update_item_quantity(customer_id, uuid4(), 2)

    repo.update_item_quantity.assert_not_called()
    db.rollback.assert_called_once()


def test_remove_item(setup_service):
    service, db, repo = setup_service
    customer_id = uuid4()
    item = SimpleNamespace(id=uuid4())
    cart = make_cart(item)

    repo.get_active_cart_for_customer.return_value = cart

    result = service.remove_item(customer_id, item.id)

    assert result is cart
    repo.remove_item.assert_called_once_with(item)
    db.commit.assert_called_once()


def test_remove_rejects_item_not_in_customers_cart(setup_service):
    service, db, repo = setup_service
    customer_id = uuid4()
    cart = make_cart()

    repo.get_active_cart_for_customer.return_value = cart

    with pytest.raises(CartNotFoundError):
        service.remove_item(customer_id, uuid4())

    repo.remove_item.assert_not_called()
    db.rollback.assert_called_once()
