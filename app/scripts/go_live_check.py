"""Check whether the WhatsApp agent is ready to go live.

Read-only: it reads settings, the database, and Meta's API, and never
prints secret values. Exits with 1 when something blocks going live.

Run with: python -m app.scripts.go_live_check [--waba-id ID] [--app-id ID]
"""

import argparse
from dataclasses import dataclass

import httpx
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings, get_settings
from app.db.session import SessionLocal
from app.scripts.catalog_readiness import build_report
from app.services.policy_service import StorePolicyService
from app.services.whatsapp_messaging_service import (
    ACCESS_TOKEN_PATTERN,
    WhatsAppApiError,
    WhatsAppMessagingService,
)

OK, WARN, MISSING, BLOCKED = "OK", "WARN", "MISSING", "BLOCKED"
BLOCKING = {MISSING, BLOCKED}
GRAPH_URL = f"https://graph.facebook.com/{WhatsAppMessagingService.GRAPH_API_VERSION}"
EXPIRED_TOKEN_CODE = 190
REQUIRED_SETTINGS = {
    "whatsapp_access_token": "WHATSAPP_ACCESS_TOKEN",
    "whatsapp_phone_number_id": "WHATSAPP_PHONE_NUMBER_ID",
    "whatsapp_verify_token": "WHATSAPP_VERIFY_TOKEN",
    "meta_app_secret": "META_APP_SECRET",
    "openai_api_key": "OPENAI_API_KEY",
}
POLICY_TOPICS = ("delivery", "returns", "refunds", "payments", "cancellations")


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    detail: str = ""


def settings_checks(settings: Settings) -> list[Check]:
    checks = [
        Check(name, OK if getattr(settings, field) else MISSING)
        for field, name in REQUIRED_SETTINGS.items()
    ]

    if settings.shipping_fee is None:
        checks.append(
            Check(
                "SHIPPING_FEE",
                MISSING if settings.orders_enabled else WARN,
                "not set: checkout preview and ordering are unavailable",
            )
        )
    else:
        checks.append(Check("SHIPPING_FEE", OK, str(settings.shipping_fee)))

    checks.append(
        Check("ORDERS_ENABLED", OK, "on" if settings.orders_enabled else "off")
    )

    if not (settings.seller_name and settings.seller_address):
        checks.append(Check("Seller details", WARN, "not set: no invoices"))

    return checks


def meta_checks(
    settings: Settings,
    client: httpx.Client,
    waba_id: str | None = None,
    app_id: str | None = None,
) -> list[Check]:
    if not (settings.whatsapp_access_token and settings.whatsapp_phone_number_id):
        return [Check("Meta API", MISSING, "token or phone number ID not set")]

    headers = {"Authorization": f"Bearer {settings.whatsapp_access_token}"}
    response = client.get(
        f"{GRAPH_URL}/{settings.whatsapp_phone_number_id}",
        params={
            "fields": "display_phone_number,verified_name,name_status,"
            "quality_rating,health_status"
        },
        headers=headers,
    )

    if response.is_error:
        return [_api_error("Access token and phone number", response, settings)]

    phone = response.json()
    checks = [
        Check(
            "Access token and phone number",
            OK,
            f"{phone.get('display_phone_number')} ({phone.get('verified_name')}), "
            f"name status {phone.get('name_status')}, "
            f"quality {phone.get('quality_rating')}",
        ),
        *_health_checks(phone.get("health_status") or {}),
    ]

    if waba_id:
        checks.append(_subscription_check(client, headers, waba_id, app_id, settings))

    return checks


def _health_checks(health: dict) -> list[Check]:
    overall = health.get("can_send_message")

    if overall == "AVAILABLE":
        return [Check("Can send messages", OK)]

    checks = [Check("Can send messages", BLOCKED if overall == "BLOCKED" else WARN, str(overall))]

    for entity in health.get("entities", []):
        for error in entity.get("errors", []):
            checks.append(
                Check(
                    f"  {entity.get('entity_type')}",
                    BLOCKED if entity.get("can_send_message") == "BLOCKED" else WARN,
                    f"{error.get('error_code')}: {error.get('error_description')}",
                )
            )

    return checks


def _subscription_check(
    client: httpx.Client,
    headers: dict,
    waba_id: str,
    app_id: str | None,
    settings: Settings,
) -> Check:
    response = client.get(f"{GRAPH_URL}/{waba_id}/subscribed_apps", headers=headers)

    if response.is_error:
        return _api_error("Webhook subscription", response, settings)

    app_ids = [
        str(app.get("whatsapp_business_api_data", {}).get("id"))
        for app in response.json().get("data", [])
    ]

    if app_id is None:
        return Check(
            "Webhook subscription",
            OK if app_ids else BLOCKED,
            f"{len(app_ids)} app(s) subscribed",
        )

    if app_id in app_ids:
        return Check("Webhook subscription", OK, "this app is subscribed")

    return Check("Webhook subscription", BLOCKED, "this app is not subscribed")


def _api_error(name: str, response: httpx.Response, settings: Settings) -> Check:
    error = WhatsAppApiError(response)

    if error.error_code == EXPIRED_TOKEN_CODE:
        return Check(name, BLOCKED, "access token expired or invalid (190)")

    message = str(error.error_message or "")
    if settings.whatsapp_access_token:
        message = message.replace(settings.whatsapp_access_token, "[redacted]")
    message = ACCESS_TOKEN_PATTERN.sub("[redacted]", message)[:200]

    return Check(name, BLOCKED, f"HTTP {response.status_code}, code {error.error_code}: {message}")


def catalog_check(summary: dict) -> Check:
    detail = f"{summary['orderable']} of {summary['variants']} variants verified and in stock"
    return Check("Catalog", OK if summary["orderable"] else WARN, detail)


def policy_check(service: StorePolicyService) -> Check:
    configured = [
        topic for topic in POLICY_TOPICS
        if service.get_policy(topic)["status"] == "configured"
    ]
    status = OK if len(configured) == len(POLICY_TOPICS) else WARN
    return Check("Store policies", status, f"{len(configured)} of {len(POLICY_TOPICS)} configured")


def run_checks(settings: Settings, waba_id: str | None, app_id: str | None) -> list[Check]:
    checks = settings_checks(settings)

    with httpx.Client(timeout=15.0) as client:
        try:
            checks += meta_checks(settings, client, waba_id, app_id)
        except httpx.HTTPError as error:
            checks.append(Check("Meta API", BLOCKED, f"unreachable ({type(error).__name__})"))

    try:
        with SessionLocal() as db:
            db.execute(text("set transaction read only"))
            summary = build_report(db)["summary"]
            db.rollback()
    except SQLAlchemyError as error:
        checks.append(Check("Database", BLOCKED, f"unreachable ({type(error).__name__})"))
    else:
        catalog = catalog_check(summary)
        if settings.orders_enabled and catalog.status != OK:
            catalog = Check(catalog.name, BLOCKED, catalog.detail)
        checks.append(catalog)

    checks.append(policy_check(StorePolicyService()))

    return checks


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--waba-id", help="WhatsApp Business Account ID")
    parser.add_argument("--app-id", help="Meta app ID expected in the subscription")
    args = parser.parse_args()

    checks = run_checks(get_settings(), args.waba_id, args.app_id)

    for check in checks:
        print(f"[{check.status:<7}] {check.name}" + (f": {check.detail}" if check.detail else ""))

    blocking = [check for check in checks if check.status in BLOCKING]
    print("\nReady to go live: " + ("no" if blocking else "yes"))
    raise SystemExit(1 if blocking else 0)


if __name__ == "__main__":
    main()
