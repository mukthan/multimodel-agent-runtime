from pathlib import Path

from multimodel_runtime.config import load_config
from multimodel_runtime.k8s import render_manifests
from multimodel_runtime.routing import Router, TaskRequest


CONFIG = load_config(
    Path(__file__).resolve().parents[1] / "config" / "minikube.cpu-small.yaml"
)


def test_minikube_cpu_config_routes_code_tasks_to_coder() -> None:
    router = Router(CONFIG)
    decision = router.route(
        TaskRequest(
            task="Fix this Python bug, refactor the endpoint, and write a unit test."
        )
    )
    assert decision.skill_id == "code_generation"
    assert decision.selected_model_id == "qwen-coder-cpu"


def test_minikube_cpu_manifests_use_hostpath_model_mounts() -> None:
    manifests = render_manifests(CONFIG)
    coder_deployment = next(
        item
        for item in manifests
        if item["kind"] == "Deployment" and item["metadata"]["name"] == "qwen-coder-cpu"
    )

    volumes = coder_deployment["spec"]["template"]["spec"]["volumes"]
    assert any(
        volume.get("hostPath", {}).get("path") == "/var/lib/minikube-models"
        for volume in volumes
    )

