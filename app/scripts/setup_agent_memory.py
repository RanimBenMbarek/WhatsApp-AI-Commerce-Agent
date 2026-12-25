"""Create the tables LangGraph's PostgresSaver uses for agent memory.

Creates checkpoints, checkpoint_blobs, checkpoint_writes and
checkpoint_migrations if they do not exist, and enables row level
security on them, like the other tables, so Supabase's public API roles
cannot read conversations. Safe to run again.
Run with: python -m app.scripts.setup_agent_memory
"""

from app.agents.memory import create_postgres_checkpointer, open_checkpointer_pool
from app.core.config import get_settings


CHECKPOINT_TABLES = (
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
    "checkpoint_migrations",
)


def main() -> None:
    with open_checkpointer_pool(get_settings().database_url, max_size=1) as pool:
        create_postgres_checkpointer(pool).setup()

        with pool.connection() as connection:
            for table in CHECKPOINT_TABLES:
                connection.execute(f"alter table public.{table} enable row level security")

    print("Agent memory tables are ready.")


if __name__ == "__main__":
    main()
