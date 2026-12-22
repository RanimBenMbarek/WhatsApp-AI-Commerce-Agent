from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID


@dataclass(frozen=True)
class CommerceAgentResponse:
    text: str
    products: list[dict[str, Any]]
    # Checkout preview to send with a Confirm button, set only by the
    # backend when an order can be placed.
    checkout: dict[str, Any] | None = None


@dataclass(frozen=True)
class ContextProduct:
    position: int
    product_id: UUID
    name: str


@dataclass(frozen=True)
class ProductContext:
    """Products last shown to the customer and their current selection."""

    shown_products: tuple[ContextProduct, ...]
    selected_product: ContextProduct | None = None


@dataclass(frozen=True)
class ConversationTurn:
    """A stored message replayed to the agent when its memory is empty."""

    role: Literal["customer", "assistant"]
    text: str
