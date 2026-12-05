from __future__ import annotations

from copy import deepcopy
from typing import Dict, List

import yaml

from multimodel_runtime.config import dump_config
from multimodel_runtime.schema import FleetConfig, ModelSpec, StorageMount


def render_manifests(config: FleetConfig) -> List[Dict[str, object]]:
    manifests: List[Dict[str, object]] = [render_namespace(config)]
    manifests.append(render_runtime_configmap(config))

    if config.fleet.runtime.enabled:
        manifests.append(render_runtime_deployment(config))
        manifests.append(render_runtime_service(config))

    for model in config.models:
        if not model.enabled:
            continue
        manifests.append(render_model_deployment(config, model))
        manifests.append(render_model_service(config, model))
        if model.scaling and model.scaling.max_replicas > model.scaling.min_replicas:
            manifests.append(render_model_hpa(config, model))
    return manifests


def render_yaml(config: FleetConfig) -> str:
    return yaml.safe_dump_all(render_manifests(config), sort_keys=False)


def render_namespace(config: FleetConfig) -> Dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {"name": config.fleet.namespace},
    }


def render_runtime_configmap(config: FleetConfig) -> Dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": "fleet-config",
            "namespace": config.fleet.namespace,
        },
        "data": {"fleet.yaml": dump_config(config)},
    }


def render_runtime_deployment(config: FleetConfig) -> Dict[str, object]:
    runtime = config.fleet.runtime
    labels = {
        "app.kubernetes.io/name": runtime.deployment_name,
        "app.kubernetes.io/component": "router-runtime",
        "app.kubernetes.io/part-of": config.fleet.name,
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": runtime.deployment_name,
            "namespace": config.fleet.namespace,
            "labels": labels,
        },
        "spec": {
            "replicas": runtime.replicas,
            "selector": {"matchLabels": {"app": runtime.deployment_name}},
            "template": {
                "metadata": {"labels": {"app": runtime.deployment_name, **labels}},
                "spec": {
                    "containers": [
                        {
                            "name": "router-runtime",
                            "image": runtime.container_image,
                            "args": [
                                "serve",
                                "--config",
                                f"{runtime.config_mount_path}/fleet.yaml",
                                "--host",
                                "0.0.0.0",
                                "--port",
                                str(runtime.port),
                            ],
                            "ports": [{"containerPort": runtime.port}],
                            "resources": runtime.resources.model_dump(
                                mode="json", exclude_none=True
                            ),
                            "volumeMounts": [
                                {
                                    "name": "fleet-config",
                                    "mountPath": runtime.config_mount_path,
                                    "readOnly": True,
                                }
                            ],
                            "readinessProbe": {
                                "httpGet": {"path": "/healthz", "port": runtime.port}
                            },
                            "livenessProbe": {
                                "httpGet": {"path": "/healthz", "port": runtime.port}
                            },
                        }
                    ],
                    "volumes": [
                        {
                            "name": "fleet-config",
                            "configMap": {"name": "fleet-config"},
                        }
                    ],
                },
            },
        },
    }


def render_runtime_service(config: FleetConfig) -> Dict[str, object]:
    runtime = config.fleet.runtime
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {
            "name": runtime.service_name,
            "namespace": config.fleet.namespace,
        },
        "spec": {
            "type": "ClusterIP",
            "selector": {"app": runtime.deployment_name},
            "ports": [{"port": runtime.port, "targetPort": runtime.port}],
        },
    }


def render_model_deployment(
    config: FleetConfig, model: ModelSpec
) -> Dict[str, object]:
    labels = {
        "app.kubernetes.io/name": model.id,
        "app.kubernetes.io/component": "expert-model",
        "app.kubernetes.io/part-of": config.fleet.name,
        **model.labels,
    }
    deployment = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": model.id,
            "namespace": config.fleet.namespace,
            "labels": labels,
            "annotations": model.annotations,
        },
        "spec": {
            "replicas": model.scaling.min_replicas if model.scaling else 1,
            "strategy": {"type": model.deployment_strategy},
            "selector": {"matchLabels": {"app": model.id}},
            "template": {
                "metadata": {"labels": {"app": model.id, **labels}},
                "spec": {
                    "containers": [
                        {
                            "name": model.id,
                            "image": _default_image(model),
                            "ports": [{"containerPort": model.service_port}],
                            "resources": _render_resources(model),
                            "env": [
                                {"name": name, "value": value}
                                for name, value in sorted(model.env.items())
                            ],
                            "args": model.args or _default_args(model),
                            "readinessProbe": {
                                "httpGet": {
                                    "path": model.service.health_path,
                                    "port": model.service_port,
                                }
                            },
                            "livenessProbe": {
                                "httpGet": {
                                    "path": model.service.health_path,
                                    "port": model.service_port,
                                }
                            },
                        }
                    ]
                },
            },
        },
    }

    if model.command:
        deployment["spec"]["template"]["spec"]["containers"][0]["command"] = model.command

    volumes = _render_volumes(model.mounts)
    if volumes:
        deployment["spec"]["template"]["spec"]["volumes"] = volumes
        deployment["spec"]["template"]["spec"]["containers"][0]["volumeMounts"] = [
            {
                "name": mount.name,
                "mountPath": mount.mount_path,
                "readOnly": mount.read_only,
            }
            for mount in model.mounts
        ]

    if model.node_pool:
        node_pool = config.fleet.node_pools[model.node_pool]
        if node_pool.selector:
            deployment["spec"]["template"]["spec"]["nodeSelector"] = deepcopy(
                node_pool.selector
            )
        if node_pool.tolerations:
            deployment["spec"]["template"]["spec"]["tolerations"] = [
                toleration.model_dump(mode="json", exclude_none=True)
                for toleration in node_pool.tolerations
            ]
    return deployment


