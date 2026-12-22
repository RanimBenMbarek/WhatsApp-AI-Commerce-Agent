from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import Category


with SessionLocal() as db:
    categories = db.scalars(
        select(Category).order_by(Category.name)
    ).all()

    for category in categories:
        print(
            f"Name: {category.name} | "
            f"Slug: {category.slug} | "
            f"ID: {category.id}"
        )