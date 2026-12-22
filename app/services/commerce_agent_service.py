
import json
from typing import Any
from uuid import UUID

from langchain_core.messages import HumanMessage, ToolMessage

from app.agents.thread_config import build_agent_config
from app.schemas.commerce import (
    CommerceAgentResponse,
    ConversationTurn,
    ProductContext,
)


class CommerceAgentService:
    def __init__(self, agent):
        self.agent = agent

    def generate_response(
        self,
        customer_id: UUID,
        conversation_id: UUID,
        message_text: str,
        product_context: ProductContext | None = None,
        history: tuple[ConversationTurn, ...] = (),
    ) -> CommerceAgentResponse:
        config = build_agent_config(str(conversation_id))
        messages = [{"role": "user", "content": message_text}]

        # The in-memory checkpointer is empty after a restart; replay the
        # stored conversation so the agent keeps its context.
        if history and not self.agent.get_state(config).values.get("messages"):
            messages = [
                {
                    "role": "user" if turn.role == "customer" else "assistant",
                    "content": turn.text,
                }
                for turn in history
            ] + messages

        result = self.agent.invoke(
            {"messages": messages},
            config=config,
            context={
                "customer_id": customer_id,
                "product_context": product_context,
            },
        )

        messages = result["messages"]

        if not messages:
            raise ValueError("Agent returned no messages.")

        reply = messages[-1].content

        if not isinstance(reply, str):
            raise ValueError("Agent returned a non-text response.")

        latest_human_index = next(
            (
                index
                for index in range(len(messages) - 1, -1, -1)
                if isinstance(messages[index], HumanMessage)
            ),
            -1,
        )

        if latest_human_index == -1:
            raise ValueError("Agent response has no human message.")

        turn_messages = messages[latest_human_index + 1:]

        return CommerceAgentResponse(
            text=reply,
            products=self._extract_products(turn_messages),
            checkout=self._extract_checkout(turn_messages),
        )

    @staticmethod
    def _extract_checkout(messages: list[Any]) -> dict[str, Any] | None:
        """Return the artifact of this turn's last checkout preview."""

        previews = [
            message
            for message in messages
            if isinstance(message, ToolMessage)
            and message.name == "preview_checkout"
        ]

        if not previews or not isinstance(previews[-1].artifact, dict):
            return None

        return previews[-1].artifact

    @staticmethod
    def _extract_products(
        messages: list[Any],
    ) -> list[dict[str, Any]]:
        products_by_id: dict[str, dict[str, Any]] = {}

        for message in messages:
            if not isinstance(message, ToolMessage):
                continue

            if message.name != "search_products":
                continue

            if not isinstance(message.content, str):
                continue

            try:
                data = json.loads(message.content)
            except json.JSONDecodeError:
                continue

            for product in data.get("products", []):
                product_id = product.get("id")

                if product_id:
                    products_by_id[product_id] = product

        return list(products_by_id.values())

    def generate_reply(
        self,
        customer_id: UUID,
        conversation_id: UUID,
        message_text: str,
    ) -> str:
        response = self.generate_response(
            customer_id=customer_id,
            conversation_id=conversation_id,
            message_text=message_text,
        )

        return response.text
