
import hashlib
import hmac

import requests

from app.core.config import get_settings


settings = get_settings()

url = "http://127.0.0.1:8000/api/v1/webhooks/whatsapp"

# A small example webhook payload
payload = b"""
{
    "object": "whatsapp_business_account",
    "entry": [
        {
            "changes": [
                {
                    "field": "messages",
                    "value": {
                        "contacts": [
                            {
                                "wa_id": "21612345678",
                                "profile": {
                                    "name": "Sarah"
                                }
                            }
                        ],
                        "messages": [
                            {
                                "id": "wamid.example123",
                                "from": "21612345678",
                                "type": "text",
                                "text": {
                                    "body": "Hello, do you have this dress?"
                                }
                            }
                        ]
                    }
                }
            ]
        }
    ]
}
"""

# Generate the signature exactly as Meta does
signature = "sha256=" + hmac.new(
    key=settings.meta_app_secret.encode("utf-8"),
    msg=payload,
    digestmod=hashlib.sha256,
).hexdigest()

# Send a request with a valid signature
response = requests.post(
    url,
    data=payload,
    headers={
        "Content-Type": "application/json",
        "X-Hub-Signature-256": signature,
    },
)

print("Valid signature test:", response.status_code, response.text)

# Send the same payload with an invalid signature
response = requests.post(
    url,
    data=payload,
    headers={
        "Content-Type": "application/json",
        "X-Hub-Signature-256": "sha256=invalid",
    },
)

print("Invalid signature test:", response.status_code, response.text)
