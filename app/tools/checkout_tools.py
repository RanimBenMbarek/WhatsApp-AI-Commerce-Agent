
import json
from collections.abc import Callable
from typing import Annotated

from langchain.tools import ToolRuntime, tool
from pydantic import Field, ValidationError
from sqlalchemy.orm import Session

from app.agents.context import CommerceAgentContext
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.exceptions.cart import CartServiceError
from app.exceptions.order import OrderServiceError
from app.models.order import PaymentMethod
from app.schemas.order import CheckoutPreview
from app.services.order_service import OrderService

NO_ORDER_PLACED_NOTICE = (
    "This is only a preview. No order has been placed, and placing "
    "orders is not available in this chat yet."
)
CONFIRMATION_NOTICE = (
    "This is only a preview. No order has been placed yet. Right after "
    "your reply, the customer receives this summary with a Confirm "
    "button; the order is placed only if they tap it."
)


def create_checkout_tools(
    session_factory: Callable[[], Session] = SessionLocal,
):
    """Create checkout tools that use trusted runtime customer context."""

    @tool(response_format="content_and_artifact")
    def preview_checkout(
        full_name: Annotated[str, Field(description="Customer's full name.")],
        phone: Annotated[str, Field(description="Customer's phone number.")],
        address_line1: Annotated[str, Field(description="Street address.")],
        city: Annotated[str, Field(description="City, for example Tunis.")],
        country: Annotated[str, Field(description="Country, for example Tunisia.")],
        runtime: ToolRuntime[CommerceAgentContext],
        address_line2: str | None = None,
        postal_code: str | None = None,
    ) -> tuple[str, dict | None]:
        """Preview the customer's checkout from their active cart.

        Shows cart items, quantities, prices, shipping, and totals.
        This tool does not create an order or modify the cart.
        Payment is on delivery only.
        """

        customer_id = runtime.context.get("customer_id")

        if customer_id is None:
            return _error("Checkout requires an identified customer.")

        settings = get_settings()
        shipping_fee = settings.shipping_fee

        if shipping_fee is None:
            return _error(
                "Checkout is unavailable because the shipping fee has not "
                "been configured."
            )

        shipping_address = {
            "full_name": full_name,
            "phone": phone,
            "address_line1": address_line1,
            "address_line2": address_line2,
            "city": city,
            "postal_code": postal_code,
            "country": country,
        }

        try:
            with session_factory() as db:
                preview = OrderService(db).preview_checkout(
                    customer_id=customer_id,
                    shipping_address=shipping_address,
                    shipping_fee=shipping_fee,
                    payment_method=PaymentMethod.ON_DELIVERY,
                )
        except ValidationError as exc:
            fields = sorted({str(error["loc"][0]) for error in exc.errors()})
            return _error(
                "Missing or invalid delivery details: " + ", ".join(fields)
            )
        except (CartServiceError, OrderServiceError) as exc:
            return _error(str(exc))

        # The artifact never reaches the model; the webhook uses it to
        # send the Confirm button.
        confirmable = (
            settings.orders_enabled
            and not preview.requires_price_verification
            and not preview.requires_stock_verification
        )
        content = json.dumps(
            {
                "success": True,
                "order_placed": False,
                "notice": (
                    CONFIRMATION_NOTICE if confirmable else NO_ORDER_PLACED_NOTICE
                ),
                "preview": _customer_preview(preview),
            },
            ensure_ascii=False,
        )

        return content, preview.model_dump(mode="json") if confirmable else None

    return [preview_checkout]


def _customer_preview(preview: CheckoutPreview) -> dict:
    """Keep only what the customer needs; IDs and SKUs stay internal."""

    data = preview.model_dump(mode="json")

    data["items"] = [
        {
            "product_name": item["product_name"],
            "variant_description": item["variant_description"],
            "quantity": item["quantity"],
            "unit_price": item["unit_price"],
            "line_total": item["line_total"],
        }
        for item in data["items"]
    ]

    return data


def _error(message: str) -> tuple[str, None]:
    return json.dumps({"success": False, "error": message}, ensure_ascii=False), None