def render_model_service(config: FleetConfig, model: ModelSpec) -> Dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {
            "name": model.service_name,
            "namespace": config.fleet.namespace,
        },
        "spec": {
            "type": "ClusterIP",
            "selector": {"app": model.id},
            "ports": [
                {
                    "name": model.mode,
                    "port": model.service_port,
                    "targetPort": model.service_port,
                }
            ],
        },
    }


def render_model_hpa(config: FleetConfig, model: ModelSpec) -> Dict[str, object]:
    scaling = model.scaling
    if not scaling:
        raise ValueError("render_model_hpa called without scaling policy")
    metrics = []
    if scaling.target_cpu_utilization_percentage is not None:
        metrics.append(
            {
                "type": "Resource",
                "resource": {
                    "name": "cpu",
                    "target": {
                        "type": "Utilization",
                        "averageUtilization": scaling.target_cpu_utilization_percentage,
                    },
                },
            }
        )
    if scaling.target_memory_utilization_percentage is not None:
        metrics.append(
            {
                "type": "Resource",
                "resource": {
                    "name": "memory",
                    "target": {
                        "type": "Utilization",
                        "averageUtilization": scaling.target_memory_utilization_percentage,
                    },
                },
            }
        )
    if not metrics:
        metrics.append(
            {
                "type": "Resource",
                "resource": {
                    "name": "cpu",
                    "target": {"type": "Utilization", "averageUtilization": 75},
                },
            }
        )
    return {
        "apiVersion": "autoscaling/v2",
        "kind": "HorizontalPodAutoscaler",
        "metadata": {"name": model.id, "namespace": config.fleet.namespace},
        "spec": {
            "scaleTargetRef": {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "name": model.id,
            },
            "minReplicas": scaling.min_replicas,
            "maxReplicas": scaling.max_replicas,
            "metrics": metrics,
        },
    }


def _default_image(model: ModelSpec) -> str:
    if model.container_image:
        return model.container_image
    if model.backend == "llama_cpp":
        return "ghcr.io/ggml-org/llama.cpp:server"
    raise ValueError(
        f"Model '{model.id}' requires container_image for backend '{model.backend}'"
    )


def _default_args(model: ModelSpec) -> List[str]:
    if model.backend == "llama_cpp":
        args = [
            "-m",
            model.artifact_uri or "",
            "--host",
            "0.0.0.0",
            "--port",
            str(model.service_port),
            "-c",
            str(model.context_tokens),
        ]
        if model.mode == "embedding":
            args.append("--embedding")
        return args
    if model.backend == "tei":
        return [
            "--model-id",
            model.model_id or "",
            "--port",
            str(model.service_port),
        ]
    return model.args


def _render_resources(model: ModelSpec) -> Dict[str, object]:
    resources = model.resources.model_dump(mode="json", exclude_none=True)
    if model.extended_resources:
        resources.setdefault("requests", {})
        resources.setdefault("limits", {})
        for name, value in model.extended_resources.items():
            resources["requests"][name] = value
            resources["limits"][name] = value
    return resources


def _render_volumes(mounts: List[StorageMount]) -> List[Dict[str, object]]:
    volumes: List[Dict[str, object]] = []
    for mount in mounts:
        if mount.pvc_claim_name:
            volumes.append(
                {
                    "name": mount.name,
                    "persistentVolumeClaim": {"claimName": mount.pvc_claim_name},
                }
            )
        elif mount.host_path:
            volumes.append(
                {
                    "name": mount.name,
                    "hostPath": {"path": mount.host_path, "type": "DirectoryOrCreate"},
                }
            )
        elif mount.empty_dir:
            volumes.append({"name": mount.name, "emptyDir": {}})
    return volumes
