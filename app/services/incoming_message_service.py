from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models import Message
from app.repositories.customer_repository import CustomerRepository
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.product_repository import ProductRepository
from app.schemas.commerce import ContextProduct, ConversationTurn, ProductContext
from app.services.whatsapp_webhook_parser import IncomingWhatsAppMessage
from app.utils.checkout_buttons import CHECKOUT_REPLY_KIND, parse_checkout_button
from app.utils.product_cards import (
    PRODUCT_CAROUSEL_KIND,
    PRODUCT_SELECTION_KIND,
    REJECTED_PRODUCT_SELECTION_KIND,
    parse_product_button_payload,
)

HISTORY_MESSAGE_LIMIT = 20
MAX_HISTORY_MESSAGE_LENGTH = 1000
CAROUSEL_HISTORY_MARKER = "[Product carousel shown]"
# Non-text types the messages table accepts; any other is stored as "other".
STORED_MEDIA_TYPES = frozenset({"image", "audio", "video", "document", "location"})


@dataclass(frozen=True)
class ProductSelection:
    product_id: UUID
    product_name: str
    carousel_message_id: UUID
    card_index: int


@dataclass(frozen=True)
class IncomingMessageResult:
    customer_id: UUID
    conversation_id: UUID
    message_id: UUID | None
    is_duplicate: bool
    product_selection: ProductSelection | None = None
    product_context: ProductContext | None = None
    history: tuple[ConversationTurn, ...] = ()


