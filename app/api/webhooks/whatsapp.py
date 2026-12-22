
import hashlib
import hmac
from itertools import product

from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from starlette.concurrency import run_in_threadpool
from app.schemas.commerce import CommerceAgentResponse
from app.services.checkout_confirmation_service import handle_checkout_reply
from app.services.commerce_agent_service import CommerceAgentService
from app.services.incoming_message_service import process_incoming_message
from app.services.incoming_message_service import (
    IncomingMessageResult,
    IncomingMessageService,
)
from app.services.outgoing_message_service import OutgoingMessageService
from app.services.whatsapp_messaging_service import (
    WhatsAppApiError,
    WhatsAppMessagingService,
)
from app.services.whatsapp_webhook_parser import (
    IncomingWhatsAppMessage,
    parse_failed_statuses,
    parse_incoming_messages,
)
from app.utils.checkout_buttons import parse_checkout_button
from app.utils.product_cards import (
    MAX_CAROUSEL_BODY_LENGTH,
    MIN_CAROUSEL_CARDS,
    select_carousel_products,
)
from app.utils.whatsapp_format import to_whatsapp_text
from app.utils.product_images import (
    get_product_image_caption,
    get_product_image_url,
)

router = APIRouter(prefix="/webhooks/whatsapp", tags=["WhatsApp"])

import logging

logger = logging.getLogger(__name__)

UNSUPPORTED_MESSAGE_TYPE_ERROR = 131051
MAX_FALLBACK_IMAGES = 2
DEFAULT_CAROUSEL_BODY = "Here are the products I found 👇"
PRODUCT_SELECTED_MARKER = "[Product selected from carousel]"
PRODUCT_SELECTION_FAILED_INPUT = (
    "[Product selection failed] The customer tapped the button on a "
    "product card that is no longer available."
)
FALLBACK_REPLY = (
    "Désolé, un problème technique m'a empêché de répondre. "
    "Merci de vérifier avec moi avant de répéter une action.\n"
    "Sorry, a technical problem stopped me from replying. "
    "Please check with me before repeating an action."
)
UNSUPPORTED_MESSAGE_REPLY = (
    "Désolé, je ne peux lire que les messages texte pour le moment. "
    "Pouvez-vous écrire votre demande ?\n"
    "Sorry, I can only read text messages for now. "
    "Could you type your request?"
)
CONFIRMATION_NOT_SENT_REPLY = (
    "Désolé, le bouton de confirmation n'a pas pu être envoyé. "
    "Aucune commande n'a été passée. Demandez à nouveau le récapitulatif.\n"
    "Sorry, the confirmation button could not be sent. No order was "
    "placed. Please ask for the summary again."
)

@router.get("")
async def verify_whatsapp_webhook(
    request: Request,
    mode: str | None = Query(default=None, alias="hub.mode"),
    verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    challenge: str | None = Query(default=None, alias="hub.challenge"),
) -> Response:
    """Verify the WhatsApp webhook subscription with Meta."""

    settings = request.app.state.settings
    print("Webhook mode:", repr(mode))
    print("Verify token provided:", verify_token is not None)
    print("Verify token matches:", verify_token == settings.whatsapp_verify_token)
    print("Challenge provided:", challenge is not None)

    if (
        mode == "subscribe"
        and verify_token == settings.whatsapp_verify_token
        and challenge is not None
    ):
        return Response(
            content=challenge,
            media_type="text/plain",
            status_code=status.HTTP_200_OK,
        )

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Webhook verification failed.",
    )


