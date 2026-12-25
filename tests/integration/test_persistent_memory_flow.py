"""Agent memory survives a restart in PostgreSQL, and idle conversations close.

Opt-in: RUN_DB_INTEGRATION_TESTS=1. No model calls: a recording model is used.
Conversation and customer rows run inside one outer transaction that is
always rolled back. PostgresSaver writes with its own autocommit
connections, so each test deletes its checkpoint threads afterwards and
checks that none are left.
"""

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.agents.memory import create_postgres_checkpointer, open_checkpointer_pool
from app.core.config import get_settings
from app.db.session import engine
from app.models import Conversation, Customer
from app.repositories.conversation_repository import ConversationRepository
from app.scripts.prune_agent_memory import threads_to_prune
from app.services.commerce_agent_service import CommerceAgentService
from tests.test_conversation_durability import RecordingModel, make_agent

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_INTEGRATION_TESTS") != "1",
    reason="Database integration tests are disabled.",
)


@pytest.fixture
def db():
    if get_settings().environment.lower() != "development":
        pytest.fail("Database integration tests only run in development.")

    connection = engine.connect()
    outer = connection.begin()
    session = Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        autoflush=False,
        expire_on_commit=False,
    )

    yield session

    session.close()
    outer.rollback()
    connection.close()

    with Session(engine) as check:
        assert check.execute(
            text("select count(*) from customers where whatsapp_id like 'memory-%'")
        ).scalar() == 0


@pytest.fixture
def threads():
    pool = open_checkpointer_pool(get_settings().database_url, max_size=2)
    created: list[str] = []

    yield pool, created

    checkpointer = create_postgres_checkpointer(pool)

    for thread_id in created:
        checkpointer.delete_thread(thread_id)

    with pool.connection() as connection:
        left = connection.execute(
            "select count(*) as n from checkpoints where thread_id = any(%s)", (created,)
        ).fetchone()["n"]

    pool.close()
    assert left == 0


def add_customer(db):
    customer = Customer(whatsapp_id=f"memory-{uuid4().hex[:8]}")
    db.add(customer)
    db.flush()
    return customer


def add_conversation(db, customer, status, idle_hours):
    """Set the last activity at insert time: a trigger resets it on update."""

    conversation = Conversation(
        customer_id=customer.id,
        channel="whatsapp",
        status=status,
        updated_at=datetime.now(timezone.utc) - timedelta(hours=idle_hours),
    )
    db.add(conversation)
    db.flush()
    return conversation


def test_memory_survives_a_restart_without_replay(threads):
    pool, created = threads
    conversation_id = uuid4()
    created.append(str(conversation_id))

    before_restart = RecordingModel()
    CommerceAgentService(
        make_agent(before_restart, create_postgres_checkpointer(pool))
    ).generate_response(None, conversation_id, "Show me black dresses")

    after_restart = RecordingModel()
    CommerceAgentService(
        make_agent(after_restart, create_postgres_checkpointer(pool))
    ).generate_response(None, conversation_id, "And in red?")

    seen = [message.content for message in after_restart.calls[-1]]
    assert seen == ["Show me black dresses", "ok", "And in red?"]


def test_conversation_idle_for_longer_than_the_timeout_is_closed(db):
    customer = add_customer(db)
    idle = add_conversation(db, customer, "open", idle_hours=25)
    repository = ConversationRepository(db)

    assert repository.close_inactive_for_customer(customer.id, timeout_hours=24) == 1
    assert repository.get_open_for_customer(customer.id) is None
    db.refresh(idle)
    assert idle.status == "closed"


def test_recent_conversation_stays_open(db):
    customer = add_customer(db)
    recent = add_conversation(db, customer, "open", idle_hours=23)
    repository = ConversationRepository(db)

    assert repository.close_inactive_for_customer(customer.id, timeout_hours=24) == 0
    assert repository.get_open_for_customer(customer.id).id == recent.id


def test_prune_selects_only_old_closed_conversations_with_memory(db, threads):
    pool, created = threads
    customer = add_customer(db)
    old_closed = add_conversation(db, customer, "closed", idle_hours=31 * 24)
    recent_closed = add_conversation(db, customer, "closed", idle_hours=2 * 24)
    old_without_memory = add_conversation(db, customer, "closed", idle_hours=31 * 24)
    checkpointer = create_postgres_checkpointer(pool)

    for conversation in (old_closed, recent_closed):
        created.append(str(conversation.id))
        CommerceAgentService(make_agent(RecordingModel(), checkpointer)).generate_response(
            None, conversation.id, "Hi"
        )

    assert threads_to_prune(db, days=30, customer_id=None) == [str(old_closed.id)]
    assert sorted(threads_to_prune(db, days=30, customer_id=customer.id)) == sorted(
        [str(old_closed.id), str(recent_closed.id)]
    )
    assert str(old_without_memory.id) not in threads_to_prune(db, days=30, customer_id=customer.id)
    assert db.scalar(select(func.count()).select_from(Conversation).where(Conversation.customer_id == customer.id)) == 3
