
import json

from app.services.policy_service import StorePolicyService


def test_returns_configured_policy(tmp_path):
    policy_file = tmp_path / "policies.json"
    policy_file.write_text(
        json.dumps({
            "delivery": {
                "status": "configured",
                "answer": "Delivery takes 2–4 business days.",
            }
        }),
        encoding="utf-8",
    )

    service = StorePolicyService(policy_file)

    result = service.get_policy("delivery")

    assert result == {
        "status": "configured",
        "answer": "Delivery takes 2–4 business days.",
    }


def test_does_not_invent_unconfigured_policy(tmp_path):
    policy_file = tmp_path / "policies.json"
    policy_file.write_text(
        json.dumps({
            "delivery": {
                "status": "not_configured",
                "answer": None,
            }
        }),
        encoding="utf-8",
    )

    service = StorePolicyService(policy_file)

    result = service.get_policy("delivery")

    assert result == {
        "status": "not_configured",
        "answer": None,
    }


def test_rejects_unsupported_topic(tmp_path):
    service = StorePolicyService(tmp_path / "policies.json")

    result = service.get_policy("guarantees")

    assert result["status"] == "unsupported_topic"
    assert result["answer"] is None


def test_handles_missing_policy_file(tmp_path):
    service = StorePolicyService(tmp_path / "missing.json")

    result = service.get_policy("delivery")

    assert result["status"] == "unavailable"
    assert result["answer"] is None
