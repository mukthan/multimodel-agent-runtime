from __future__ import annotations

from typing import Dict, List, Literal, Optional, Set

from pydantic import BaseModel, ConfigDict, Field, model_validator

BackendKind = Literal["llama_cpp", "tei", "openai_compat"]
ModeKind = Literal["chat", "embedding", "rerank", "classification"]
TaskType = Literal["auto", "chat", "embedding", "rerank", "classification"]
DeploymentStrategyKind = Literal["RollingUpdate", "Recreate"]


class StrictBaseModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Toleration(StrictBaseModel):
    key: str
    operator: str = "Exists"
    value: Optional[str] = None
    effect: Optional[str] = None


class NodePool(StrictBaseModel):
    selector: Dict[str, str] = Field(default_factory=dict)
    tolerations: List[Toleration] = Field(default_factory=list)


class ResourceRequirements(StrictBaseModel):
    requests: Dict[str, str] = Field(default_factory=dict)
    limits: Dict[str, str] = Field(default_factory=dict)


class ScalingPolicy(StrictBaseModel):
    min_replicas: int = 1
    max_replicas: int = 1
    target_cpu_utilization_percentage: Optional[int] = None
    target_memory_utilization_percentage: Optional[int] = None

    @model_validator(mode="after")
    def validate_replicas(self) -> "ScalingPolicy":
        if self.min_replicas < 0:
            raise ValueError("min_replicas must be >= 0")
        if self.max_replicas < self.min_replicas:
            raise ValueError("max_replicas must be >= min_replicas")
        return self


class StorageMount(StrictBaseModel):
    name: str
    mount_path: str
    pvc_claim_name: Optional[str] = None
    host_path: Optional[str] = None
    empty_dir: bool = False
    read_only: bool = False

    @model_validator(mode="after")
    def validate_source(self) -> "StorageMount":
        source_count = sum(
            1
            for value in (self.pvc_claim_name, self.host_path)
            if value
        ) + int(self.empty_dir)
        if source_count != 1:
            raise ValueError(
                "Exactly one source must be set for a storage mount: "
                "pvc_claim_name, host_path, or empty_dir"
            )
        return self


class ServiceConfig(StrictBaseModel):
    service_name: Optional[str] = None
    base_url: Optional[str] = None
    chat_path: str = "/v1/chat/completions"
    embeddings_path: str = "/v1/embeddings"
    rerank_path: str = "/rerank"
    classification_path: str = "/predict"
    health_path: str = "/health"


class ModelSpec(StrictBaseModel):
    id: str
    display_name: Optional[str] = None
    description: str = ""
    backend: BackendKind
    mode: ModeKind
    enabled: bool = True
    container_image: Optional[str] = None
    command: List[str] = Field(default_factory=list)
    args: List[str] = Field(default_factory=list)
    env: Dict[str, str] = Field(default_factory=dict)
    capabilities: Set[str] = Field(default_factory=set)
    skills: List[str] = Field(default_factory=list)
    context_tokens: int = 4096
    max_output_tokens: int = 512
    estimated_latency_ms_per_1k: float = 1500.0
    estimated_memory_gb: float = 2.0
    quantization: Optional[str] = None
    routing_priority: int = 0
    service_port: int = 8080
    service: ServiceConfig = Field(default_factory=ServiceConfig)
    deployment_strategy: DeploymentStrategyKind = "RollingUpdate"
    resources: ResourceRequirements = Field(default_factory=ResourceRequirements)
    scaling: Optional[ScalingPolicy] = None
    node_pool: Optional[str] = None
    mounts: List[StorageMount] = Field(default_factory=list)
    labels: Dict[str, str] = Field(default_factory=dict)
    annotations: Dict[str, str] = Field(default_factory=dict)
    extended_resources: Dict[str, str] = Field(default_factory=dict)
    model_id: Optional[str] = None
    artifact_uri: Optional[str] = None

    @model_validator(mode="after")
    def validate_backend_requirements(self) -> "ModelSpec":
        if self.backend == "llama_cpp" and not (self.artifact_uri or self.args):
            raise ValueError(
                f"llama_cpp model '{self.id}' needs artifact_uri or explicit args"
            )
        if self.backend == "tei" and not (self.model_id or self.args):
            raise ValueError(
                f"tei model '{self.id}' needs model_id or explicit args"
            )
        return self

    @property
    def service_name(self) -> str:
        return self.service.service_name or self.id

    def service_url(self, namespace: str) -> str:
        if self.service.base_url:
            return self.service.base_url.rstrip("/")
        return (
            f"http://{self.service_name}.{namespace}.svc.cluster.local:"
            f"{self.service_port}"
        )

    def endpoint_for(self, task_type: str, namespace: str) -> str:
        base_url = self.service_url(namespace)
        if task_type == "embedding":
            return f"{base_url}{self.service.embeddings_path}"
        if task_type == "rerank":
            return f"{base_url}{self.service.rerank_path}"
        if task_type == "classification":
            return f"{base_url}{self.service.classification_path}"
        return f"{base_url}{self.service.chat_path}"

    def health_url(self, namespace: str) -> str:
        return f"{self.service_url(namespace)}{self.service.health_path}"


