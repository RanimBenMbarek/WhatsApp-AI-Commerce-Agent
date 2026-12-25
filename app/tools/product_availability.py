
import json

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from langchain.tools import tool
from pydantic import Field
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.product_variant import ProductVariant
from app.repositories.product_repository import ProductRepository

DEMO_DATA_NOTICE = (
    "Prices and stock for this product are demo data and are not "
    "confirmed. Say so whenever you mention a price or availability. "
    "No currency is configured: never state one."
)


NO_MATCHING_VARIANT_MESSAGE = (
    "No variant matches the requested size or color. Tell the customer, "
    "offer the available sizes and colors, and let them choose. Never "
    "pick or convert to another size or color yourself."
)


def data_status(is_demo: bool) -> str:
    return "demo_not_confirmed" if is_demo else "confirmed"


def create_product_availability_tool(
    session_factory: Callable[[], Session] = SessionLocal,
):
    """Create a LangChain tool for checking product variant availability."""

    @tool
    def check_product_availability(
        product_id: Annotated[
            UUID,
            Field(description="Exact product UUID from catalog search results."),
        ],
        color: Annotated[
            str | None,
            Field(description="Optional color to check."),
        ] = None,
        size: Annotated[
            str | None,
            Field(description="Optional size to check."),
        ] = None,
    ) -> str:
        """Check matching variants and their stock verification status.

        Never claim live availability when stock_is_demo is true.
        """

        all_variants: list[ProductVariant] = []

        with session_factory() as session:
            repository = ProductRepository(session)
            product, variants = repository.get_variants_by_conditions(
                product_id=product_id,
                color=color,
                size=size,
            )

            if product is not None and not variants and (color or size):
                _, all_variants = repository.get_variants_by_conditions(
                    product_id=product_id,
                )

        if product is None:
            result ={
                "found": False,
                "message": "Product not found in catalog or inactive.",
                "variants": [],
            }
        else:
            result = {
                    "found": True,
                    "product_id": str(product.id),
                    "product_name": product.name,
                    "matching_variant_count": len(variants),
                    "variants": [
                        {
                            "variant_id": str(variant.id),
                            "sku": variant.sku,
                            "color": variant.color,
                            "size": variant.size,
                            "price": str(variant.price),
                            "price_is_demo": variant.price_is_demo,
                            "price_status": data_status(variant.price_is_demo),
                            "stock_quantity": variant.stock_quantity,
                            "stock_is_demo": variant.stock_is_demo,
                            "stock_status": data_status(variant.stock_is_demo),
                        }
                        for variant in variants
                    ],
            }

            if all_variants:
                result["available_sizes"] = _distinct(
                    variant.size for variant in all_variants
                )
                result["available_colors"] = _distinct(
                    variant.color for variant in all_variants
                )
                result["message"] = NO_MATCHING_VARIANT_MESSAGE

            if any(
                variant.price_is_demo or variant.stock_is_demo
                for variant in variants
            ):
                result["customer_notice"] = DEMO_DATA_NOTICE

        return json.dumps(result, ensure_ascii=False)

    return check_product_availability


def _distinct(values) -> list[str]:
    return sorted({value for value in values if value})