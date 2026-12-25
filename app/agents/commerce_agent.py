
import logging
import re

from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentState,
    ModelRequest,
    ToolCallRequest,
    ToolErrorMiddleware,
    after_model,
    dynamic_prompt,
)
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
)
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.runtime import Runtime

from app.agents.context import CommerceAgentContext
from app.agents.prompts import build_system_prompt, format_product_context
from app.core.config import get_settings
from app.tools.cart_tools import create_cart_tools
from app.tools.checkout_tools import create_checkout_tools
from app.tools.order_tools import create_order_tools
from app.tools.product_availability import create_product_availability_tool
from app.tools.product_search import create_product_search_tool
from app.tools.store_policy_tool import create_store_policy_tools

logger = logging.getLogger(__name__)

TOOL_FAILURE_MESSAGE = (
    "This operation failed because of a temporary system error. "
    "It did not go through. Do not claim it succeeded."
)

# No tool returns a currency, website, or email address, so any of these
# in a reply was invented by the model.
UNVERIFIED_DETAIL_PATTERNS = {
    "a currency": re.compile(
        r"[$€£¥]|\b(?:USD|EUR|GBP|TND|DT)\b"
        r"|\b(?:dollars?|euros?|dinars?)\b",
        re.IGNORECASE,
    ),
    "a website or URL": re.compile(
        r"https?://|\bwww\.|\b[\w-]+\.(?:com|net|org|tn|fr|shop|store|io)\b",
        re.IGNORECASE,
    ),
    "an email address": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
}
REWRITE_MARKER = "[Reply rewrite required]"
SAFE_REPLY = (
    "Désolé, je ne peux pas confirmer cette information pour le moment.\n"
    "Sorry, I can't confirm that information right now."
)


@dynamic_prompt
def product_context_prompt(request: ModelRequest) -> str:
    context = request.runtime.context or {}

    return request.system_message.content + format_product_context(
        context.get("product_context")
    )


def find_unverified_details(text: str) -> list[str]:
    return [
        detail
        for detail, pattern in UNVERIFIED_DETAIL_PATTERNS.items()
        if pattern.search(text)
    ]


@after_model(can_jump_to=["model"])
def unverified_detail_guard(
    state: AgentState,
    runtime: Runtime[CommerceAgentContext],
) -> dict | None:
    """Ask for one rewrite of a final reply with invented details, then
    replace it with a safe reply if the rewrite still has them."""

    messages = state["messages"]
    reply = messages[-1]

    if (
        not isinstance(reply, AIMessage)
        or reply.tool_calls
        or not isinstance(reply.content, str)
    ):
        return None

    details = find_unverified_details(reply.content)

    if not details:
        return None

    latest_human_index = max(
        (
            index
            for index, message in enumerate(messages)
            if isinstance(message, HumanMessage)
        ),
        default=-1,
    )
    already_rewritten = any(
        isinstance(message, SystemMessage)
        and message.content.startswith(REWRITE_MARKER)
        for message in messages[latest_human_index + 1:]
    )

    logger.warning(
        "Agent reply contained unverified details: details=%s, rewritten=%s",
        details,
        already_rewritten,
    )

    if already_rewritten:
        return {"messages": [AIMessage(id=reply.id, content=SAFE_REPLY)]}

    return {
        "messages": [
            RemoveMessage(id=reply.id),
            SystemMessage(
                content=(
                    f"{REWRITE_MARKER} Your draft reply was not sent because "
                    f"it contained {', '.join(details)}. No tool provided "
                    "this information. Rewrite the reply without any "
                    "currency, website, URL, or email address. Give prices "
                    "as plain numbers, and say a price is not confirmed only "
                    "when the tool marked it as demo."
                )
            ),
        ],
        "jump_to": "model",
    }


def handle_tool_error(error: Exception, request: ToolCallRequest) -> str:
    logger.error(
        "Agent tool failed: tool=%s, error_type=%s",
        request.tool_call["name"],
        type(error).__name__,
    )
    return TOOL_FAILURE_MESSAGE


def create_commerce_agent(
    checkpointer=None,
):
    """Build the commerce agent.

    Cart tools are added only when trusted application code supplies
    a customer ID. Never obtain this ID from the LLM.
    """
    settings = get_settings()

    if not settings.openai_api_key:
        raise ValueError(
            "OPENAI_API_KEY must be configured before creating the agent."
        )

    llm = ChatOpenAI(
        model="gpt-4o-mini",
        api_key=settings.openai_api_key,
        temperature=0.0,
    )
    tools = [
        create_product_search_tool(),
        create_product_availability_tool(),
        *create_cart_tools(),
        *create_checkout_tools(),
        *create_order_tools(),
        *create_store_policy_tools(),
    ]

    if checkpointer is None:
        checkpointer = InMemorySaver()

    return create_agent(
        model=llm,
        tools=tools,
        system_prompt=build_system_prompt(settings.orders_enabled),
        checkpointer=checkpointer,
        context_schema=CommerceAgentContext,
        middleware=[
            product_context_prompt,
            unverified_detail_guard,
            ToolErrorMiddleware(handle_tool_error),
        ],
    )
