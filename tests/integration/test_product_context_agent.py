import re
from uuid import uuid4

from langchain.agents import create_agent
from langchain.tools import tool
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from app.agents.commerce_agent import product_context_prompt
from app.agents.context import CommerceAgentContext
from app.agents.prompts import SYSTEM_PROMPT
from app.schemas.commerce import ContextProduct, ProductContext
from app.services.commerce_agent_service import CommerceAgentService

SELECTED_PRODUCT_PATTERN = re.compile(r"Selected product: .+ \(product_id: ([0-9a-f-]{36})\)")


class SelectedProductModel(BaseChatModel):
    """Calls check_product_availability for the product named in the system prompt."""

    calls: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "selected-product-model"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls.append(list(messages))

        if isinstance(messages[-1], ToolMessage):
            reply = AIMessage(content=f"Availability: {messages[-1].content}")
        else:
            system_prompt = next(
                message.content for message in messages if isinstance(message, SystemMessage)
            )
            match = SELECTED_PRODUCT_PATTERN.search(system_prompt)

            reply = (
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "check_product_availability",
                            "args": {"product_id": match.group(1), "size": "M"},
                            "id": "call-1",
                        }
                    ],
                )
                if match
                else AIMessage(content="Which product do you mean?")
            )

        return ChatResult(generations=[ChatGeneration(message=reply)])


def build_service(model, checked_product_ids: list[str]) -> CommerceAgentService:
    @tool
    def check_product_availability(product_id: str, size: str | None = None) -> str:
        """Check matching variants for a product."""

        checked_product_ids.append(product_id)
        return f"{product_id} size {size}: available"

    agent = create_agent(
        model=model,
        tools=[check_product_availability],
        system_prompt=SYSTEM_PROMPT,
        checkpointer=InMemorySaver(),
        context_schema=CommerceAgentContext,
        middleware=[product_context_prompt],
    )

    return CommerceAgentService(agent)


def test_follow_up_uses_database_selection_after_memory_is_lost():
    first_id, second_id = uuid4(), uuid4()
    product_context = ProductContext(
        shown_products=(
            ContextProduct(1, first_id, "Black Ribbed Midi Dress"),
            ContextProduct(2, second_id, "Ribbed Slit Wrap Dress"),
        ),
        selected_product=ContextProduct(2, second_id, "Ribbed Slit Wrap Dress"),
    )
    model = SelectedProductModel()
    checked_product_ids: list[str] = []

    response = build_service(model, checked_product_ids).generate_response(
        customer_id=uuid4(),
        conversation_id=uuid4(),
        message_text="Does it come in size M?",
        product_context=product_context,
    )

    assert checked_product_ids == [str(second_id)]
    assert response.text == f"Availability: {second_id} size M: available"

    system_prompt = model.calls[0][0].content
    assert system_prompt.startswith(SYSTEM_PROMPT)
    assert f"2. Ribbed Slit Wrap Dress (product_id: {second_id})" in system_prompt


def test_without_product_context_the_prompt_is_unchanged():
    model = SelectedProductModel()
    checked_product_ids: list[str] = []

    response = build_service(model, checked_product_ids).generate_response(
        customer_id=uuid4(),
        conversation_id=uuid4(),
        message_text="Does it come in size M?",
    )

    assert checked_product_ids == []
    assert response.text == "Which product do you mean?"
    assert model.calls[0][0].content == SYSTEM_PROMPT
