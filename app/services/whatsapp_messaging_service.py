import logging
import re

import httpx

from app.core.config import Settings

logger = logging.getLogger(__name__)

# Meta echoes the access token in some error messages, such as code 190.
ACCESS_TOKEN_PATTERN = re.compile(r"EAA[A-Za-z0-9]+")
MAX_LOGGED_ERROR_MESSAGE_LENGTH = 200


class WhatsAppApiError(httpx.HTTPStatusError):
    """An error response from the WhatsApp Cloud API, with Meta's error code."""

    def __init__(self, response: httpx.Response):
        try:
            body = response.json()
        except ValueError:
            body = None

        error = body.get("error") if isinstance(body, dict) else None

        if not isinstance(error, dict):
            error = {}

        self.error_code = error.get("code")
        self.error_subcode = error.get("error_subcode")
        self.error_message = error.get("message")

        super().__init__(
            f"WhatsApp API returned HTTP {response.status_code} "
            f"(error code {self.error_code}).",
            request=response.request,
            response=response,
        )


class WhatsAppMessagingService:
    """Send messages through the WhatsApp Cloud API."""

    GRAPH_API_VERSION = "v25.0"

    def __init__(self, settings: Settings):
        self.settings = settings

    async def send_text_message(
        self,
        recipient: str,
        message: str,
    ) -> dict:
        """Send a text message to a WhatsApp recipient."""

        return await self._post_message(
            {
                "to": recipient,
                "type": "text",
                "text": {
                    "preview_url": False,
                    "body": message,
                },
            }
        )

    async def send_image_message(
        self,
        recipient: str,
        image_url: str,
        caption: str | None = None,
    ) -> dict:
        """Send an image message to a WhatsApp recipient."""

        image_payload = {"link": image_url}

        if caption:
            image_payload["caption"] = caption

        return await self._post_message(
            {
                "to": recipient,
                "type": "image",
                "image": image_payload,
            }
        )

    async def send_interactive_message(
        self,
        recipient: str,
        interactive: dict,
    ) -> dict:
        """Send an interactive message, such as a carousel."""

        return await self._post_message(
            {
                "to": recipient,
                "type": "interactive",
                "interactive": interactive,
            }
        )

    async def _post_message(self, message: dict) -> dict:
        if not self.settings.whatsapp_access_token:
            raise ValueError("WhatsApp access token is not configured.")

        if not self.settings.whatsapp_phone_number_id:
            raise ValueError("WhatsApp phone number ID is not configured.")

        url = (
            f"https://graph.facebook.com/"
            f"{self.GRAPH_API_VERSION}/"
            f"{self.settings.whatsapp_phone_number_id}/messages"
        )

        headers = {
            "Authorization": (
                f"Bearer {self.settings.whatsapp_access_token}"
            ),
            "Content-Type": "application/json",
        }

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            **message,
        }

        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                url,
                headers=headers,
                json=payload,
            )

        if response.is_error:
            error = WhatsAppApiError(response)
            logger.warning(
                "WhatsApp API error: status=%s, code=%s, subcode=%s, message=%s",
                response.status_code,
                error.error_code,
                error.error_subcode,
                self._sanitize_error_message(error.error_message),
            )
            raise error

        return response.json()

    def _sanitize_error_message(self, message: object) -> str | None:
        if not isinstance(message, str):
            return None

        message = message.replace(
            self.settings.whatsapp_access_token,
            "[redacted]",
        )
        message = ACCESS_TOKEN_PATTERN.sub("[redacted]", message)

        return message[:MAX_LOGGED_ERROR_MESSAGE_LENGTH]
