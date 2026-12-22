
import pytest

from app.agents.thread_config import build_agent_config


def test_build_agent_config_uses_conversation_id():
    config = build_agent_config("customer-conversation-123")

    assert config == {
        "configurable": {
            "thread_id": "customer-conversation-123",
        }
    }


def test_build_agent_config_strips_whitespace():
    config = build_agent_config("  conversation-123  ")

    assert config["configurable"]["thread_id"] == "conversation-123"


@pytest.mark.parametrize("conversation_id", ["", "   ", None, 123])
def test_build_agent_config_rejects_invalid_id(conversation_id):
    with pytest.raises(ValueError):
        build_agent_config(conversation_id)
