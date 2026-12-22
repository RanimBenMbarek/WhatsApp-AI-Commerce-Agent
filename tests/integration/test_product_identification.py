
from uuid import uuid4

from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
)
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from app.services.commerce_agent_service import CommerceAgentService


class RecordingChatModel(BaseChatModel):
    """Deterministic model that records messages received by the graph."""

    calls: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "recording-chat-model"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(
        self,
        messages,
        stop=None,
        run_manager=None,
        **kwargs,
    ):
        self.calls.append(list(messages))

        response = AIMessage(
            content=f"Response {len(self.calls)}"
        )

        return ChatResult(
            generations=[ChatGeneration(message=response)]
        )


def test_agent_preserves_conversation_history_between_turns():
    model = RecordingChatModel()
    checkpointer = InMemorySaver()

    agent = create_agent(
        model=model,
        tools=[],
        system_prompt="You are a helpful shopping assistant.",
        checkpointer=checkpointer,
    )

    service = CommerceAgentService(agent)

    customer_id = uuid4()
    conversation_id = uuid4()

    first_response = service.generate_response(
        customer_id=customer_id,
        conversation_id=conversation_id,
        message_text="Show me black dresses.",
    )

    second_response = service.generate_response(
        customer_id=customer_id,
        conversation_id=conversation_id,
        message_text="Does the second one come in size M?",
    )

    assert first_response.text == "Response 1"
    assert second_response.text == "Response 2"

    assert len(model.calls) == 2

    second_call_messages = model.calls[1]

    human_messages = [
        message.content
        for message in second_call_messages
        if isinstance(message, HumanMessage)
    ]

    assert "Show me black dresses." in human_messages
    assert "Does the second one come in size M?" in human_messages

    assert any(
        isinstance(message, AIMessage)
        and message.content == "Response 1"
        for message in second_call_messages
    )