@router.post("")
async def receive_whatsapp_webhook(request: Request) -> dict:
    """Receive, process, and respond to incoming WhatsApp messages."""

    settings = request.app.state.settings
    app_secret = settings.meta_app_secret
    signature = request.headers.get("X-Hub-Signature-256")

    # 1. Verify Meta's signature.
    if not app_secret or not signature:
        logger.warning(
            "WhatsApp webhook rejected: app_secret_configured=%s, "
            "signature_header_present=%s",
            bool(app_secret),
            bool(signature),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid webhook signature.",
        )

    body = await request.body()

    expected_signature = "sha256=" + hmac.new(
        key=app_secret.encode("utf-8"),
        msg=body,
        digestmod=hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected_signature, signature):
        logger.warning(
            "WhatsApp webhook signature mismatch: body_length=%s, "
            "signature_header_present=%s",
            len(body),
            True,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid webhook signature.",
        )

    logger.info(
        "WhatsApp webhook signature verified: body_length=%s",
        len(body),
    )
    # 2. Parse the JSON payload.
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON payload.",
        ) from None

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid webhook payload.",
        )

    for failed_status in parse_failed_statuses(payload):
        logger.warning(
            "WhatsApp message delivery failed: message_id=%s, "
            "error_codes=%s, error_titles=%s",
            failed_status.message_id,
            failed_status.error_codes,
            failed_status.error_titles,
        )

    # 3. Extract incoming text messages.
    incoming_messages = parse_incoming_messages(payload)

    # 4. Prepare services.
    agent_service = CommerceAgentService(
        agent=request.app.state.commerce_agent,
    )

    whatsapp_service = WhatsAppMessagingService(settings)

    outgoing_service = OutgoingMessageService(
        whatsapp_service=whatsapp_service,
    )

    messages_saved = 0
    duplicates_ignored = 0
    replies_sent = 0

    # 5. Process each incoming message.
    for message in incoming_messages:

        # Synchronous database work in a worker thread.
        result = await run_in_threadpool(
            process_incoming_message,
            message,
        )

        if result.is_duplicate:
            duplicates_ignored += 1
            continue

        messages_saved += 1

        if message.unsupported_type is not None:
            if await send_fixed_reply(
                outgoing_service=outgoing_service,
                conversation_id=result.conversation_id,
                recipient=message.sender_whatsapp_id,
                message_text=UNSUPPORTED_MESSAGE_REPLY,
            ):
                replies_sent += 1
            continue

        checkout_button = parse_checkout_button(message.button_payload)

        if checkout_button is not None:
            if await answer_checkout_reply(
                settings=settings,
                outgoing_service=outgoing_service,
                message=message,
                result=result,
                checkout_button=checkout_button,
            ):
                replies_sent += 1
            continue

        # 6. Generate and send the reply. The inbound message is already
        # committed, so a webhook retry would be skipped as a duplicate:
        # failures from here on are answered with a fallback instead.
        if await respond_to_message(
            agent_service=agent_service,
            outgoing_service=outgoing_service,
            message=message,
            result=result,
        ):
            replies_sent += 1

    logger.info(
        "Webhook processing result: received=%s, saved=%s, "
        "duplicates=%s, replies=%s",
        len(incoming_messages),
        messages_saved,
        duplicates_ignored,
        replies_sent,
    )

    return {
        "status": "received",
        "messages_received": len(incoming_messages),
        "messages_saved": messages_saved,
        "duplicates_ignored": duplicates_ignored,
        "replies_sent": replies_sent,
    }


async def respond_to_message(
    agent_service: CommerceAgentService,
    outgoing_service: OutgoingMessageService,
    message: IncomingWhatsAppMessage,
    result: IncomingMessageResult,
) -> bool:
    """Reply to one saved message; return whether the agent's reply was sent."""

    try:
        # agent.invoke() is synchronous, so run it in a worker thread.
        agent_response = await run_in_threadpool(
            agent_service.generate_response,
            result.customer_id,
            result.conversation_id,
            build_agent_input(message, result),
            result.product_context,
            result.history,
        )
    except Exception as error:
        logger.error(
            "Agent failed to generate a reply: conversation_id=%s, "
            "error_type=%s",
            result.conversation_id,
            type(error).__name__,
        )
        await send_fixed_reply(
            outgoing_service=outgoing_service,
            conversation_id=result.conversation_id,
            recipient=message.sender_whatsapp_id,
            message_text=FALLBACK_REPLY,
        )
        return False

    try:
        await send_agent_reply(
            outgoing_service=outgoing_service,
            conversation_id=result.conversation_id,
            recipient=message.sender_whatsapp_id,
            agent_response=agent_response,
        )
    except httpx.HTTPError as error:
        logger.error(
            "Sending the agent reply failed: conversation_id=%s, "
            "error_type=%s, error_code=%s",
            result.conversation_id,
            type(error).__name__,
            getattr(error, "error_code", None),
        )
        await send_fixed_reply(
            outgoing_service=outgoing_service,
            conversation_id=result.conversation_id,
            recipient=message.sender_whatsapp_id,
            message_text=FALLBACK_REPLY,
        )
        return False
    except Exception as error:
        # Not a sending error, so the reply may already have been
        # delivered; a fallback could contradict it.
        logger.error(
            "Agent reply could not be completed: conversation_id=%s, "
            "error_type=%s",
            result.conversation_id,
            type(error).__name__,
        )
        return False

    if agent_response.checkout is not None:
        try:
            await outgoing_service.send_checkout_confirmation_and_save(
                conversation_id=result.conversation_id,
                recipient=message.sender_whatsapp_id,
                checkout=agent_response.checkout,
            )
        except Exception as error:
            logger.error(
                "Checkout confirmation could not be sent or saved: "
                "conversation_id=%s, error_type=%s, error_code=%s",
                result.conversation_id,
                type(error).__name__,
                getattr(error, "error_code", None),
            )
            await send_fixed_reply(
                outgoing_service=outgoing_service,
                conversation_id=result.conversation_id,
                recipient=message.sender_whatsapp_id,
                message_text=CONFIRMATION_NOT_SENT_REPLY,
            )

    return True


