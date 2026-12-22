import json
from decimal import Decimal

import httpx
import pytest

from app.core.config import Settings
from app.scripts import go_live_check as check
from app.services.policy_service import StorePolicyService
from app.utils.whatsapp_format import to_whatsapp_text

TOKEN = "EAAsecretToken123"
REQUIRED = {
    "supabase_url": "https://example.invalid",
    "supabase_service_role_key": "test",
    "database_url": "postgresql://test",
    "openai_api_key": "test",
    "whatsapp_access_token": TOKEN,
    "whatsapp_phone_number_id": "111",
    "whatsapp_verify_token": "verify",
    "meta_app_secret": "app-secret",
}


def make_settings(**values):
    return Settings(_env_file=None, **{**REQUIRED, **values})


# Formatting


@pytest.mark.parametrize(
    "text, expected",
    [
        ("The **Wrap Dress** is 86.89", "The *Wrap Dress* is 86.89"),
        ("**Subtotal:** 76.98\n**Total:** 83.98", "*Subtotal:* 76.98\n*Total:* 83.98"),
        ("Try __this__ one", "Try _this_ one"),
        ("## Your order\nDetails", "*Your order*\nDetails"),
        ("### **Summary** ###", "*Summary*"),
        ("Already *bold* and _italic_", "Already *bold* and _italic_"),
        ("2 * 3 = 6 and #1 pick", "2 * 3 = 6 and #1 pick"),
        ("Bonjour 😊 **Récapitulatif**", "Bonjour 😊 *Récapitulatif*"),
    ],
)
def test_markdown_is_converted_to_whatsapp_formatting(text, expected):
    assert to_whatsapp_text(text) == expected


# Settings


def by_name(checks):
    return {c.name: c for c in checks}


def test_complete_settings_pass_without_showing_secrets():
    checks = check.settings_checks(make_settings(shipping_fee="7", seller_name="Zayn", seller_address="Tunis"))

    assert all(c.status == check.OK for c in checks)
    assert TOKEN not in repr(checks) and "app-secret" not in repr(checks)


def test_missing_settings_are_reported():
    checks = by_name(check.settings_checks(make_settings(whatsapp_access_token=None, meta_app_secret="")))

    assert checks["WHATSAPP_ACCESS_TOKEN"].status == check.MISSING
    assert checks["META_APP_SECRET"].status == check.MISSING
    assert checks["SHIPPING_FEE"].status == check.WARN
    assert checks["Seller details"].status == check.WARN


def test_ordering_on_without_a_fee_blocks():
    checks = by_name(check.settings_checks(make_settings(orders_enabled=True)))

    assert checks["SHIPPING_FEE"].status == check.MISSING


# Meta API


def client_for(routes):
    def handler(request):
        status, body = routes[request.url.path]
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        return httpx.Response(status, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


PHONE_PATH = "/v25.0/111"
HEALTHY_PHONE = {
    "display_phone_number": "+1 555-180-9172",
    "verified_name": "Zayn",
    "name_status": "APPROVED",
    "quality_rating": "GREEN",
    "health_status": {"can_send_message": "AVAILABLE"},
}


def test_healthy_account_and_subscribed_app():
    client = client_for({
        PHONE_PATH: (200, HEALTHY_PHONE),
        "/v25.0/999/subscribed_apps": (200, {"data": [{"whatsapp_business_api_data": {"id": "42"}}]}),
    })

    checks = check.meta_checks(make_settings(), client, waba_id="999", app_id="42")

    assert [c.status for c in checks] == [check.OK, check.OK, check.OK]
    assert "+1 555-180-9172" in checks[0].detail


def test_business_blocks_are_listed_with_their_codes():
    phone = {
        **HEALTHY_PHONE,
        "health_status": {
            "can_send_message": "BLOCKED",
            "entities": [
                {"entity_type": "PHONE_NUMBER", "can_send_message": "AVAILABLE"},
                {
                    "entity_type": "BUSINESS",
                    "can_send_message": "BLOCKED",
                    "errors": [
                        {"error_code": 141006, "error_description": "No valid payment method."},
                        {"error_code": 141010, "error_description": "Business not verified."},
                    ],
                },
            ],
        },
    }

    checks = check.meta_checks(make_settings(), client_for({PHONE_PATH: (200, phone)}))

    assert checks[1] == check.Check("Can send messages", check.BLOCKED, "BLOCKED")
    assert [(c.status, c.detail.split(":")[0]) for c in checks[2:]] == [
        (check.BLOCKED, "141006"),
        (check.BLOCKED, "141010"),
    ]


def test_expired_token_is_reported_without_the_token():
    error = {"error": {"code": 190, "error_subcode": 463, "message": f"Session expired for {TOKEN}"}}

    [result] = check.meta_checks(make_settings(), client_for({PHONE_PATH: (401, error)}))

    assert result.status == check.BLOCKED
    assert "expired" in result.detail and TOKEN not in result.detail


def test_other_api_errors_are_redacted():
    error = {"error": {"code": 100, "message": f"Bad request with EAAotherToken9 and {TOKEN}"}}

    [result] = check.meta_checks(make_settings(), client_for({PHONE_PATH: (400, error)}))

    assert "code 100" in result.detail
    assert "EAA" not in result.detail and "[redacted]" in result.detail


def test_app_missing_from_subscription_blocks():
    client = client_for({
        PHONE_PATH: (200, HEALTHY_PHONE),
        "/v25.0/999/subscribed_apps": (200, {"data": [{"whatsapp_business_api_data": {"id": "7"}}]}),
    })

    checks = check.meta_checks(make_settings(), client, waba_id="999", app_id="42")

    assert checks[-1] == check.Check("Webhook subscription", check.BLOCKED, "this app is not subscribed")


def test_no_meta_call_without_credentials():
    checks = check.meta_checks(make_settings(whatsapp_access_token=None), client_for({}))

    assert checks == [check.Check("Meta API", check.MISSING, "token or phone number ID not set")]


# Catalog and policies


def test_catalog_and_policies(tmp_path):
    assert check.catalog_check({"orderable": 0, "variants": 10}).status == check.WARN
    assert check.catalog_check({"orderable": 10, "variants": 10}).status == check.OK

    policies = tmp_path / "policies.json"
    policies.write_text(json.dumps({
        "delivery": {"status": "configured", "answer": "We deliver in Tunisia."},
        "returns": {"status": "not_configured", "answer": None},
    }))

    result = check.policy_check(StorePolicyService(policies))

    assert result == check.Check("Store policies", check.WARN, "1 of 5 configured")


def test_database_outage_is_reported_instead_of_crashing(monkeypatch):
    from sqlalchemy.exc import OperationalError

    class DownSession:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, *args):
            raise OperationalError("select 1", {}, Exception("tenant/user not found"))

    monkeypatch.setattr(check, "SessionLocal", DownSession)
    monkeypatch.setattr(check, "meta_checks", lambda *args: [])

    checks = by_name(check.run_checks(make_settings(shipping_fee="7"), None, None))

    assert checks["Database"] == check.Check("Database", check.BLOCKED, "unreachable (OperationalError)")
    assert "Catalog" not in checks
    assert checks["Store policies"].status == check.WARN