class IncomingMessageService:
    def __init__(self, db: Session):
        self.db = db
        self.customer_repository = CustomerRepository(db)
        self.conversation_repository = ConversationRepository(db)
        self.message_repository = MessageRepository(db)
        self.product_repository = ProductRepository(db)

    def process(self, message: IncomingWhatsAppMessage) -> IncomingMessageResult:
        try:
            customer = self.customer_repository.get_or_create(
                whatsapp_id=message.sender_whatsapp_id,
                name=message.contact_name,
            )

            self.conversation_repository.close_inactive_for_customer(
                customer_id=customer.id,
                timeout_hours=get_settings().conversation_timeout_hours,
            )
            conversation = self.conversation_repository.get_open_for_customer(
                customer_id=customer.id,
            )

            if conversation is None:
                conversation = self.conversation_repository.create(
                    customer_id=customer.id,
                )

            message_type = "text"
            metadata = {"contact_name": message.contact_name}
            product_selection = None

            if message.context_message_id is not None:
                metadata["context_message_id"] = message.context_message_id

            if message.unsupported_type is not None:
                message_type = (
                    message.unsupported_type
                    if message.unsupported_type in STORED_MEDIA_TYPES
                    else "other"
                )
                metadata["whatsapp_type"] = message.unsupported_type

            elif (checkout_button := parse_checkout_button(message.button_payload)):
                message_type = "interactive"
                metadata["kind"] = CHECKOUT_REPLY_KIND
                metadata["action"], metadata["token"] = checkout_button

            elif message.button_payload is not None:
                product_selection = self._resolve_product_selection(
                    conversation_id=conversation.id,
                    message=message,
                )
                message_type = "interactive"
                metadata["button_payload"] = message.button_payload

                if product_selection is None:
                    metadata["kind"] = REJECTED_PRODUCT_SELECTION_KIND
                else:
                    metadata["kind"] = PRODUCT_SELECTION_KIND
                    metadata["product_id"] = str(product_selection.product_id)
                    metadata["carousel_message_id"] = str(
                        product_selection.carousel_message_id
                    )
                    metadata["card_index"] = product_selection.card_index

            message_id = self.message_repository.add_inbound_if_new(
                conversation_id=conversation.id,
                external_message_id=message.message_id,
                content=message.text,
                metadata=metadata,
                message_type=message_type,
            )

            is_duplicate = message_id is None
            product_context = None
            history = ()

            if not is_duplicate:
                self.conversation_repository.update_activity(conversation.id)

            # Checkout taps are answered by the backend, not the agent.
            if (
                not is_duplicate
                and message.unsupported_type is None
                and metadata.get("kind") != CHECKOUT_REPLY_KIND
            ):
                product_context = self._load_product_context(
                    conversation_id=conversation.id,
                    replied_message_id=(
                        message.context_message_id
                        if message.button_payload is None
                        else None
                    ),
                )
                history = self._load_history(conversation.id, message_id)

            self.db.commit()

            return IncomingMessageResult(
                customer_id=customer.id,
                conversation_id=conversation.id,
                message_id=message_id,
                is_duplicate=is_duplicate,
                product_selection=product_selection,
                product_context=product_context,
                history=history,
            )

        except Exception:
            self.db.rollback()
            raise

    def _load_history(
        self,
        conversation_id: UUID,
        current_message_id: UUID,
    ) -> tuple[ConversationTurn, ...]:
        return tuple(
            ConversationTurn(
                role="customer" if message.direction == "inbound" else "assistant",
                text=_history_text(message),
            )
            for message in self.message_repository.get_recent_history(
                conversation_id=conversation_id,
                exclude_message_id=current_message_id,
                limit=HISTORY_MESSAGE_LIMIT,
            )
        )

    def _resolve_product_selection(
        self,
        conversation_id: UUID,
        message: IncomingWhatsAppMessage,
    ) -> ProductSelection | None:
        """Accept a tap only for a product shown in this conversation's carousel."""

        product_id = parse_product_button_payload(message.button_payload)

        if product_id is None or message.context_message_id is None:
            return None

        carousel = self.message_repository.get_product_display(
            conversation_id=conversation_id,
            external_message_id=message.context_message_id,
        )

        if (
            carousel is None
            or carousel.message_metadata.get("kind") != PRODUCT_CAROUSEL_KIND
        ):
            return None

        product_ids = carousel.message_metadata.get("product_ids", [])

        if str(product_id) not in product_ids:
            return None

        product, _ = self.product_repository.get_variants_by_conditions(
            product_id=product_id,
        )

        if product is None:
            return None

        return ProductSelection(
            product_id=product.id,
            product_name=product.name,
            carousel_message_id=carousel.id,
            card_index=product_ids.index(str(product_id)),
        )

    def _load_product_context(
        self,
        conversation_id: UUID,
        replied_message_id: str | None = None,
    ) -> ProductContext | None:
        """Load the product list the customer is looking at from PostgreSQL."""

        selection = self.message_repository.get_latest_inbound_interactive(
            conversation_id=conversation_id,
            kind=PRODUCT_SELECTION_KIND,
        )
        display = self._find_focused_display(
            conversation_id=conversation_id,
            replied_message_id=replied_message_id,
            selection=selection,
        )

        if display is None:
            return None

        displayed_ids = display.message_metadata["product_ids"]
        active_products = {
            str(product.id): product
            for product in self.product_repository.get_active_by_ids(
                [UUID(product_id) for product_id in displayed_ids]
            )
        }

        # Positions follow the original display order even if a product has
        # since become inactive, so "the second one" keeps its meaning.
        shown_products = tuple(
            ContextProduct(
                position=position,
                product_id=active_products[product_id].id,
                name=active_products[product_id].name,
            )
            for position, product_id in enumerate(displayed_ids, start=1)
            if product_id in active_products
        )

        selected_product = None

        if (
            selection is not None
            and selection.message_metadata.get("carousel_message_id")
            == str(display.id)
        ):
            selected_product = next(
                (
                    product
                    for product in shown_products
                    if str(product.product_id)
                    == selection.message_metadata.get("product_id")
                ),
                None,
            )

        return ProductContext(
            shown_products=shown_products,
            selected_product=selected_product,
        )

    def _find_focused_display(
        self,
        conversation_id: UUID,
        replied_message_id: str | None,
        selection: Message | None,
    ) -> Message | None:
        """Pick the product display the customer's message refers to.

        A swipe-reply names its display directly. Otherwise the latest
        display wins, unless the customer has since selected a product
        from an older carousel.
        """

        if replied_message_id is not None:
            replied_display = self.message_repository.get_product_display(
                conversation_id=conversation_id,
                external_message_id=replied_message_id,
            )

            if replied_display is not None:
                return replied_display

        latest_display = self.message_repository.get_latest_product_display(
            conversation_id,
        )

        if (
            selection is not None
            and latest_display is not None
            and selection.created_at > latest_display.created_at
        ):
            selected_display = self.message_repository.get_product_display(
                conversation_id=conversation_id,
                external_message_id=selection.message_metadata[
                    "context_message_id"
                ],
            )

            if selected_display is not None:
                return selected_display

        return latest_display


def process_incoming_message(
    message: IncomingWhatsAppMessage,
) -> IncomingMessageResult:
    """Run one incoming-message transaction with its own database session."""

    with SessionLocal() as db:
        return IncomingMessageService(db).process(message)


def _history_text(message: Message) -> str:
    text = message.content[:MAX_HISTORY_MESSAGE_LENGTH]

    if (message.message_metadata or {}).get("kind") == PRODUCT_CAROUSEL_KIND:
        return f"{text}\n{CAROUSEL_HISTORY_MARKER}"

    return text
