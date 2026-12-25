"""Delete agent memory of old closed conversations, or of one customer.

Only the LangGraph checkpoints are deleted; the messages table keeps the
text history. Dry run by default.
Run with: python -m app.scripts.prune_agent_memory [--days 30] [--customer ID] [--apply]
"""

import argparse
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.agents.memory import create_postgres_checkpointer, open_checkpointer_pool
from app.core.config import get_settings
from app.db.session import SessionLocal


THREADS_SQL = """
select c.id::text
from conversations c
where c.id::text in (select distinct thread_id from checkpoints)
  and {condition}
order by c.updated_at
"""
OLD_CLOSED = "c.status = 'closed' and c.updated_at < now() - make_interval(days => :days)"
OF_CUSTOMER = "c.customer_id = :customer_id"


def threads_to_prune(db: Session, days: int, customer_id: UUID | None) -> list[str]:
    """Conversation IDs with stored memory to delete."""

    if customer_id is not None:
        sql, params = THREADS_SQL.format(condition=OF_CUSTOMER), {"customer_id": customer_id}
    else:
        sql, params = THREADS_SQL.format(condition=OLD_CLOSED), {"days": days}

    return list(db.scalars(text(sql), params))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=30, help="closed for more than this many days")
    parser.add_argument("--customer", type=UUID, help="delete all memory of this customer instead")
    parser.add_argument("--apply", action="store_true", help="delete the memory")
    args = parser.parse_args()

    with SessionLocal() as db:
        threads = threads_to_prune(db, args.days, args.customer)

    print(f"Conversations with memory to delete: {len(threads)}")

    if not args.apply or not threads:
        print("Dry run: nothing deleted." if not args.apply else "Nothing to delete.")
        return

    with open_checkpointer_pool(get_settings().database_url, max_size=1) as pool:
        checkpointer = create_postgres_checkpointer(pool)

        for thread_id in threads:
            checkpointer.delete_thread(thread_id)

    print(f"Deleted the memory of {len(threads)} conversations.")


if __name__ == "__main__":
    main()
