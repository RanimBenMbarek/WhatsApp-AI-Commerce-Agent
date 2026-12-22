"""Real-model check that a restarted agent keeps the conversation context.

Opt-in: RUN_LLM_TESTS=1. Calls OpenAI and reads the catalog. No customer
ID is given, so cart tools cannot write. Results are not deterministic.
"""

import os
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.commerce_agent import create_commerce_agent
from app.schemas.commerce import ConversationTurn
from app.services.commerce_agent_service import CommerceAgentService

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LLM_TESTS") != "1",
    reason="Real-model tests are disabled.",
)


def test_agent_remembers_the_conversation_after_a_restart():
    conversation_id = uuid4()
    first_question = "Show me black dresses"

    before = CommerceAgentService(
        create_commerce_agent(checkpointer=InMemorySaver())
    ).generate_response(None, conversation_id, first_question)

    history = (
        ConversationTurn("customer", first_question),
        ConversationTurn("assistant", before.text),
    )
    restarted = CommerceAgentService(create_commerce_agent(checkpointer=InMemorySaver()))

    with_history = restarted.generate_response(
        None, conversation_id, "What did I ask you before?", history=history
    )
    print(f"\n  before restart: {before.text!r}\n  after restart:  {with_history.text!r}")

    reply = with_history.text.lower()
    assert "black" in reply and "dress" in reply, with_history.text
