from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Message
from app.utils.checkout_buttons import CHECKOUT_CONFIRMATION_KIND


class MessageRepository:
    def __init__(self, db: Session):
        self.db = db

    def add_inbound_if_new(
        self,
        conversation_id: UUID,
        external_message_id: str,
        content: str,
        metadata: dict[str, Any] | None = None,
        message_type: str = "text",
    ) -> UUID | None:
        statement = (
            insert(Message)
            .values(
                conversation_id=conversation_id,
                external_message_id=external_message_id,
                direction="inbound",
                sender_type="customer",
                content=content,
                message_type=message_type,
                message_metadata=metadata or {},
            )
            .on_conflict_do_nothing(
                index_elements=[Message.external_message_id],
                index_where=text("external_message_id IS NOT NULL"),
            )
            .returning(Message.id)
        )

        return self.db.scalar(statement)

    

    def add_outbound_if_new(
        self,
        conversation_id: UUID,
        external_message_id: str,
        content: str | None,
        metadata: dict[str, Any] | None = None,
        message_type: str = "text",
    ) -> UUID | None:
        """Save an assistant message unless its external ID already exists."""

        statement = (
            insert(Message)
            .values(
                conversation_id=conversation_id,
                external_message_id=external_message_id,
                direction="outbound",
                sender_type="assistant",
                content=content,
                message_type=message_type,
                message_metadata=metadata or {},
            )
            .on_conflict_do_nothing(
                index_elements=[Message.external_message_id],
                index_where=text("external_message_id IS NOT NULL"),
            )
            .returning(Message.id)
        )

        return self.db.scalar(statement)

    def get_product_display(
        self,
        conversation_id: UUID,
        external_message_id: str,
    ) -> Message | None:
        """Find an outbound message that displayed products in one conversation."""

        return self.db.scalar(
            select(Message).where(
                Message.conversation_id == conversation_id,
                Message.external_message_id == external_message_id,
                Message.direction == "outbound",
                Message.message_metadata.has_key("product_ids"),
            )
        )

    def get_latest_product_display(
        self,
        conversation_id: UUID,
    ) -> Message | None:
        """Find the latest outbound message that displayed products."""

        return self.db.scalar(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.direction == "outbound",
                Message.message_metadata.has_key("product_ids"),
            )
            .order_by(Message.created_at.desc())
            .limit(1)
        )

    def get_latest_inbound_interactive(
        self,
        conversation_id: UUID,
        kind: str,
    ) -> Message | None:
        """Find the latest inbound interactive message of a given kind."""

        return self.db.scalar(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.direction == "inbound",
                Message.message_type == "interactive",
                Message.message_metadata["kind"].astext == kind,
            )
            .order_by(Message.created_at.desc())
            .limit(1)
        )

    def get_recent_history(
        self,
        conversation_id: UUID,
        exclude_message_id: UUID,
        limit: int,
    ) -> list[Message]:
        """Return the latest text and interactive messages, oldest first."""

        messages = self.db.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.id != exclude_message_id,
                Message.message_type.in_(("text", "interactive")),
                Message.content.is_not(None),
            )
            .order_by(Message.created_at.desc())
            .limit(limit)
        ).all()

        return list(reversed(messages))

    def get_checkout_confirmation(
        self,
        conversation_id: UUID,
        token: str,
    ) -> Message | None:
        """Lock the confirmation message holding this token, if any."""

        return self.db.scalar(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.direction == "outbound",
                Message.message_metadata["kind"].astext == CHECKOUT_CONFIRMATION_KIND,
                Message.message_metadata["token"].astext == token,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
