from typing import NotRequired, TypedDict
from uuid import UUID

from app.schemas.commerce import ProductContext


class CommerceAgentContext(TypedDict):
    customer_id: UUID | None
    product_context: NotRequired[ProductContext | None]