async def answer_checkout_reply(
    settings,
    outgoing_service: OutgoingMessageService,
    message: IncomingWhatsAppMessage,
    result: IncomingMessageResult,
    checkout_button: tuple[str, str],
) -> bool:
    """Handle a Confirm or Cancel tap without the agent."""

    action, token = checkout_button

    try:
        reply = await run_in_threadpool(
            handle_checkout_reply,
            settings,
            result.customer_id,
            result.conversation_id,
            action,
            token,
            message.context_message_id,
        )
    except Exception as error:
        logger.error(
            "Checkout reply failed: conversation_id=%s, action=%s, "
            "error_type=%s",
            result.conversation_id,
            action,
            type(error).__name__,
        )
        reply = FALLBACK_REPLY

    return await send_fixed_reply(
        outgoing_service=outgoing_service,
        conversation_id=result.conversation_id,
        recipient=message.sender_whatsapp_id,
        message_text=reply,
    )


async def send_fixed_reply(
    outgoing_service: OutgoingMessageService,
    conversation_id: UUID,
    recipient: str,
    message_text: str,
) -> bool:
    """Send a reply that needs no agent; return whether it was sent and saved."""

    try:
        await outgoing_service.send_and_save(
            conversation_id=conversation_id,
            recipient=recipient,
            message_text=message_text,
        )
    except Exception as error:
        logger.error(
            "Fixed reply could not be sent or saved: conversation_id=%s, "
            "error_type=%s, error_code=%s",
            conversation_id,
            type(error).__name__,
            getattr(error, "error_code", None),
        )
        return False

    return True


def build_agent_input(
    message: IncomingWhatsAppMessage,
    result: IncomingMessageResult,
) -> str:
    """Describe a button tap to the agent using backend-verified data only."""

    if message.button_payload is None:
        return message.text

    selection = result.product_selection

    if selection is None:
        logger.warning(
            "Rejected product selection: conversation_id=%s, payload=%s, "
            "context_message_id=%s",
            result.conversation_id,
            message.button_payload,
            message.context_message_id,
        )
        return PRODUCT_SELECTION_FAILED_INPUT

    return (
        f"{PRODUCT_SELECTED_MARKER} {selection.product_name} "
        f"(product_id: {selection.product_id})"
    )


async def send_agent_reply(
    outgoing_service: OutgoingMessageService,
    conversation_id: UUID,
    recipient: str,
    agent_response: CommerceAgentResponse,
) -> None:
    """Send the agent's text with its products as a carousel when possible."""

    carousel_products = select_carousel_products(agent_response.products)
    reply_text = to_whatsapp_text(agent_response.text)
    text_sent = False

    if len(carousel_products) >= MIN_CAROUSEL_CARDS:
        if len(reply_text) > MAX_CAROUSEL_BODY_LENGTH:
            await outgoing_service.send_and_save(
                conversation_id=conversation_id,
                recipient=recipient,
                message_text=reply_text,
            )
            text_sent = True

        try:
            await outgoing_service.send_product_carousel_and_save(
                conversation_id=conversation_id,
                recipient=recipient,
                body_text=(
                    DEFAULT_CAROUSEL_BODY
                    if text_sent
                    else reply_text
                ),
                products=carousel_products,
            )
            return
        except WhatsAppApiError as error:
            if error.error_code != UNSUPPORTED_MESSAGE_TYPE_ERROR:
                raise

            logger.warning(
                "Carousel message type unsupported; "
                "falling back to product images."
            )

    if not text_sent:
        await outgoing_service.send_and_save(
            conversation_id=conversation_id,
            recipient=recipient,
            message_text=reply_text,
        )

    await send_product_images(
        outgoing_service=outgoing_service,
        conversation_id=conversation_id,
        recipient=recipient,
        products=agent_response.products,
    )


async def send_product_images(
    outgoing_service: OutgoingMessageService,
    conversation_id: UUID,
    recipient: str,
    products: list[dict],
) -> None:
    image_products = select_carousel_products(products)[:MAX_FALLBACK_IMAGES]
    product_ids = [str(product["id"]) for product in image_products]

    for product in image_products:
        await outgoing_service.send_image_and_save(
            conversation_id=conversation_id,
            recipient=recipient,
            image_url=get_product_image_url(product),
            caption=get_product_image_caption(product) or None,
            product_ids=product_ids,
        )

    