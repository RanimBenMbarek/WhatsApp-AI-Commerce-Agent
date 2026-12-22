"""Catalog import, readiness report, and order safeguards on the real database.

Opt-in: RUN_DB_INTEGRATION_TESTS=1. Everything runs inside one outer
transaction that is always rolled back; application commits only release
savepoints, so no catalog, cart, or order data is kept.
"""

import os
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import engine
from app.exceptions.order import DemoCatalogDataError
from app.models import Customer
from app.models.order import Order
from app.models.product_variant import ProductVariant
from app.scripts.catalog_readiness import build_report
from app.scripts.import_verified_catalog import run
from app.services.cart_service import CartService
from app.services.order_service import OrderService

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_INTEGRATION_TESTS") != "1",
    reason="Database integration tests are disabled.",
)

ADDRESS = {
    "full_name": "Readiness Test",
    "phone": "+21600000000",
    "address_line1": "1 Test Street",
    "city": "Tunis",
    "country": "Tunisia",
}


@pytest.fixture
def rolled_back():
    if get_settings().environment.lower() != "development":
        pytest.fail("Database integration tests only run in development.")

    before = persisted_counts()
    connection = engine.connect()
    outer = connection.begin()
    statements = []

    @event.listens_for(connection, "before_cursor_execute")
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    def factory():
        return Session(
            bind=connection,
            join_transaction_mode="create_savepoint",
            autoflush=False,
            expire_on_commit=False,
        )

    yield factory, statements

    outer.rollback()
    connection.close()

    assert persisted_counts() == before


def persisted_counts():
    with Session(engine) as db:
        return db.execute(
            text(
                "select (select count(*) from orders),"
                " (select count(*) from product_variants where not price_is_demo or not stock_is_demo),"
                " (select coalesce(sum(stock_quantity), 0) from product_variants),"
                " (select count(*) from customers where whatsapp_id like 'readiness-%')"
            )
        ).one()


def sample_variants(db, count=2):
    return db.scalars(
        select(ProductVariant).where(ProductVariant.is_active).order_by(ProductVariant.sku).limit(count)
    ).all()


def snapshot(db, skus):
    return {
        variant.sku: (variant.price, variant.stock_quantity, variant.price_is_demo, variant.stock_is_demo)
        for variant in db.scalars(
            select(ProductVariant)
            .where(ProductVariant.sku.in_(skus))
            .execution_options(populate_existing=True)
        )
    }


def test_import_dry_run_apply_and_invalid_file(rolled_back, tmp_path, capsys):
    factory, _ = rolled_back
    with factory() as db:
        first, second = sample_variants(db)
        first.price_is_demo = first.stock_is_demo = True
        second.price_is_demo = second.stock_is_demo = True
        db.commit()
        skus = [first.sku, second.sku]
        before = snapshot(db, skus)
        report_before = build_report(db)["summary"]

    csv_file = tmp_path / "verified.csv"
    csv_file.write_text(f"sku,price,stock_quantity\n{first.sku},49.90,4\n{second.sku},19.00,0\n")

    with factory() as db:
        assert run(csv_file, apply=False, db=db) == 0
    assert "Dry run: 2 variant(s) would be updated. Nothing was written." in capsys.readouterr().out
    with factory() as db:
        assert snapshot(db, skus) == before

    invalid = tmp_path / "invalid.csv"
    invalid.write_text(f"sku,price,stock_quantity\n{first.sku},49.90,4\nNO-SUCH-SKU,10,1\n")
    with factory() as db:
        assert run(invalid, apply=True, db=db) == 1
    assert "SKU NO-SUCH-SKU does not exist in the catalog." in capsys.readouterr().out
    with factory() as db:
        assert snapshot(db, skus) == before

    with factory() as db:
        assert run(csv_file, apply=True, db=db) == 0
    with factory() as db:
        assert snapshot(db, skus) == {
            first.sku: (Decimal("49.90"), 4, False, False),
            second.sku: (Decimal("19.00"), 0, False, False),
        }
        summary = build_report(db)["summary"]
        assert summary["verified"] == report_before["verified"] + 2
        assert summary["orderable"] == report_before["orderable"] + 1
        assert summary["verified_out_of_stock"] == report_before["verified_out_of_stock"] + 1


def make_verified_cart(factory, stock_quantity, quantity):
    with factory() as db:
        variant = sample_variants(db, count=1)[0]
        variant.price_is_demo = variant.stock_is_demo = False
        variant.stock_quantity = stock_quantity
        customer = Customer(whatsapp_id=f"readiness-{uuid4().hex[:8]}")
        db.add(customer)
        db.commit()
        variant_id, customer_id = variant.id, customer.id

    with factory() as db:
        CartService(db).add_item(customer_id, variant_id, quantity)

    return variant_id, customer_id


def test_order_creation_locks_rows_and_reduces_stock(rolled_back):
    factory, statements = rolled_back
    variant_id, customer_id = make_verified_cart(factory, stock_quantity=5, quantity=3)
    statements.clear()

    with factory() as db:
        order = OrderService(db).create_order_from_cart(
            customer_id, ADDRESS, Decimal("7.00"), confirmed=True
        )

    locks = [s for s in statements if "FOR UPDATE" in s.upper()]
    assert any("FROM carts" in s for s in locks), locks
    assert any("FROM product_variants" in s for s in locks), locks
    with factory() as db:
        assert db.get(ProductVariant, variant_id, populate_existing=True).stock_quantity == 2
        assert order.items[0].quantity == 3


def test_stock_drop_after_add_to_cart_blocks_the_order(rolled_back):
    factory, _ = rolled_back
    variant_id, customer_id = make_verified_cart(factory, stock_quantity=5, quantity=3)

    with factory() as db:
        db.get(ProductVariant, variant_id).stock_quantity = 2
        db.commit()

    with factory() as db:
        with pytest.raises(DemoCatalogDataError, match="exceeds verified stock"):
            OrderService(db).create_order_from_cart(
                customer_id, ADDRESS, Decimal("7.00"), confirmed=True
            )

    with factory() as db:
        assert db.get(ProductVariant, variant_id, populate_existing=True).stock_quantity == 2
        assert db.scalar(
            select(func.count()).select_from(Order).where(Order.customer_id == customer_id)
        ) == 0
        assert [item.quantity for item in CartService(db).get_or_create_active_cart(customer_id).items] == [3]
