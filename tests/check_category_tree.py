from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import Category


with SessionLocal() as db:
    categories = db.scalars(
        select(Category).order_by(Category.name)
    ).all()

    for category in categories:
        parent_name = (
            category.parent.name
            if category.parent is not None
            else "ROOT"
        )

        print(
            f"{category.name} | "
            f"Parent: {parent_name} | "
            f"Slug: {category.slug}"
        )