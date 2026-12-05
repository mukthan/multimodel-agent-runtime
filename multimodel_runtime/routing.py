from __future__ import annotations

import math
import re
from typing import Dict, List, Literal, Optional, Set, Tuple

from pydantic import Field

from multimodel_runtime.schema import FleetConfig, ModelSpec, SkillSpec, StrictBaseModel

Priority = Literal["low", "normal", "high"]


class ChatMessage(StrictBaseModel):
    role: str
    content: str


class ModelTelemetry(StrictBaseModel):
    healthy: bool = True
    queue_depth: int = 0
    error_rate: float = 0.0
    p95_latency_ms: Optional[float] = None
    cpu_utilization: Optional[float] = None


class TaskRequest(StrictBaseModel):
    task: Optional[str] = None
    task_type: str = "auto"
    messages: List[ChatMessage] = Field(default_factory=list)
    inputs: List[str] = Field(default_factory=list)
    skill_hint: Optional[str] = None
    requires_json: bool = False
    input_tokens_estimate: Optional[int] = None
    max_output_tokens: Optional[int] = None
    latency_slo_ms: Optional[int] = None
    priority: Priority = "normal"
    telemetry: Dict[str, ModelTelemetry] = Field(default_factory=dict)

    def resolved_task_type(self) -> str:
        if self.task_type != "auto":
            return self.task_type
        if self.inputs and not self.messages and not self.task:
            return "embedding"
        return "chat"

    def combined_text(self) -> str:
        chunks: List[str] = []
        if self.task:
            chunks.append(self.task)
        chunks.extend(message.content for message in self.messages)
        chunks.extend(self.inputs)
        return "\n".join(chunks).strip()

    def estimated_input_tokens(self) -> int:
        if self.input_tokens_estimate:
            return self.input_tokens_estimate
        text = self.combined_text()
        if not text:
            return 0
        return max(1, math.ceil(len(text) / 4))


class CandidateScore(StrictBaseModel):
    model_id: str
    endpoint: str
    total_score: float
    specialization: float
    capability: float
    latency: float
    context: float
    efficiency: float
    health: float
    reasons: List[str] = Field(default_factory=list)


class RoutingDecision(StrictBaseModel):
    task_type: str
    skill_id: str
    selected_model_id: str
    selected_endpoint: str
    explanation: List[str] = Field(default_factory=list)
    candidates: List[CandidateScore] = Field(default_factory=list)
    forced: bool = False


