from __future__ import annotations

from typing import Dict, List, Optional, Union

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import ConfigDict, Field

from multimodel_runtime.routing import (
    ChatMessage,
    ModelTelemetry,
    Router,
    TaskRequest,
)
from multimodel_runtime.schema import FleetConfig, StrictBaseModel


class RoutedChatRequest(StrictBaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    model: str = "auto"
    messages: List[ChatMessage]
    task: Optional[str] = None
    skill_hint: Optional[str] = None
    requires_json: bool = False
    input_tokens_estimate: Optional[int] = None
    max_tokens: Optional[int] = None
    latency_slo_ms: Optional[int] = None
    route_only: bool = False
    telemetry: Dict[str, ModelTelemetry] = Field(default_factory=dict)

    def to_task_request(self) -> TaskRequest:
        return TaskRequest(
            task=self.task,
            task_type="chat",
            messages=self.messages,
            skill_hint=self.skill_hint,
            requires_json=self.requires_json,
            input_tokens_estimate=self.input_tokens_estimate,
            max_output_tokens=self.max_tokens,
            latency_slo_ms=self.latency_slo_ms,
            telemetry=self.telemetry,
        )


class RoutedEmbeddingRequest(StrictBaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    model: str = "auto"
    input: Union[str, List[str]]
    skill_hint: Optional[str] = "retrieval"
    input_tokens_estimate: Optional[int] = None
    route_only: bool = False
    telemetry: Dict[str, ModelTelemetry] = Field(default_factory=dict)

    def to_task_request(self) -> TaskRequest:
        values = self.input if isinstance(self.input, list) else [self.input]
        return TaskRequest(
            task_type="embedding",
            inputs=values,
            skill_hint=self.skill_hint,
            input_tokens_estimate=self.input_tokens_estimate,
            telemetry=self.telemetry,
        )


def create_app(config: FleetConfig) -> FastAPI:
    router = Router(config)
    app = FastAPI(
        title="Multimodel Agent Runtime",
        version="0.1.0",
        description="Routes requests to specialized lightweight open-source models",
    )
    client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=5.0))

    @app.on_event("shutdown")
    async def shutdown() -> None:
        await client.aclose()

    @app.get("/healthz")
    async def healthz() -> Dict[str, str]:
        return {"status": "ok", "fleet": config.fleet.name}

    @app.get("/v1/models")
    async def list_models() -> Dict[str, List[Dict[str, object]]]:
        return {
            "data": [
                {
                    "id": model.id,
                    "backend": model.backend,
                    "mode": model.mode,
                    "capabilities": sorted(model.capabilities),
                    "skills": model.skills,
                    "endpoint": model.endpoint_for("chat", config.fleet.namespace)
                    if model.mode == "chat"
                    else model.endpoint_for(model.mode, config.fleet.namespace),
                }
                for model in config.models
                if model.enabled
            ]
        }

    @app.post("/v1/route")
    async def route_task(request: TaskRequest) -> Dict[str, object]:
        try:
            decision = router.route(request)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return decision.model_dump(mode="json")

    @app.post("/v1/chat/completions")
    async def chat_completions(request: RoutedChatRequest) -> JSONResponse:
        try:
            if request.model not in ("", "auto"):
                decision = router.route_to_model(request.to_task_request(), request.model)
            else:
                decision = router.route(request.to_task_request())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if request.route_only:
            return JSONResponse(content=decision.model_dump(mode="json"))

        payload = request.model_dump(
            mode="json",
            exclude_none=True,
            exclude={
                "route_only",
                "skill_hint",
                "task",
                "requires_json",
                "input_tokens_estimate",
                "latency_slo_ms",
                "telemetry",
            },
        )
        if payload.get("stream"):
            raise HTTPException(status_code=501, detail="Streaming proxy is not implemented")

        payload["model"] = decision.selected_model_id
        return await _proxy_json(
            client=client,
            url=decision.selected_endpoint,
            payload=payload,
            decision=decision,
        )

    @app.post("/v1/embeddings")
    async def embeddings(request: RoutedEmbeddingRequest) -> JSONResponse:
        try:
            if request.model not in ("", "auto"):
                decision = router.route_to_model(request.to_task_request(), request.model)
            else:
                decision = router.route(request.to_task_request())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if request.route_only:
            return JSONResponse(content=decision.model_dump(mode="json"))

        payload = request.model_dump(
            mode="json",
            exclude_none=True,
            exclude={
                "route_only",
                "skill_hint",
                "input_tokens_estimate",
                "telemetry",
            },
        )
        payload["model"] = decision.selected_model_id
        return await _proxy_json(
            client=client,
            url=decision.selected_endpoint,
            payload=payload,
            decision=decision,
        )

    return app


async def _proxy_json(
    client: httpx.AsyncClient,
    url: str,
    payload: Dict[str, object],
    decision: object,
) -> JSONResponse:
    try:
        response = await client.post(url, json=payload)
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Upstream request to '{url}' failed: {exc}",
        ) from exc

    try:
        body = response.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Upstream response from '{url}' was not JSON",
        ) from exc

    headers = {
        "x-routed-model": getattr(decision, "selected_model_id"),
        "x-routed-skill": getattr(decision, "skill_id"),
    }
    return JSONResponse(status_code=response.status_code, content=body, headers=headers)
