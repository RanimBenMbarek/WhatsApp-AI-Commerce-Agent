
import json
from collections.abc import Callable
from typing import Annotated

from langchain.tools import ToolRuntime, tool
from pydantic import Field
from sqlalchemy.orm import Session

from app.agents.context import CommerceAgentContext
from app.db.session import SessionLocal
from app.exceptions.order import OrderNotFoundError
from app.models.order import Order
from app.services.order_service import OrderService

MAX_LISTED_ORDERS = 10
ORDER_NOT_FOUND_MESSAGE = "No order with this number was found for this customer."


UNIDENTIFIED_CUSTOMER_MESSAGE = (
    "Orders cannot be looked up in this chat right now. Do not ask the "
    "customer for their name or account details: they cannot be used to "
    "find orders."
)


def create_order_tools(
    session_factory: Callable[[], Session] = SessionLocal,
):
    """Create read-only order tools that use trusted runtime customer context."""

    @tool
    def list_my_orders(
        runtime: ToolRuntime[CommerceAgentContext],
    ) -> str:
        """List the customer's most recent orders, newest first."""

        customer_id = runtime.context.get("customer_id")

        if customer_id is None:
            return _error(UNIDENTIFIED_CUSTOMER_MESSAGE)

        with session_factory() as db:
            orders = OrderService(db).list_orders(
                customer_id,
                limit=MAX_LISTED_ORDERS,
            )
            summaries = [_order_summary(order) for order in orders]

        return json.dumps(
            {"success": True, "count": len(summaries), "orders": summaries},
            ensure_ascii=False,
        )

    @tool
    def get_order_status(
        order_number: Annotated[
            str,
            Field(
                max_length=40,
                description="Order number given by the customer, such as ORD-1A2B3C4D5E6F.",
            ),
        ],
        runtime: ToolRuntime[CommerceAgentContext],
    ) -> str:
        """Get the status and details of one of the customer's orders."""

        customer_id = runtime.context.get("customer_id")

        if customer_id is None:
            return _error(UNIDENTIFIED_CUSTOMER_MESSAGE)

        try:
            with session_factory() as db:
                order = OrderService(db).get_order_by_number(
                    "".join(order_number.split()).upper(),
                    customer_id,
                )
                summary = _order_summary(order)
        except OrderNotFoundError:
            # Same answer for unknown numbers and other customers' orders.
            return json.dumps(
                {"success": True, "found": False, "message": ORDER_NOT_FOUND_MESSAGE}
            )

        return json.dumps(
            {"success": True, "found": True, "order": summary},
            ensure_ascii=False,
        )

    return [list_my_orders, get_order_status]


def _order_summary(order: Order) -> dict:
    """Describe an order for the customer; IDs and SKUs stay internal."""

    summary = {
        "order_number": order.order_number,
        "status": order.status.value,
        "payment_status": order.payment_status.value,
        "payment_method": order.payment_method.value if order.payment_method else None,
        "ordered_on": order.created_at.date().isoformat(),
        "items": [
            {
                "product_name": item.product_name,
                "variant_description": item.variant_description,
                "quantity": item.quantity,
                "unit_price": str(item.unit_price),
                "line_total": str(item.line_total),
            }
            for item in order.items
        ],
        "subtotal": str(order.subtotal),
        "shipping_fee": str(order.shipping_fee),
        "total": str(order.total),
    }

    optional = {
        "carrier": order.carrier,
        "tracking_number": order.tracking_number,
        "shipped_on": order.shipped_at.date().isoformat() if order.shipped_at else None,
        "delivered_on": order.delivered_at.date().isoformat() if order.delivered_at else None,
    }
    summary.update({key: value for key, value in optional.items() if value})

    return summary


def _error(message: str) -> str:
    return json.dumps({"success": False, "error": message}, ensure_ascii=False)
