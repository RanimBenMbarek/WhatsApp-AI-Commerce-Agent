import asyncio
import httpx

from app.core.config import get_settings


async def main():
    settings = get_settings()

    headers = {
        "Authorization": f"Bearer {settings.whatsapp_access_token}"
    }

    async with httpx.AsyncClient() as client:
        response = await client.get(
            "https://graph.facebook.com/v25.0/me/permissions",
            headers=headers,
        )

    print("HTTP status:", response.status_code)

    if response.is_success:
        permissions = response.json().get("data", [])

        for permission in permissions:
            if permission.get("permission") in {
                "whatsapp_business_messaging",
                "whatsapp_business_management",
            }:
                print(
                    permission["permission"],
                    "=>",
                    permission["status"],
                )
    else:
        print("Response:", response.text[:1000])


if __name__ == "__main__":
    asyncio.run(main())