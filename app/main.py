from contextlib import asynccontextmanager

from fastapi import FastAPI
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.commerce_agent import create_commerce_agent
from app.agents.memory import create_postgres_checkpointer, open_checkpointer_pool
from app.api.router import api_router
from app.core.config import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.settings = settings
    pool = None

    if settings.agent_memory == "postgres":
        pool = open_checkpointer_pool(settings.database_url)
        checkpointer = create_postgres_checkpointer(pool)
    else:
        checkpointer = InMemorySaver()

    app.state.checkpointer = checkpointer
    app.state.commerce_agent = create_commerce_agent(
        checkpointer=checkpointer,
    )

    try:
        yield
    finally:
        if pool is not None:
            pool.close()


settings = get_settings()

def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        lifespan=lifespan,
    )

    app.include_router(api_router)
    return app


app = create_app()
