"""Report whether catalog prices and stock are ready for real orders.

Read-only. Run with: python -m app.scripts.catalog_readiness
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import SessionLocal

VERIFIED = "not v.price_is_demo and not v.stock_is_demo"

SUMMARY_SQL = f"""
select
    count(*) as variants,
    count(*) filter (where {VERIFIED}) as verified,
    count(*) filter (where v.price_is_demo and not v.stock_is_demo) as demo_price_only,
    count(*) filter (where v.stock_is_demo and not v.price_is_demo) as demo_stock_only,
    count(*) filter (where v.price_is_demo and v.stock_is_demo) as fully_demo,
    count(*) filter (where v.price <> round(v.price, 2)) as prices_over_2_decimals,
    count(*) filter (where v.price <= 0) as non_positive_prices,
    count(*) filter (where v.stock_quantity < 0) as negative_stock,
    count(*) filter (where {VERIFIED} and v.stock_quantity = 0) as verified_out_of_stock,
    count(*) filter (where {VERIFIED} and v.stock_quantity > 0) as orderable
from product_variants v
where v.is_active
"""

CATEGORY_SQL = f"""
select c.name, count(*) filter (where {VERIFIED}) as verified, count(*) as variants
from product_variants v
join products p on p.id = v.product_id
join categories c on c.id = p.category_id
where v.is_active and p.status = 'active'
group by c.name
order by c.name
"""

UNORDERABLE_PRODUCTS_SQL = f"""
select count(*)
from products p
where p.status = 'active'
  and not exists (
      select 1 from product_variants v
      where v.product_id = p.id and v.is_active and {VERIFIED} and v.stock_quantity > 0
  )
"""


def build_report(db: Session) -> dict[str, Any]:
    return {
        "summary": dict(db.execute(text(SUMMARY_SQL)).mappings().one()),
        "categories": [dict(row) for row in db.execute(text(CATEGORY_SQL)).mappings()],
        "active_products_without_orderable_variant": db.execute(
            text(UNORDERABLE_PRODUCTS_SQL)
        ).scalar_one(),
    }


def main() -> None:
    with SessionLocal() as db:
        db.execute(text("set transaction read only"))
        report = build_report(db)
        db.rollback()

    summary = report["summary"]
    print("Active variants")
    for key, value in summary.items():
        print(f"  {key.replace('_', ' ')}: {value}")

    print("\nVerified variants per category")
    for row in report["categories"]:
        print(f"  {row['name']}: {row['verified']} / {row['variants']}")

    print(
        "\nActive products with no verified, in-stock variant: "
        f"{report['active_products_without_orderable_variant']}"
    )
    print(
        "Ready for real orders: "
        + ("yes" if summary["orderable"] else "no (no verified, in-stock variant)")
    )


if __name__ == "__main__":
    main()
