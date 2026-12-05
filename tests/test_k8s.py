from pathlib import Path

from multimodel_runtime.config import load_config
from multimodel_runtime.k8s import render_manifests


CONFIG = load_config(
    Path(__file__).resolve().parents[1] / "config" / "fleet.example.yaml"
)


def test_rendered_manifests_include_runtime_and_models() -> None:
    manifests = render_manifests(CONFIG)
    resources = {(item["kind"], item["metadata"]["name"]) for item in manifests}

    assert ("Namespace", "open-model-fleet") in resources
    assert ("ConfigMap", "fleet-config") in resources
    assert ("Deployment", "router-runtime") in resources
    assert ("Service", "router-runtime") in resources
    assert ("Deployment", "smollm-general") in resources
    assert ("Deployment", "qwen-coder") in resources
    assert ("Deployment", "qwen-math") in resources
    assert ("Deployment", "bge-embed") in resources
    assert ("HorizontalPodAutoscaler", "smollm-general") in resources
    assert ("HorizontalPodAutoscaler", "bge-embed") in resources


def test_configmap_contains_fleet_yaml() -> None:
    manifests = render_manifests(CONFIG)
    configmap = next(
        item for item in manifests if item["kind"] == "ConfigMap" and item["metadata"]["name"] == "fleet-config"
    )

    assert "fleet.yaml" in configmap["data"]
    assert "edge-expert-fleet" in configmap["data"]["fleet.yaml"]
