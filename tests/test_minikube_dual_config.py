from pathlib import Path

from multimodel_runtime.config import load_config
from multimodel_runtime.k8s import render_manifests
from multimodel_runtime.routing import Router, TaskRequest


CONFIG = load_config(
    Path(__file__).resolve().parents[1] / "config" / "minikube.cpu-dual.yaml"
)


def test_minikube_dual_routes_general_tasks_to_general_model() -> None:
    router = Router(CONFIG)
    decision = router.route(
        TaskRequest(task="Summarize this incident ticket into three bullet points.")
    )
    assert decision.skill_id == "general_chat"
    assert decision.selected_model_id == "qwen-general-cpu"


def test_minikube_dual_routes_code_tasks_to_coder() -> None:
    router = Router(CONFIG)
    decision = router.route(
        TaskRequest(
            task="Fix this Python API bug, refactor the handler, and add a unit test."
        )
    )
    assert decision.skill_id == "code_generation"
    assert decision.selected_model_id == "qwen-coder-cpu"


def test_minikube_dual_renders_only_two_model_deployments() -> None:
    manifests = render_manifests(CONFIG)
    deployment_names = {
        item["metadata"]["name"] for item in manifests if item["kind"] == "Deployment"
    }
    assert deployment_names == {"router-runtime", "qwen-general-cpu", "qwen-coder-cpu"}


def test_minikube_dual_uses_recreate_strategy_for_model_rollouts() -> None:
    manifests = render_manifests(CONFIG)
    model_deployments = [
        item
        for item in manifests
        if item["kind"] == "Deployment"
        and item["metadata"]["name"] in {"qwen-general-cpu", "qwen-coder-cpu"}
    ]

    assert model_deployments
    assert all(
        deployment["spec"]["strategy"]["type"] == "Recreate"
        for deployment in model_deployments
    )
