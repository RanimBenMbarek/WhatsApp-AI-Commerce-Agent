import asyncio
import httpx

from app.core.config import get_settings


async def main():
    settings = get_settings()

    waba_id = "1671890451264717"
    url = (
        f"https://graph.facebook.com/v25.0/"
        f"{waba_id}/subscribed_apps"
    )

    headers = {
        "Authorization": f"Bearer {settings.whatsapp_access_token}"
    }

    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(url, headers=headers)

    print("HTTP status:", response.status_code)
    print("Response:", response.text)


if __name__ == "__main__":
    asyncio.run(main())