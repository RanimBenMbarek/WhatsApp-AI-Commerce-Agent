"""Import verified prices and stock from a CSV file.

The CSV needs the columns sku, price, stock_quantity. Matching variants get
the new values and are marked as verified (not demo).

Dry run by default; nothing is written unless --apply is given, and then
only if every row is valid.

Run with: python -m app.scripts.import_verified_catalog FILE [--apply]
"""

import argparse
import csv
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.product_variant import ProductVariant

REQUIRED_COLUMNS = ("sku", "price", "stock_quantity")


@dataclass(frozen=True)
class VerifiedVariant:
    sku: str
    price: Decimal
    stock_quantity: int


@dataclass(frozen=True)
class Change:
    sku: str
    old_price: Decimal
    new_price: Decimal
    old_stock: int
    new_stock: int
    was_demo: bool


def read_csv(path: Path) -> tuple[list[VerifiedVariant], list[str]]:
    """Parse and validate the file; return the rows and any errors."""

    # utf-8-sig accepts files saved by Excel with a byte order mark.
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)

        if reader.fieldnames is None or set(REQUIRED_COLUMNS) - set(reader.fieldnames):
            return [], [f"The header must contain: {', '.join(REQUIRED_COLUMNS)}."]

        rows, errors, seen = [], [], set()

        for line, record in enumerate(reader, start=2):
            sku = (record["sku"] or "").strip()
            price_text = (record["price"] or "").strip()
            stock_text = (record["stock_quantity"] or "").strip()

            if not sku:
                errors.append(f"Line {line}: SKU is missing.")
                continue

            if sku in seen:
                errors.append(f"Line {line}: SKU {sku} appears more than once.")
                continue
            seen.add(sku)

            try:
                price = Decimal(price_text)
            except InvalidOperation:
                price = None

            if (
                price is None
                or not price.is_finite()
                or price <= 0
                or price != price.quantize(Decimal("0.01"))
            ):
                errors.append(
                    f"Line {line}: price must be above 0 with at most 2 decimals."
                )
                continue

            if not stock_text.isdigit():
                errors.append(
                    f"Line {line}: stock_quantity must be a whole number, 0 or more."
                )
                continue

            rows.append(VerifiedVariant(sku, price, int(stock_text)))

    if not rows and not errors:
        errors.append("The file has no data rows.")

    return rows, errors


def plan_import(
    db: Session,
    rows: list[VerifiedVariant],
) -> tuple[list[Change], list[str]]:
    """Compare the rows with the catalog without writing anything."""

    variants = {
        variant.sku: variant
        for variant in db.scalars(
            select(ProductVariant).where(
                ProductVariant.sku.in_([row.sku for row in rows])
            )
        )
    }

    changes, errors = [], []

    for row in rows:
        variant = variants.get(row.sku)

        if variant is None:
            errors.append(f"SKU {row.sku} does not exist in the catalog.")
            continue

        changes.append(
            Change(
                sku=row.sku,
                old_price=variant.price,
                new_price=row.price,
                old_stock=variant.stock_quantity,
                new_stock=row.stock_quantity,
                was_demo=variant.price_is_demo or variant.stock_is_demo,
            )
        )

    return changes, errors


def apply_import(db: Session, rows: list[VerifiedVariant]) -> int:
    """Write every row in one transaction; the caller checked for errors."""

    try:
        variants = {
            variant.sku: variant
            for variant in db.scalars(
                select(ProductVariant)
                .where(ProductVariant.sku.in_([row.sku for row in rows]))
                .with_for_update()
            )
        }

        for row in rows:
            variant = variants[row.sku]
            variant.price = row.price
            variant.stock_quantity = row.stock_quantity
            variant.price_is_demo = False
            variant.stock_is_demo = False

        db.commit()
    except Exception:
        db.rollback()
        raise

    return len(rows)


def run(path: Path, apply: bool, db: Session) -> int:
    """Validate, show the changes, and write them only with apply=True.

    Returns a process exit code: 0 on success, 1 when errors were found.
    """

    rows, errors = read_csv(path)

    if not errors:
        changes, errors = plan_import(db, rows)

    if errors:
        print(f"{len(errors)} problem(s) found. Nothing was written.")
        for error in errors:
            print(f"  - {error}")
        return 1

    for change in changes:
        print(
            f"  {change.sku}: price {change.old_price} -> {change.new_price}, "
            f"stock {change.old_stock} -> {change.new_stock}"
            + (" (was demo)" if change.was_demo else "")
        )

    if not apply:
        print(f"\nDry run: {len(changes)} variant(s) would be updated. Nothing was written.")
        print("Run again with --apply to write these changes.")
        return 0

    updated = apply_import(db, rows)
    print(f"\n{updated} variant(s) updated and marked as verified.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("file", type=Path, help="CSV with sku, price, stock_quantity")
    parser.add_argument("--apply", action="store_true", help="write the changes")
    args = parser.parse_args()

    with SessionLocal() as db:
        raise SystemExit(run(args.file, args.apply, db))


if __name__ == "__main__":
    main()
