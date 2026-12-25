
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
    wrap_model_call,
)
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
)
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.runtime import Runtime

from app.agents.context import CommerceAgentContext
from app.agents.prompts import build_system_prompt, format_product_context
from app.schemas.commerce import ProductContext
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
# Products reach the customer only as a carousel built from search_products.
# A reply announcing products in a turn without any tool call shows nothing.
PRESENTED_PRODUCTS = re.compile(
    r"\b(?:here are|here's|i've found|i found|i have found|take a look at|"
    r"check out|voici|voilà|j'ai trouvé)\b[^.!?\n]{0,60}?"
    r"\b(?:dresses|robes|shoes|chaussures|heels|sandals|skirts|jupes|tops|"
    r"blouses|shirts|t-shirts|bikinis|swimsuits|maillots|pajamas|pyjamas|"
    r"nightgowns|options|products|produits|items|articles|pieces|styles|"
    r"models|modèles|picks|choices)\b",
    re.IGNORECASE,
)
PRODUCTS_NOT_SHOWN = "products without searching, so the customer would see none"
PRODUCTS_FALLBACK = (
    "Quels articles souhaitez-vous voir ?\n"
    "Which items would you like me to show you?"
)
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


def recent_messages(messages: list[AnyMessage], limit: int) -> list[AnyMessage]:
    """Keep about the last `limit` messages, starting at a customer message
    so no tool result is separated from its call. The current turn is always
    kept whole."""

    if len(messages) <= limit:
        return messages

    human_indexes = [
        index for index, message in enumerate(messages)
        if isinstance(message, HumanMessage)
    ]

    if not human_indexes:
        return messages

    start = next(
        (index for index in human_indexes if index >= len(messages) - limit),
        human_indexes[-1],
    )

    return messages[start:]


def recent_messages_only(limit: int):
    """Send the model only the recent messages; the stored state keeps all."""

    @wrap_model_call
    def trim_model_input(request: ModelRequest, handler):
        return handler(
            request.override(messages=recent_messages(request.messages, limit))
        )

    return trim_model_input


def find_unverified_details(text: str) -> list[str]:
    return [
        detail
        for detail, pattern in UNVERIFIED_DETAIL_PATTERNS.items()
        if pattern.search(text)
    ]


def presents_products_without_search(
    text: str,
    turn_messages: list[AnyMessage],
    product_context: ProductContext | None,
) -> bool:
    """True when a reply presents products although no tool ran this turn."""

    if any(
        isinstance(message, AIMessage) and message.tool_calls
        for message in turn_messages
    ):
        return False

    if PRESENTED_PRODUCTS.search(text):
        return True

    shown = product_context.shown_products if product_context else ()
    return sum(product.name in text for product in shown) >= 2


@after_model(can_jump_to=["model"])
def unverified_detail_guard(
    state: AgentState,
    runtime: Runtime[CommerceAgentContext],
) -> dict | None:
    """Ask for one rewrite of a final reply with invented details, or that
    presents products no tool returned, then replace it with a safe reply
    if the rewrite still has the problem."""

    messages = state["messages"]
    reply = messages[-1]

    if (
        not isinstance(reply, AIMessage)
        or reply.tool_calls
        or not isinstance(reply.content, str)
    ):
        return None

    latest_human_index = max(
        (
            index
            for index, message in enumerate(messages)
            if isinstance(message, HumanMessage)
        ),
        default=-1,
    )
    turn_messages = messages[latest_human_index + 1:]
    details = find_unverified_details(reply.content)
    products_not_shown = presents_products_without_search(
        reply.content,
        turn_messages,
        (runtime.context or {}).get("product_context"),
    )

    if not details and not products_not_shown:
        return None

    problems = details + ([PRODUCTS_NOT_SHOWN] if products_not_shown else [])
    already_rewritten = any(
        isinstance(message, SystemMessage)
        and message.content.startswith(REWRITE_MARKER)
        for message in turn_messages
    )

    logger.warning(
        "Agent reply was flagged: problems=%s, rewritten=%s",
        problems,
        already_rewritten,
    )

    if already_rewritten:
        return {
            "messages": [
                AIMessage(
                    id=reply.id,
                    content=SAFE_REPLY if details else PRODUCTS_FALLBACK,
                )
            ]
        }

    instructions = []

    if details:
        instructions.append(
            "No tool provided this information. Rewrite the reply without "
            "any currency, website, URL, or email address. Give prices as "
            "plain numbers, and say a price is not confirmed only when the "
            "tool marked it as demo."
        )

    if products_not_shown:
        instructions.append(
            "Products are shown only through search_products, which was not "
            "called in this turn. Call search_products now, or answer "
            "without presenting or listing products."
        )

    return {
        "messages": [
            RemoveMessage(id=reply.id),
            SystemMessage(
                content=(
                    f"{REWRITE_MARKER} Your draft reply was not sent because "
                    f"it contained {', '.join(problems)}. "
                    + " ".join(instructions)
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
            recent_messages_only(settings.agent_context_messages),
            product_context_prompt,
            unverified_detail_guard,
            ToolErrorMiddleware(handle_tool_error),
        ],
    )
