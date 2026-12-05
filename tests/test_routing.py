from pathlib import Path

from multimodel_runtime.config import load_config
from multimodel_runtime.routing import Router, TaskRequest


CONFIG = load_config(
    Path(__file__).resolve().parents[1] / "config" / "fleet.example.yaml"
)


def test_routes_general_chat_to_smollm() -> None:
    router = Router(CONFIG)
    decision = router.route(
        TaskRequest(task="Summarize this incident ticket and rewrite it as an executive update.")
    )
    assert decision.skill_id == "general_chat"
    assert decision.selected_model_id == "smollm-general"


def test_routes_code_task_to_qwen_coder() -> None:
    router = Router(CONFIG)
    decision = router.route(
        TaskRequest(
            task=(
                "Refactor this Python API endpoint, fix the bug from the stack trace, "
                "and add a unit test for the failure."
            )
        )
    )
    assert decision.skill_id == "code_generation"
    assert decision.selected_model_id == "qwen-coder"


def test_routes_website_build_task_to_qwen_coder() -> None:
    router = Router(CONFIG)
    decision = router.route(
        TaskRequest(
            task=(
                "Build a website with an HTTP server, Dockerfile, and Kubernetes "
                "deployment for preview validation."
            )
        )
    )
    assert decision.skill_id == "code_generation"
    assert decision.selected_model_id == "qwen-coder"


def test_routes_math_task_to_qwen_math() -> None:
    router = Router(CONFIG)
    decision = router.route(
        TaskRequest(
            task=(
                "Solve the matrix equation, show the derivative, and explain the proof "
                "step by step."
            )
        )
    )
    assert decision.skill_id == "math_solver"
    assert decision.selected_model_id == "qwen-math"


def test_routes_embedding_task_to_bge() -> None:
    router = Router(CONFIG)
    decision = router.route(
        TaskRequest(
            task_type="embedding",
            inputs=["semantic search query about Kubernetes autoscaling"],
        )
    )
    assert decision.skill_id == "retrieval"
    assert decision.selected_model_id == "bge-embed"
