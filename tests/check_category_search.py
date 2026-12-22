from app.db.session import SessionLocal
from app.repositories.product_repository import ProductRepository


with SessionLocal() as db:
    repository = ProductRepository(db)

    for category_name in ["Dresses", "Skorts", "Shoes"]:
        products = repository.search_active_products(
            category_name=category_name,
            limit=10,
        )

        print(f"\n--- {category_name} ({len(products)} results) ---")

        for product in products:
            print(
                f"{product.name} | "
                f"Category: {product.category.name}"
            )