class SkillSpec(StrictBaseModel):
    id: str
    description: str = ""
    task_types: List[TaskType] = Field(default_factory=lambda: ["chat"])
    required_capabilities: Set[str] = Field(default_factory=set)
    preferred_models: List[str] = Field(default_factory=list)
    keywords: List[str] = Field(default_factory=list)
    latency_slo_ms: Optional[int] = None
    default_max_output_tokens: int = 512
    min_context_tokens: int = 1024
    default: bool = False


class RoutingWeights(StrictBaseModel):
    specialization: float = 0.35
    capability: float = 0.2
    latency: float = 0.2
    context: float = 0.1
    efficiency: float = 0.1
    health: float = 0.05

    def normalized(self) -> Dict[str, float]:
        raw = self.model_dump()
        total = sum(raw.values()) or 1.0
        return {name: value / total for name, value in raw.items()}


class RoutingPolicy(StrictBaseModel):
    default_skill: Optional[str] = None
    weights: RoutingWeights = Field(default_factory=RoutingWeights)


class RuntimeDeployment(StrictBaseModel):
    enabled: bool = True
    deployment_name: str = "router-runtime"
    service_name: str = "router-runtime"
    container_image: str = "multimodel-agent-runtime:local"
    replicas: int = 1
    port: int = 9000
    config_mount_path: str = "/app/config"
    resources: ResourceRequirements = Field(
        default_factory=lambda: ResourceRequirements(
            requests={"cpu": "100m", "memory": "256Mi"},
            limits={"cpu": "500m", "memory": "512Mi"},
        )
    )


class FleetSpec(StrictBaseModel):
    name: str
    namespace: str = "open-model-fleet"
    node_pools: Dict[str, NodePool] = Field(default_factory=dict)
    routing: RoutingPolicy = Field(default_factory=RoutingPolicy)
    runtime: RuntimeDeployment = Field(default_factory=RuntimeDeployment)


class FleetConfig(StrictBaseModel):
    api_version: str = "runtime.multimodel.dev/v1alpha1"
    kind: str = "FleetConfig"
    fleet: FleetSpec
    models: List[ModelSpec]
    skills: List[SkillSpec]

    @model_validator(mode="after")
    def validate_references(self) -> "FleetConfig":
        model_ids = [model.id for model in self.models]
        skill_ids = [skill.id for skill in self.skills]

        if len(set(model_ids)) != len(model_ids):
            raise ValueError("Model ids must be unique")
        if len(set(skill_ids)) != len(skill_ids):
            raise ValueError("Skill ids must be unique")

        model_id_set = set(model_ids)
        skill_id_set = set(skill_ids)

        if self.fleet.routing.default_skill and (
            self.fleet.routing.default_skill not in skill_id_set
        ):
            raise ValueError("fleet.routing.default_skill must reference a known skill")

        for skill in self.skills:
            missing_models = set(skill.preferred_models) - model_id_set
            if missing_models:
                raise ValueError(
                    f"Skill '{skill.id}' references unknown models: "
                    f"{sorted(missing_models)}"
                )

        for model in self.models:
            missing_skills = set(model.skills) - skill_id_set
            if missing_skills:
                raise ValueError(
                    f"Model '{model.id}' references unknown skills: "
                    f"{sorted(missing_skills)}"
                )
            if model.node_pool and model.node_pool not in self.fleet.node_pools:
                raise ValueError(
                    f"Model '{model.id}' references unknown node_pool "
                    f"'{model.node_pool}'"
                )
        return self

    def models_by_id(self) -> Dict[str, ModelSpec]:
        return {model.id: model for model in self.models}

    def skills_by_id(self) -> Dict[str, SkillSpec]:
        return {skill.id: skill for skill in self.skills}
