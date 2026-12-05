from pathlib import Path

from multimodel_runtime.config import load_config
from multimodel_runtime.smoke import (
    build_chat_payload,
    default_cases,
    validate_chat_response,
)


CONFIG = load_config(
    Path(__file__).resolve().parents[1] / "config" / "minikube.cpu-dual.yaml"
)


def test_default_smoke_cases_follow_dual_profile_preferences() -> None:
    cases = default_cases(CONFIG)

    assert len(cases) == 2
    assert cases[0].expected_model == "qwen-general-cpu"
    assert cases[1].expected_model == "qwen-coder-cpu"


def test_build_chat_payload_can_enable_route_only() -> None:
    payload = build_chat_payload("Summarize this ticket.", route_only=True)

    assert payload["model"] == "auto"
    assert payload["route_only"] is True


def test_validate_chat_response_accepts_route_only_decision() -> None:
    resolved = validate_chat_response(
        {"selected_model_id": "qwen-coder-cpu"},
        {},
        expected_model="qwen-coder-cpu",
        route_only=True,
    )

    assert resolved == "qwen-coder-cpu"


def test_validate_chat_response_accepts_full_proxy_response() -> None:
    resolved = validate_chat_response(
        {"choices": [{"message": {"content": "ok"}}]},
        {"x-routed-model": "qwen-general-cpu"},
        expected_model="qwen-general-cpu",
        route_only=False,
    )

    assert resolved == "qwen-general-cpu"

