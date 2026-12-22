
from datetime import datetime, timezone
from uuid import UUID

from starlette.concurrency import run_in_threadpool

from app.db.session import SessionLocal
from app.repositories.message_repository import MessageRepository
from app.services.whatsapp_messaging_service import WhatsAppMessagingService
from app.utils.checkout_buttons import (
    CHECKOUT_CONFIRMATION_KIND,
    CONFIRMATION_TTL,
    build_checkout_confirmation,
    new_confirmation_token,
)
from app.utils.product_cards import (
    PRODUCT_CAROUSEL_KIND,
    build_product_carousel,
)


class OutgoingMessageService:
    """Send WhatsApp replies and persist them."""

    def __init__(
        self,
        whatsapp_service: WhatsAppMessagingService,
    ):
        self.whatsapp_service = whatsapp_service

    async def send_and_save(
        self,
        conversation_id: UUID,
        recipient: str,
        message_text: str,
    ) -> UUID:
        """Send a WhatsApp text reply, then save its message record."""

        response = await self.whatsapp_service.send_text_message(
            recipient=recipient,
            message=message_text,
        )

        return await self._persist_whatsapp_message(
            conversation_id=conversation_id,
            response=response,
            content=message_text,
            message_type="text",
            metadata={},
        )

    async def send_image_and_save(
        self,
        conversation_id: UUID,
        recipient: str,
        image_url: str,
        caption: str | None = None,
        product_ids: list[str] | None = None,
    ) -> UUID:
        """Send a WhatsApp image, then save its message record.

        product_ids lists every product displayed in the same reply, in
        order, so the latest display can be found from any of its images.
        """

        response = await self.whatsapp_service.send_image_message(
            recipient=recipient,
            image_url=image_url,
            caption=caption,
        )

        return await self._persist_whatsapp_message(
            conversation_id=conversation_id,
            response=response,
            content=image_url,
            message_type="image",
            metadata={
                **({"caption": caption} if caption else {}),
                **({"product_ids": product_ids} if product_ids else {}),
            },
        )

    async def send_product_carousel_and_save(
        self,
        conversation_id: UUID,
        recipient: str,
        body_text: str,
        products: list[dict],
    ) -> UUID:
        """Send a product carousel and save its product IDs in card order."""

        response = await self.whatsapp_service.send_interactive_message(
            recipient=recipient,
            interactive=build_product_carousel(body_text, products),
        )

        return await self._persist_whatsapp_message(
            conversation_id=conversation_id,
            response=response,
            content=body_text,
            message_type="interactive",
            metadata={
                "kind": PRODUCT_CAROUSEL_KIND,
                "product_ids": [str(product["id"]) for product in products],
            },
        )

    async def send_checkout_confirmation_and_save(
        self,
        conversation_id: UUID,
        recipient: str,
        checkout: dict,
    ) -> UUID:
        """Send the order summary with Confirm and Cancel buttons.

        The snapshot and one-time token are saved with the message, so a
        tap can be checked against exactly what the customer saw.
        """

        token = new_confirmation_token()
        interactive = build_checkout_confirmation(checkout, token)

        response = await self.whatsapp_service.send_interactive_message(
            recipient=recipient,
            interactive=interactive,
        )

        return await self._persist_whatsapp_message(
            conversation_id=conversation_id,
            response=response,
            content=interactive["body"]["text"],
            message_type="interactive",
            metadata={
                "kind": CHECKOUT_CONFIRMATION_KIND,
                "token": token,
                "expires_at": (
                    datetime.now(timezone.utc) + CONFIRMATION_TTL
                ).isoformat(),
                "checkout": checkout,
            },
        )

    async def _persist_whatsapp_message(
        self,
        conversation_id: UUID,
        response: dict,
        content: str,
        message_type: str,
        metadata: dict,
    ) -> UUID:
        """Validate the WhatsApp response and persist the message."""

        messages = response.get("messages", [])

        if not messages or not messages[0].get("id"):
            raise ValueError(
                "WhatsApp API response does not contain a message ID."
            )

        external_message_id = messages[0]["id"]

        return await run_in_threadpool(
            self._save_outgoing_message,
            conversation_id,
            external_message_id,
            content,
            message_type,
            {**metadata, "whatsapp_response": response},
        )

    @staticmethod
    def _save_outgoing_message(
        conversation_id: UUID,
        external_message_id: str,
        content: str,
        message_type: str,
        metadata: dict,
    ) -> UUID:
        """Persist an outgoing message using a thread-local session."""

        with SessionLocal() as db:
            try:
                message_repository = MessageRepository(db)

                message_id = message_repository.add_outbound_if_new(
                    conversation_id=conversation_id,
                    external_message_id=external_message_id,
                    content=content,
                    message_type=message_type,
                    metadata=metadata,
                )

                if message_id is None:
                    raise ValueError(
                        "Outbound WhatsApp message already exists in the database."
                    )

                db.commit()
                return message_id

            except Exception:
                db.rollback()
                raise
