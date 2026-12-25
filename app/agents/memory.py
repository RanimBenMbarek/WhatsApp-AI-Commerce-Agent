from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from sqlalchemy.engine import make_url


def to_psycopg_conninfo(database_url: str) -> str:
    """Turn a SQLAlchemy URL such as postgresql+psycopg://... into a libpq URL."""

    return make_url(database_url).set(drivername="postgresql").render_as_string(
        hide_password=False
    )


def open_checkpointer_pool(database_url: str, max_size: int = 5) -> ConnectionPool:
    """Open the connection pool PostgresSaver needs: autocommit, dict rows."""

    return ConnectionPool(
        conninfo=to_psycopg_conninfo(database_url),
        min_size=1,
        max_size=max_size,
        open=True,
        kwargs={
            "autocommit": True,
            "row_factory": dict_row,
            "prepare_threshold": 0,
            "sslmode": "require",
        },
    )


def create_postgres_checkpointer(pool: ConnectionPool) -> PostgresSaver:
    return PostgresSaver(pool)