class Router:
    def __init__(self, config: FleetConfig):
        self.config = config
        self._models = config.models_by_id()
        self._skills = config.skills_by_id()

    def route(self, request: TaskRequest) -> RoutingDecision:
        task_type = request.resolved_task_type()
        skill, skill_reasons = self.infer_skill(request, task_type)
        candidates = self._rank_candidates(request, skill, task_type)
        if not candidates:
            raise ValueError(
                f"No eligible models found for skill '{skill.id}' and task type "
                f"'{task_type}'"
            )
        selected = candidates[0]
        explanation = list(skill_reasons)
        explanation.append(
            f"selected {selected.model_id} because it scored "
            f"{selected.total_score:.3f}"
        )
        return RoutingDecision(
            task_type=task_type,
            skill_id=skill.id,
            selected_model_id=selected.model_id,
            selected_endpoint=selected.endpoint,
            explanation=explanation,
            candidates=candidates,
        )

    def route_to_model(self, request: TaskRequest, model_id: str) -> RoutingDecision:
        if model_id not in self._models:
            raise ValueError(f"Unknown model '{model_id}'")
        task_type = request.resolved_task_type()
        skill, skill_reasons = self.infer_skill(request, task_type)
        model = self._models[model_id]
        if not self._mode_matches(task_type, model):
            raise ValueError(
                f"Model '{model_id}' does not support task type '{task_type}'"
            )
        if request.estimated_input_tokens() > model.context_tokens:
            raise ValueError(
                f"Model '{model_id}' context window is too small for this task"
            )
        candidate = self._score_model(request, skill, task_type, model)
        explanation = list(skill_reasons)
        explanation.append(f"selected {model_id} because the request forced it")
        return RoutingDecision(
            task_type=task_type,
            skill_id=skill.id,
            selected_model_id=model.id,
            selected_endpoint=model.endpoint_for(task_type, self.config.fleet.namespace),
            explanation=explanation,
            candidates=[candidate],
            forced=True,
        )

    def infer_skill(self, request: TaskRequest, task_type: str) -> Tuple[SkillSpec, List[str]]:
        if request.skill_hint:
            skill = self._skills.get(request.skill_hint)
            if skill:
                return skill, [f"skill hint '{request.skill_hint}' matched directly"]
            raise ValueError(f"Unknown skill '{request.skill_hint}'")

        text = request.combined_text().lower()
        best_skill: Optional[SkillSpec] = None
        best_score = -1.0
        best_reasons: List[str] = []

        for skill in self.config.skills:
            if task_type not in skill.task_types and "auto" not in skill.task_types:
                continue
            score = 0.0
            reasons: List[str] = []

            if skill.default:
                score += 0.1
            if task_type in skill.task_types:
                score += 1.0
                reasons.append(f"task type '{task_type}' matches skill")

            hits = [kw for kw in skill.keywords if kw.lower() in text]
            if hits:
                score += len(hits) * 1.5
                reasons.append(f"keyword hits: {', '.join(hits[:4])}")

            if request.requires_json and "json" in skill.required_capabilities:
                score += 0.5
                reasons.append("json output requested")

            if "```" in text and "code" in skill.required_capabilities:
                score += 1.0
                reasons.append("detected code block")

            if _looks_like_code_task(text) and "code" in skill.required_capabilities:
                score += 1.5
                reasons.append("detected code-oriented task")

            if _looks_like_math(text) and "math" in skill.required_capabilities:
                score += 1.0
                reasons.append("detected math-heavy prompt")

            if task_type == "embedding" and "embedding" in skill.required_capabilities:
                score += 3.0
                reasons.append("embedding task strongly matches")

            if score > best_score:
                best_skill = skill
                best_score = score
                best_reasons = reasons

        if best_skill:
            return best_skill, best_reasons

        default_skill_id = self.config.fleet.routing.default_skill
        if default_skill_id:
            return self._skills[default_skill_id], [
                f"fell back to default skill '{default_skill_id}'"
            ]

        raise ValueError("Could not infer a skill and no default skill is configured")

    def _rank_candidates(
        self, request: TaskRequest, skill: SkillSpec, task_type: str
    ) -> List[CandidateScore]:
        strict_candidates = [
            model
            for model in self.config.models
            if model.enabled
            and self._mode_matches(task_type, model)
            and self._supports_skill(skill, model)
            and request.estimated_input_tokens() <= model.context_tokens
        ]
        if strict_candidates:
            candidates = strict_candidates
        else:
            candidates = [
                model
                for model in self.config.models
                if model.enabled
                and self._mode_matches(task_type, model)
                and request.estimated_input_tokens() <= model.context_tokens
            ]

        ranked = [
            self._score_model(request, skill, task_type, model)
            for model in candidates
        ]
        return sorted(ranked, key=lambda candidate: candidate.total_score, reverse=True)

    def _score_model(
        self,
        request: TaskRequest,
        skill: SkillSpec,
        task_type: str,
        model: ModelSpec,
    ) -> CandidateScore:
        weights = self.config.fleet.routing.weights.normalized()
        specialization = self._specialization_score(skill, model)
        capability = self._capability_score(request, skill, model)
        latency = self._latency_score(request, skill, model)
        context = self._context_score(request, skill, model)
        efficiency = self._efficiency_score(model)
        health = self._health_score(request, model)

        total_score = (
            specialization * weights["specialization"]
            + capability * weights["capability"]
            + latency * weights["latency"]
            + context * weights["context"]
            + efficiency * weights["efficiency"]
            + health * weights["health"]
        )

        reasons = [
            f"specialization={specialization:.2f}",
            f"capability={capability:.2f}",
            f"latency={latency:.2f}",
            f"context={context:.2f}",
            f"efficiency={efficiency:.2f}",
            f"health={health:.2f}",
        ]

        return CandidateScore(
            model_id=model.id,
            endpoint=model.endpoint_for(task_type, self.config.fleet.namespace),
            total_score=round(total_score, 6),
            specialization=round(specialization, 6),
            capability=round(capability, 6),
            latency=round(latency, 6),
            context=round(context, 6),
            efficiency=round(efficiency, 6),
            health=round(health, 6),
            reasons=reasons,
        )

    def _mode_matches(self, task_type: str, model: ModelSpec) -> bool:
        if task_type == "embedding":
            return model.mode == "embedding"
        if task_type == "rerank":
            return model.mode == "rerank"
        if task_type == "classification":
            return model.mode == "classification"
        return model.mode == "chat"

    def _supports_skill(self, skill: SkillSpec, model: ModelSpec) -> bool:
        return skill.required_capabilities.issubset(model.capabilities)

    def _specialization_score(self, skill: SkillSpec, model: ModelSpec) -> float:
        score = 0.0
        if skill.id in model.skills:
            score += 0.8
        if model.id in skill.preferred_models:
            score += 0.2
        score += min(model.routing_priority * 0.05, 0.2)
        return min(score or 0.1, 1.0)

    def _capability_score(
        self, request: TaskRequest, skill: SkillSpec, model: ModelSpec
    ) -> float:
        required_capabilities: Set[str] = set(skill.required_capabilities)
        if request.requires_json:
            required_capabilities.add("json")
        if request.resolved_task_type() == "chat":
            required_capabilities.add("chat")
        if request.resolved_task_type() == "embedding":
            required_capabilities.add("embedding")

        if not required_capabilities:
            return 1.0
        matched = len(required_capabilities.intersection(model.capabilities))
        return matched / len(required_capabilities)

    def _latency_score(
        self, request: TaskRequest, skill: SkillSpec, model: ModelSpec
    ) -> float:
        input_tokens = request.estimated_input_tokens()
        output_tokens = request.max_output_tokens or skill.default_max_output_tokens
        estimated_latency = (
            (input_tokens + output_tokens) / 1000.0
        ) * model.estimated_latency_ms_per_1k

        latency_slo = request.latency_slo_ms or skill.latency_slo_ms or 4000
        if request.priority == "high":
            latency_slo *= 0.85
        if request.priority == "low":
            latency_slo *= 1.25

        if estimated_latency <= latency_slo:
            return 1.0
        return max(0.05, latency_slo / estimated_latency)

    def _context_score(
        self, request: TaskRequest, skill: SkillSpec, model: ModelSpec
    ) -> float:
        needed_context = max(request.estimated_input_tokens(), skill.min_context_tokens)
        if needed_context <= 0:
            return 1.0
        ratio = model.context_tokens / float(needed_context)
        if ratio >= 1.0:
            return min(1.0, 0.7 + min(ratio - 1.0, 1.0) * 0.3)
        return max(0.05, ratio)

    def _efficiency_score(self, model: ModelSpec) -> float:
        return 1.0 / (1.0 + (model.estimated_memory_gb / 4.0))

    def _health_score(self, request: TaskRequest, model: ModelSpec) -> float:
        telemetry = request.telemetry.get(model.id)
        if not telemetry:
            return 1.0
        if not telemetry.healthy:
            return 0.0

        score = 1.0
        score *= max(0.0, 1.0 - telemetry.error_rate)
        score *= max(0.1, 1.0 - min(telemetry.queue_depth, 10) / 10.0)
        if telemetry.cpu_utilization is not None:
            score *= max(0.2, 1.0 - max(0.0, telemetry.cpu_utilization - 0.7))
        if telemetry.p95_latency_ms and telemetry.p95_latency_ms > 0:
            skill = self._skills.get(request.skill_hint or "", None)
            latency_slo = request.latency_slo_ms or (skill.latency_slo_ms if skill else None)
            if latency_slo:
                score *= min(1.0, latency_slo / telemetry.p95_latency_ms)
        return max(0.0, min(score, 1.0))


def _looks_like_math(text: str) -> bool:
    math_keywords = ("equation", "solve", "integral", "matrix", "derivative", "proof")
    if any(keyword in text for keyword in math_keywords):
        return True
    return bool(re.search(r"\b\d+\s*[\+\-\*/=]\s*\d+\b", text))


def _looks_like_code_task(text: str) -> bool:
    code_keywords = (
        "api",
        "app",
        "backend",
        "bug",
        "build",
        "class",
        "code",
        "component",
        "css",
        "deploy",
        "docker",
        "dockerfile",
        "endpoint",
        "fastapi",
        "flask",
        "frontend",
        "function",
        "html",
        "http server",
        "implement",
        "javascript",
        "json",
        "kubernetes",
        "module",
        "pytest",
        "python",
        "react",
        "refactor",
        "server",
        "site",
        "sql",
        "stack trace",
        "test",
        "typescript",
        "unit test",
        "website",
    )
    return any(keyword in text for keyword in code_keywords)
