
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langgraph.checkpoint.memory import InMemorySaver


def test_same_thread_retains_conversation_history():
    checkpointer = InMemorySaver()
    model = FakeListChatModel(
        responses=["Hello!", "Black is your favorite color."]
    )

    agent = create_agent(
        model=model,
        tools=[],
        checkpointer=checkpointer,
    )

    config = {"configurable": {"thread_id": "test-conversation-a"}}

    agent.invoke(
        {"messages": [{"role": "user", "content": "My favorite color is black."}]},
        config=config,
    )

    agent.invoke(
        {"messages": [{"role": "user", "content": "What is my favorite color?"}]},
        config=config,
    )

    saved_state = agent.get_state(config)
    messages = saved_state.values["messages"]

    user_messages = [
        message.content
        for message in messages
        if message.type == "human"
    ]

    assert user_messages == [
        "My favorite color is black.",
        "What is my favorite color?",
    ]


def test_different_threads_have_isolated_conversation_history():
    checkpointer = InMemorySaver()
    model = FakeListChatModel(
        responses=["Hello!", "Hi there!"]
    )

    agent = create_agent(
        model=model,
        tools=[],
        checkpointer=checkpointer,
    )

    thread_a = {"configurable": {"thread_id": "test-conversation-a"}}
    thread_b = {"configurable": {"thread_id": "test-conversation-b"}}

    agent.invoke(
        {"messages": [{"role": "user", "content": "My favorite color is black."}]},
        config=thread_a,
    )

    agent.invoke(
        {"messages": [{"role": "user", "content": "Hello!"}]},
        config=thread_b,
    )

    state_a = agent.get_state(thread_a)
    state_b = agent.get_state(thread_b)

    messages_a = state_a.values["messages"]
    messages_b = state_b.values["messages"]

    user_messages_a = [
        message.content
        for message in messages_a
        if message.type == "human"
    ]
    user_messages_b = [
        message.content
        for message in messages_b
        if message.type == "human"
    ]

    assert "My favorite color is black." in user_messages_a
    assert "My favorite color is black." not in user_messages_b
    assert "Hello!" in user_messages_b
