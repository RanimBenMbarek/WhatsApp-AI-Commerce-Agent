from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.session import SessionLocal
from app.exceptions.cart import CartNotFoundError, VariantUnavailableError
from app.exceptions.order import (
    CheckoutChangedError,
    DemoCatalogDataError,
    EmptyCartError,
    OrderQuantityLimitError,
)
from app.models.order import PaymentMethod
from app.repositories.message_repository import MessageRepository
from app.services.order_service import OrderService
from app.utils.checkout_buttons import CANCEL_ACTION

INVALID_REPLY = (
    "Ce bouton n'est pas valide. Demandez un nouveau récapitulatif pour commander.\n"
    "This button is not valid. Ask for a new order summary to place an order."
)
ALREADY_HANDLED_REPLY = (
    "Ce récapitulatif a déjà été traité.\n"
    "This order summary has already been handled."
)
ALREADY_PLACED_REPLY = (
    "Cette commande a déjà été passée (numéro {order_number}).\n"
    "This order has already been placed (number {order_number})."
)
CANCELLED_REPLY = (
    "D'accord, aucune commande n'a été passée. Votre panier est conservé.\n"
    "OK, no order was placed. Your cart has been kept."
)
UNAVAILABLE_REPLY = (
    "La commande n'est pas disponible pour le moment. Aucune commande n'a été passée.\n"
    "Ordering is not available right now. No order was placed."
)
EXPIRED_REPLY = (
    "Ce récapitulatif a expiré. Demandez un nouveau récapitulatif pour commander.\n"
    "This order summary has expired. Ask for a new summary to place an order."
)
CHANGED_REPLY = (
    "Votre panier ou les prix ont changé depuis le récapitulatif. "
    "Aucune commande n'a été passée. Demandez un nouveau récapitulatif.\n"
    "Your cart or prices changed since the summary. No order was placed. "
    "Ask for a new summary."
)
STOCK_REPLY = (
    "Un article n'est plus disponible dans la quantité demandée. "
    "Aucune commande n'a été passée.\n"
    "An item is no longer available in the requested quantity. "
    "No order was placed."
)
ORDER_PLACED_REPLY = (
    "Commande confirmée. Numéro : {order_number}. Total : {total}, "
    "paiement à la livraison.\n"
    "Order confirmed. Number: {order_number}. Total: {total}, "
    "payment on delivery."
)


class CheckoutConfirmationService:
    """Act on a Confirm or Cancel tap under a checkout summary.

    Only this backend flow creates orders, and only from the snapshot the
    customer saw; the agent is never involved.
    """

    def __init__(self, db: Session, settings: Settings):
        self.db = db
        self.settings = settings
        self.message_repository = MessageRepository(db)

    def handle(
        self,
        customer_id: UUID,
        conversation_id: UUID,
        action: str,
        token: str,
        context_message_id: str | None,
    ) -> str:
        """Return the reply to send; every outcome is a fixed message."""

        try:
            return self._handle(
                customer_id, conversation_id, action, token, context_message_id
            )
        finally:
            self.db.rollback()

    def _handle(
        self,
        customer_id: UUID,
        conversation_id: UUID,
        action: str,
        token: str,
        context_message_id: str | None,
    ) -> str:
        # The row lock makes a second tap wait until the first is done.
        confirmation = self.message_repository.get_checkout_confirmation(
            conversation_id, token
        )

        if (
            confirmation is None
            or context_message_id is None
            or confirmation.external_message_id != context_message_id
        ):
            return INVALID_REPLY

        metadata = confirmation.message_metadata

        if metadata.get("order_number"):
            return ALREADY_PLACED_REPLY.format(order_number=metadata["order_number"])

        if metadata.get("outcome"):
            return ALREADY_HANDLED_REPLY

        if action == CANCEL_ACTION:
            self._record(confirmation, outcome="cancelled")
            self.db.commit()
            return CANCELLED_REPLY

        if not self.settings.orders_enabled or self.settings.shipping_fee is None:
            return UNAVAILABLE_REPLY

        if datetime.now(timezone.utc) >= datetime.fromisoformat(metadata["expires_at"]):
            return EXPIRED_REPLY

        checkout = metadata["checkout"]

        # Recorded first so it commits, or rolls back, with the order.
        self._record(confirmation, outcome="order_placed")

        try:
            order = OrderService(self.db).create_order_from_cart(
                customer_id,
                checkout["shipping_address"],
                self.settings.shipping_fee,
                PaymentMethod.ON_DELIVERY,
                confirmed=True,
                expected_items=[
                    (UUID(item["variant_id"]), item["quantity"], Decimal(item["unit_price"]))
                    for item in checkout["items"]
                ],
                expected_total=Decimal(checkout["total"]),
            )
        except (
            CheckoutChangedError,
            CartNotFoundError,
            EmptyCartError,
            OrderQuantityLimitError,
        ):
            return CHANGED_REPLY
        except (DemoCatalogDataError, VariantUnavailableError):
            return STOCK_REPLY

        confirmation = self.message_repository.get_checkout_confirmation(
            conversation_id, token
        )
        self._record(confirmation, order_number=order.order_number)
        self.db.commit()

        return ORDER_PLACED_REPLY.format(
            order_number=order.order_number,
            total=order.total,
        )

    @staticmethod
    def _record(confirmation, **values) -> None:
        # Reassigned, because in-place changes to JSONB are not tracked.
        confirmation.message_metadata = {**confirmation.message_metadata, **values}


def handle_checkout_reply(
    settings: Settings,
    customer_id: UUID,
    conversation_id: UUID,
    action: str,
    token: str,
    context_message_id: str | None,
) -> str:
    with SessionLocal() as db:
        return CheckoutConfirmationService(db, settings).handle(
            customer_id, conversation_id, action, token, context_message_id
        )
