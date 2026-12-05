from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import time
from typing import Dict, Iterator, List, Literal, Optional, Sequence, Tuple

import httpx
from pydantic import Field, model_validator
import yaml

from multimodel_runtime.routing import Router, TaskRequest
from multimodel_runtime.schema import FleetConfig, StrictBaseModel

JobStatus = Literal["generated", "built", "tested", "deployed", "validated"]
StepStatus = Literal["completed", "skipped"]

WEBSITE_FALLBACK_FILES = (".dockerignore", "Dockerfile", "README.md", "server.py", "site/index.html", "site/styles.css")
RESERVED_WORKSPACE_PATHS = frozenset({"deploy/preview.yaml", "job.json"})


class CodeJobRequest(StrictBaseModel):
    prompt: str
    app_name: Optional[str] = None
    workspace_root: str = "generated-jobs"
    runtime_url: Optional[str] = "http://127.0.0.1:9001"
    namespace: str = "generated-previews"
    image_tag: Optional[str] = None
    run_workspace_build: bool = True
    run_tests: bool = True
    deploy: bool = True
    run_validation: bool = True
    local_validation_port: int = 18080
    max_repair_attempts: int = 1

    @model_validator(mode="after")
    def validate_request(self) -> "CodeJobRequest":
        if self.max_repair_attempts < 0:
            raise ValueError("max_repair_attempts must be >= 0")
        return self


class GeneratedFile(StrictBaseModel):
    path: str
    content: str

    @model_validator(mode="after")
    def validate_file(self) -> "GeneratedFile":
        self.path = _normalize_relative_path(self.path)
        return self


class JobCommands(StrictBaseModel):
    build: Optional[str] = None
    test: Optional[str] = None
    run: Optional[str] = None
    validation: Optional[str] = None


class DeploymentSpec(StrictBaseModel):
    dockerfile_path: str = "Dockerfile"
    container_port: int
    service_port: Optional[int] = None
    validate_path: str = "/"

    @model_validator(mode="after")
    def normalize(self) -> "DeploymentSpec":
        if self.service_port is None:
            self.service_port = self.container_port
        if self.container_port <= 0 or self.service_port <= 0:
            raise ValueError("container and service ports must be positive integers")
        if not self.validate_path.startswith("/"):
            self.validate_path = f"/{self.validate_path}"
        self.dockerfile_path = _normalize_relative_path(self.dockerfile_path)
        return self


class GeneratedCodeBundle(StrictBaseModel):
    summary: str = ""
    task_kind: str = "other"
    files: List[GeneratedFile] = Field(default_factory=list)
    commands: JobCommands = Field(default_factory=JobCommands)
    deployment: Optional[DeploymentSpec] = None

    @model_validator(mode="after")
    def validate_bundle(self) -> "GeneratedCodeBundle":
        if not self.files:
            raise ValueError("generated bundle must include at least one file")
        seen = set()
        for generated_file in self.files:
            path_key = _path_key(generated_file.path)
            if path_key in seen:
                raise ValueError(f"duplicate generated file path '{generated_file.path}'")
            seen.add(path_key)
        self.summary = _limit_text(self.summary or "", 240)
        self.task_kind = _limit_text(self.task_kind or "other", 48) or "other"
        return self

    def file_map(self) -> Dict[str, str]:
        return {generated_file.path: generated_file.content for generated_file in self.files}


class JobStep(StrictBaseModel):
    attempt: int
    name: str
    status: StepStatus
    detail: str


class GenerationResult(StrictBaseModel):
    bundle: GeneratedCodeBundle
    generation_model_id: Optional[str] = None
    notes: List[str] = Field(default_factory=list)


class CodeJobResult(StrictBaseModel):
    job_id: str
    app_name: str
    workspace_dir: str
    manifest_path: Optional[str] = None
    namespace: str
    selected_skill_id: str
    selected_model_id: str
    generation_model_id: Optional[str] = None
    task_kind: str
    summary: str
    image_tag: Optional[str] = None
    deployable: bool = False
    files_written: List[str] = Field(default_factory=list)
    attempts: int = 0
    status: JobStatus = "generated"
    validation_url: Optional[str] = None
    validation_status_code: Optional[int] = None
    validation_excerpt: Optional[str] = None
    build_command: Optional[str] = None
    test_command: Optional[str] = None
    run_command: Optional[str] = None
    validation_command: Optional[str] = None
    deploy_command: Optional[str] = None
    port_forward_command: Optional[str] = None
    steps: List[JobStep] = Field(default_factory=list)
    notes: List[str] = Field(default_factory=list)


def run_code_job(config: FleetConfig, request: CodeJobRequest) -> CodeJobResult:
    router = Router(config)
    decision = router.route(
        TaskRequest(
            task=request.prompt,
            requires_json=True,
            max_output_tokens=1800,
        )
    )

    app_name = _build_job_name(request.app_name or request.prompt)
    workspace_dir = Path(request.workspace_root).expanduser().resolve() / app_name
    workspace_dir.mkdir(parents=True, exist_ok=False)

    generation = _generate_initial_bundle(
        request=request,
        selected_model_id=decision.selected_model_id,
    )
    current_bundle = generation.bundle

    result = CodeJobResult(
        job_id=app_name,
        app_name=app_name,
        workspace_dir=str(workspace_dir),
        namespace=request.namespace,
        selected_skill_id=decision.skill_id,
        selected_model_id=decision.selected_model_id,
        generation_model_id=generation.generation_model_id or decision.selected_model_id,
        task_kind=current_bundle.task_kind,
        summary=current_bundle.summary,
        image_tag=request.image_tag or f"{app_name}:preview",
        notes=list(generation.notes),
    )
    result.steps.append(
        JobStep(
            attempt=0,
            name="route",
            status="completed",
            detail=(
                f"routed task to skill '{decision.skill_id}' using model "
                f"'{decision.selected_model_id}'"
            ),
        )
    )

    deployable = _is_deployable_bundle(current_bundle)
    result.deployable = deployable
    result.build_command = current_bundle.commands.build
    result.test_command = current_bundle.commands.test
    result.run_command = current_bundle.commands.run
    result.validation_command = current_bundle.commands.validation

    final_status: JobStatus = "generated"
    failure_detail: Optional[str] = None

    for attempt in range(1, request.max_repair_attempts + 2):
        result.attempts = attempt
        result.task_kind = current_bundle.task_kind
        result.summary = current_bundle.summary
        result.files_written = sorted(current_bundle.file_map().keys())
        result.deployable = _is_deployable_bundle(current_bundle)
        result.build_command = current_bundle.commands.build
        result.test_command = current_bundle.commands.test
        result.run_command = current_bundle.commands.run
        result.validation_command = current_bundle.commands.validation
        result.manifest_path = None
        result.deploy_command = None
        result.port_forward_command = None
        result.validation_url = None
        result.validation_status_code = None
        result.validation_excerpt = None

        _write_workspace(
            workspace_dir=workspace_dir,
            bundle=current_bundle,
            request=request,
            result=result,
        )
        _write_job_metadata(workspace_dir=workspace_dir, result=result)
        result.steps.append(
            JobStep(
                attempt=attempt,
                name="generate-workspace",
                status="completed",
                detail=f"wrote {len(current_bundle.files)} generated files into the workspace",
            )
        )

        try:
            if request.run_workspace_build and current_bundle.commands.build:
                _run_workspace_command(current_bundle.commands.build, workspace_dir)
                final_status = "built"
                result.steps.append(
                    JobStep(
                        attempt=attempt,
                        name="workspace-build",
                        status="completed",
                        detail=f"ran build command: {current_bundle.commands.build}",
                    )
                )
            else:
                if not request.run_workspace_build:
                    build_skip_detail = "build step was disabled by request"
                else:
                    build_skip_detail = "generated bundle did not include a build command"
                result.steps.append(
                    JobStep(
                        attempt=attempt,
                        name="workspace-build",
                        status="skipped",
                        detail=build_skip_detail,
                    )
                )

            if request.run_tests and current_bundle.commands.test:
                _run_workspace_command(current_bundle.commands.test, workspace_dir)
                final_status = "tested"
                result.steps.append(
                    JobStep(
                        attempt=attempt,
                        name="workspace-test",
                        status="completed",
                        detail=f"ran test command: {current_bundle.commands.test}",
                    )
                )
            else:
                if not request.run_tests:
                    test_skip_detail = "test step was disabled by request"
                else:
                    test_skip_detail = "generated bundle did not include a test command"
                result.steps.append(
                    JobStep(
                        attempt=attempt,
                        name="workspace-test",
                        status="skipped",
                        detail=test_skip_detail,
                    )
                )

            deployed_preview = False
            if request.deploy and result.deployable:
                deployment = current_bundle.deployment
                if not deployment:
                    raise RuntimeError("deployable bundle is missing deployment metadata")
                manifest_path = _write_preview_manifest(
                    workspace_dir=workspace_dir,
                    app_name=app_name,
                    namespace=request.namespace,
                    image_tag=result.image_tag or f"{app_name}:preview",
                    deployment=deployment,
                )
                result.manifest_path = str(manifest_path)
                result.deploy_command = f"kubectl apply -f {manifest_path}"
                result.port_forward_command = (
                    f"kubectl port-forward service/{app_name} -n {request.namespace} "
                    f"{request.local_validation_port}:{deployment.service_port}"
                )

                _run_command(
                    [
                        "docker",
                        "build",
                        "-t",
                        result.image_tag or f"{app_name}:preview",
                        "-f",
                        str(workspace_dir / deployment.dockerfile_path),
                        str(workspace_dir),
                    ]
                )
                result.steps.append(
                    JobStep(
                        attempt=attempt,
                        name="image-build",
                        status="completed",
                        detail=(
                            f"built docker image '{result.image_tag}' from "
                            f"{deployment.dockerfile_path}"
                        ),
                    )
                )
                _run_command(["minikube", "image", "load", result.image_tag or f"{app_name}:preview"])
                _run_command(["kubectl", "apply", "-f", str(manifest_path)])
                _run_command(
                    [
                        "kubectl",
                        "rollout",
                        "status",
                        f"deployment/{app_name}",
                        "-n",
                        request.namespace,
                        "--timeout=300s",
                    ]
                )
                deployed_preview = True
                final_status = "deployed"
                result.steps.append(
                    JobStep(
                        attempt=attempt,
                        name="deploy-preview",
                        status="completed",
                        detail=(
                            f"deployed preview '{app_name}' to namespace '{request.namespace}' "
                            f"on service port {deployment.service_port}"
                        ),
                    )
                )

            else:
                if request.deploy and not result.deployable:
                    result.notes.append(
                        "generated bundle did not include Dockerfile and port metadata, "
                        "so preview deployment was skipped"
                    )
                if not request.deploy:
                    deploy_skip_detail = "deploy step was disabled by request"
                elif not result.deployable:
                    deploy_skip_detail = (
                        "generated bundle did not include both a Dockerfile and deployment metadata"
                    )
                else:
                    deploy_skip_detail = "deploy step was skipped"
                result.steps.append(
                    JobStep(
                        attempt=attempt,
                        name="deploy-preview",
                        status="skipped",
                        detail=deploy_skip_detail,
                    )
                )

            if request.run_validation:
                if deployed_preview:
                    if not current_bundle.deployment:
                        raise RuntimeError("deployable bundle is missing deployment metadata")
                    validation_url, validation_status, validation_excerpt = _validate_preview(
                        namespace=request.namespace,
                        service_name=app_name,
                        local_port=request.local_validation_port,
                        remote_port=(
                            current_bundle.deployment.service_port
                            or current_bundle.deployment.container_port
                        ),
                        validate_path=current_bundle.deployment.validate_path,
                    )
                    result.validation_url = validation_url
                    result.validation_status_code = validation_status
                    result.validation_excerpt = validation_excerpt
                    final_status = "validated"
                    result.steps.append(
                        JobStep(
                            attempt=attempt,
                            name="validate-preview",
                            status="completed",
                            detail=(
                                f"validated the deployed preview at {validation_url} "
                                f"with HTTP {validation_status}"
                            ),
                        )
                    )
                elif current_bundle.commands.validation:
                    validation_output = _run_workspace_command(
                        current_bundle.commands.validation,
                        workspace_dir,
                        timeout_seconds=60,
                    )
                    result.validation_excerpt = _limit_text(
                        validation_output or "validation command completed successfully",
                        220,
                    )
                    final_status = "validated"
                    result.steps.append(
                        JobStep(
                            attempt=attempt,
                            name="validate-workspace",
                            status="completed",
                            detail=(
                                f"ran local validation command: "
                                f"{current_bundle.commands.validation}"
                            ),
                        )
                    )
                else:
                    result.steps.append(
                        JobStep(
                            attempt=attempt,
                            name="validate-workspace",
                            status="skipped",
                            detail=(
                                "generated bundle did not include a local validation command "
                                "and no deployed preview was available"
                            ),
                        )
                    )
            elif deployed_preview:
                result.steps.append(
                    JobStep(
                        attempt=attempt,
                        name="validate-preview",
                        status="skipped",
                        detail="validation step was disabled by request",
                    )
                )
            elif current_bundle.commands.validation:
                result.steps.append(
                    JobStep(
                        attempt=attempt,
                        name="validate-workspace",
                        status="skipped",
                        detail="validation step was disabled by request",
                    )
                )
            else:
                result.steps.append(
                    JobStep(
                        attempt=attempt,
                        name="validate-workspace",
                        status="skipped",
                        detail="generated bundle did not include a local validation command",
                    )
                )

            failure_detail = None
            break
        except RuntimeError as exc:
            failure_detail = str(exc)
            if attempt > request.max_repair_attempts:
                _write_job_metadata(workspace_dir=workspace_dir, result=result)
                raise

            repaired_bundle, repair_model_id, repair_notes = _repair_bundle(
                request=request,
                selected_model_id=result.selected_model_id,
                current_bundle=current_bundle,
                failure_detail=failure_detail,
                attempt=attempt,
            )
            current_bundle = repaired_bundle
            result.generation_model_id = repair_model_id or result.generation_model_id
            result.notes.extend(repair_notes)
            result.steps.append(
                JobStep(
                    attempt=attempt,
                    name="repair",
                    status="completed",
                    detail=f"regenerated workspace after failure: {failure_detail}",
                )
            )

    result.status = final_status
    _write_job_metadata(workspace_dir=workspace_dir, result=result)
    return result


def _generate_initial_bundle(
    request: CodeJobRequest,
    selected_model_id: str,
) -> GenerationResult:
    notes: List[str] = []
    if request.runtime_url:
        try:
            bundle, generation_model_id = _request_generated_bundle(
                runtime_url=request.runtime_url,
                prompt=request.prompt,
            )
            notes.append(
                "workspace was generated through the routed runtime before any local "
                "build, deploy, or validation steps"
            )
            return GenerationResult(
                bundle=_merge_with_fallback_if_needed(
                    prompt=request.prompt,
                    selected_model_id=selected_model_id,
                    generated=bundle,
                ),
                generation_model_id=generation_model_id,
                notes=notes,
            )
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            notes.append(f"runtime generation failed: {exc}")

    fallback_bundle = _fallback_bundle_for_prompt(
        prompt=request.prompt,
        selected_model_id=selected_model_id,
    )
    if fallback_bundle is None:
        raise RuntimeError(
            "runtime generation is required for this task because no deterministic "
            "fallback exists. Start the routed runtime and retry."
        )
    notes.append(
        "used deterministic fallback generation because the runtime was unavailable "
        "or returned invalid JSON"
    )
    return GenerationResult(
        bundle=fallback_bundle,
        generation_model_id=selected_model_id,
        notes=notes,
    )


def _repair_bundle(
    request: CodeJobRequest,
    selected_model_id: str,
    current_bundle: GeneratedCodeBundle,
    failure_detail: str,
    attempt: int,
) -> Tuple[GeneratedCodeBundle, Optional[str], List[str]]:
    if not request.runtime_url:
        raise RuntimeError(failure_detail)

    try:
        repaired_bundle, generation_model_id = _request_generated_bundle(
            runtime_url=request.runtime_url,
            prompt=request.prompt,
            current_bundle=current_bundle,
            failure_detail=failure_detail,
            attempt=attempt,
        )
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise RuntimeError(
            f"repair attempt failed after the original error '{failure_detail}': {exc}"
        ) from exc

    merged_bundle = _merge_with_fallback_if_needed(
        prompt=request.prompt,
        selected_model_id=selected_model_id,
        generated=repaired_bundle,
    )
    notes = [
        f"repair attempt {attempt} used the routed runtime after failure: {failure_detail}"
    ]
    return merged_bundle, generation_model_id or selected_model_id, notes


def _request_generated_bundle(
    runtime_url: str,
    prompt: str,
    current_bundle: Optional[GeneratedCodeBundle] = None,
    failure_detail: Optional[str] = None,
    attempt: int = 0,
) -> Tuple[GeneratedCodeBundle, Optional[str]]:
    system_prompt = (
        "You generate code job workspaces as strict JSON. Return one JSON object only "
        "with keys: summary, task_kind, files, commands, deployment. "
        "files must be an array of objects with path and content. "
        "commands must be an object with optional string keys build, test, run, validation. "
        "deployment must either be null or an object with dockerfile_path, "
        "container_port, optional service_port, and validate_path. "
        "If the task is a deployable HTTP app, include a Dockerfile and deployment "
        "metadata. If not deployable, set deployment to null and include a validation "
        "command whenever you can prove behavior locally. "
        "Use ASCII only. Keep the file set compact and runnable."
    )

    user_sections = [f"Create a code workspace for this task:\n{prompt}"]
    if current_bundle is not None and failure_detail:
        user_sections.append(
            "The previous attempt failed. Regenerate the workspace by fixing the issue "
            "while preserving the overall goal."
        )
        user_sections.append(f"Failure detail:\n{failure_detail}")
        user_sections.append(
            "Current workspace JSON:\n"
            + json.dumps(current_bundle.model_dump(mode="json"), indent=2)
        )
        user_sections.append(f"Repair attempt index: {attempt}")
    user_sections.append(
        "Prefer Python for simple backend or HTTP server tasks unless the prompt "
        "explicitly requires another stack."
    )
    user_sections.append(
        "If the task is not meant to be deployed as an HTTP service, prefer a concise "
        "local validation command that demonstrates the expected behavior."
    )

    payload = {
        "model": "auto",
        "task": prompt,
        "requires_json": True,
        "max_tokens": 2200,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "\n\n".join(user_sections)},
        ],
    }

    with httpx.Client(timeout=httpx.Timeout(120.0, connect=5.0)) as client:
        response = client.post(
            f"{runtime_url.rstrip('/')}/v1/chat/completions",
            json=payload,
        )
        response.raise_for_status()
        body = response.json()

    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("runtime generation response did not include chat choices")

    message = choices[0].get("message", {})
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("runtime generation response did not include message content")

    parsed = _extract_json_payload(content)
    generation_model_id = response.headers.get("x-routed-model") or body.get("model")
    return GeneratedCodeBundle.model_validate(parsed), generation_model_id


def _merge_with_fallback_if_needed(
    prompt: str,
    selected_model_id: str,
    generated: GeneratedCodeBundle,
) -> GeneratedCodeBundle:
    fallback = _fallback_bundle_for_prompt(prompt=prompt, selected_model_id=selected_model_id)
    if fallback is None:
        return generated
    return _merge_bundles(fallback, generated)


def _merge_bundles(base: GeneratedCodeBundle, overlay: GeneratedCodeBundle) -> GeneratedCodeBundle:
    merged_files = base.file_map()
    merged_files.update(overlay.file_map())
    deployment = overlay.deployment or base.deployment
    commands = JobCommands(
        build=overlay.commands.build or base.commands.build,
        test=overlay.commands.test or base.commands.test,
        run=overlay.commands.run or base.commands.run,
        validation=overlay.commands.validation or base.commands.validation,
    )
    ordered_paths = list(base.file_map().keys())
    for path in overlay.file_map():
        if path not in ordered_paths:
            ordered_paths.append(path)
    return GeneratedCodeBundle(
        summary=overlay.summary or base.summary,
        task_kind=overlay.task_kind or base.task_kind,
        files=[GeneratedFile(path=path, content=merged_files[path]) for path in ordered_paths],
        commands=commands,
        deployment=deployment,
    )


def _fallback_bundle_for_prompt(
    prompt: str,
    selected_model_id: str,
) -> Optional[GeneratedCodeBundle]:
    if not _looks_like_website_task(prompt):
        return None

    app_title = _limit_text(prompt.strip().capitalize(), 84) or "Preview website"
    content_sections = [
        "This preview app was scaffolded from a coding task and can be containerized immediately.",
        f"The routed model for the task was {selected_model_id}, which makes the preview reproducible.",
        "Docker and Kubernetes assets are included so the service can be built, deployed, and validated.",
    ]

    files = {
        "server.py": _render_server_py(),
        "site/index.html": _render_index_html(app_title, content_sections),
        "site/styles.css": _render_styles_css(),
        "Dockerfile": _render_dockerfile(),
        ".dockerignore": _render_dockerignore(),
        "README.md": _render_workspace_readme(prompt, selected_model_id),
    }
    return GeneratedCodeBundle(
        summary="Deterministic fallback website workspace with a Python HTTP server.",
        task_kind="web-app",
        files=[GeneratedFile(path=path, content=content) for path, content in files.items()],
        commands=JobCommands(
            build="python -m py_compile server.py",
            test="python -m py_compile server.py",
            run="python server.py",
            validation="python -m py_compile server.py",
        ),
        deployment=DeploymentSpec(
            dockerfile_path="Dockerfile",
            container_port=8080,
            service_port=8080,
            validate_path="/",
        ),
    )


def _write_workspace(
    workspace_dir: Path,
    bundle: GeneratedCodeBundle,
    request: CodeJobRequest,
    result: CodeJobResult,
) -> None:
    _reset_workspace_dir(workspace_dir)
    for generated_file in bundle.files:
        file_path = workspace_dir / generated_file.path
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(generated_file.content, encoding="utf-8")

    if result.deployable and bundle.deployment and request.deploy:
        manifest_path = _write_preview_manifest(
            workspace_dir=workspace_dir,
            app_name=result.app_name,
            namespace=request.namespace,
            image_tag=result.image_tag or f"{result.app_name}:preview",
            deployment=bundle.deployment,
        )
        result.manifest_path = str(manifest_path)
        result.deploy_command = f"kubectl apply -f {manifest_path}"
        result.port_forward_command = (
            f"kubectl port-forward service/{result.app_name} -n {request.namespace} "
            f"{request.local_validation_port}:{bundle.deployment.service_port}"
        )


def _write_job_metadata(workspace_dir: Path, result: CodeJobResult) -> None:
    (workspace_dir / "job.json").write_text(
        json.dumps(result.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )


def _write_preview_manifest(
    workspace_dir: Path,
    app_name: str,
    namespace: str,
    image_tag: str,
    deployment: DeploymentSpec,
) -> Path:
    deploy_dir = workspace_dir / "deploy"
    deploy_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = deploy_dir / "preview.yaml"
    labels = {
        "app.kubernetes.io/name": app_name,
        "app.kubernetes.io/component": "preview-app",
        "app.kubernetes.io/part-of": "multimodel-agent",
    }
    manifests = [
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {"name": namespace},
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": app_name, "namespace": namespace, "labels": labels},
            "spec": {
                "replicas": 1,
                "selector": {"matchLabels": {"app": app_name}},
                "template": {
                    "metadata": {"labels": {"app": app_name, **labels}},
                    "spec": {
                        "containers": [
                            {
                                "name": app_name,
                                "image": image_tag,
                                "imagePullPolicy": "IfNotPresent",
                                "ports": [{"containerPort": deployment.container_port}],
                                "env": [
                                    {"name": "PORT", "value": str(deployment.container_port)}
                                ],
                                "resources": {
                                    "requests": {"cpu": "100m", "memory": "128Mi"},
                                    "limits": {"cpu": "500m", "memory": "256Mi"},
                                },
                                "readinessProbe": {
                                    "httpGet": {
                                        "path": deployment.validate_path,
                                        "port": deployment.container_port,
                                    }
                                },
                                "livenessProbe": {
                                    "httpGet": {
                                        "path": deployment.validate_path,
                                        "port": deployment.container_port,
                                    }
                                },
                            }
                        ]
                    },
                },
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": app_name, "namespace": namespace, "labels": labels},
            "spec": {
                "type": "ClusterIP",
                "selector": {"app": app_name},
                "ports": [
                    {
                        "name": "http",
                        "port": deployment.service_port,
                        "targetPort": deployment.container_port,
                    }
                ],
            },
        },
    ]
    manifest_path.write_text(yaml.safe_dump_all(manifests, sort_keys=False), encoding="utf-8")
    return manifest_path


def _reset_workspace_dir(workspace_dir: Path) -> None:
    for child in workspace_dir.iterdir():
        if child.is_symlink() or child.is_file():
            child.unlink()
            continue
        if child.is_dir():
            shutil.rmtree(child)
            continue
        child.unlink()


def _run_workspace_command(
    command: str, cwd: Path, timeout_seconds: Optional[int] = None
) -> str:
    env = dict(os.environ)
    python_bin = str(Path(sys.executable).parent)
    current_path = env.get("PATH", "")
    env["PATH"] = f"{python_bin}:{current_path}" if current_path else python_bin
    try:
        completed = subprocess.run(
            ["/bin/sh", "-c", command],
            check=True,
            capture_output=True,
            text=True,
            cwd=str(cwd),
            env=env,
            timeout=timeout_seconds,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("shell is required to execute generated workspace commands") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"workspace command timed out after {timeout_seconds} seconds: {command}"
        ) from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        stdout = (exc.stdout or "").strip()
        message = stderr or stdout or f"workspace command failed: {command}"
        raise RuntimeError(message) from exc
    return (completed.stdout or "").strip()


def _run_command(args: Sequence[str]) -> str:
    try:
        completed = subprocess.run(
            list(args),
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"required command '{args[0]}' was not found on PATH") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        stdout = (exc.stdout or "").strip()
        message = stderr or stdout or f"{' '.join(args)} failed"
        raise RuntimeError(message) from exc
    return (completed.stdout or "").strip()


def _validate_preview(
    namespace: str,
    service_name: str,
    local_port: int,
    remote_port: int,
    validate_path: str,
) -> Tuple[str, int, str]:
    with _port_forward(
        namespace=namespace,
        service_name=service_name,
        local_port=local_port,
        remote_port=remote_port,
    ) as process:
        response = _wait_for_http(
            url=f"http://127.0.0.1:{local_port}{validate_path}",
            process=process,
        )
    excerpt = response.text.strip().replace("\n", " ")
    return (
        f"http://127.0.0.1:{local_port}{validate_path}",
        response.status_code,
        excerpt[:220],
    )


@contextmanager
def _port_forward(
    namespace: str,
    service_name: str,
    local_port: int,
    remote_port: int,
) -> Iterator[subprocess.Popen]:
    try:
        process = subprocess.Popen(
            [
                "kubectl",
                "port-forward",
                f"service/{service_name}",
                "-n",
                namespace,
                f"{local_port}:{remote_port}",
                "--address",
                "127.0.0.1",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("kubectl is required for preview validation but was not found") from exc

    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def _wait_for_http(url: str, process: subprocess.Popen, timeout_seconds: int = 60) -> httpx.Response:
    deadline = time.monotonic() + timeout_seconds
    with httpx.Client(timeout=2.0) as client:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("kubectl port-forward exited before the preview became ready")
            try:
                response = client.get(url)
                if response.status_code == 200:
                    return response
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
    raise RuntimeError("timed out waiting for the deployed preview to respond")


def _is_deployable_bundle(bundle: GeneratedCodeBundle) -> bool:
    if not bundle.deployment:
        return False
    return bundle.deployment.dockerfile_path in bundle.file_map()


def _build_job_name(value: str) -> str:
    base = _slugify(value) or "code-job"
    return f"{base[:38]}-{time.strftime('%Y%m%d%H%M%S')}"


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:48]


def _extract_json_payload(content: str) -> Dict[str, object]:
    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if not match:
            raise ValueError("generation response did not contain a JSON object")
        return json.loads(match.group(0))


def _normalize_relative_path(value: str) -> str:
    normalized = value.replace("\\", "/").strip()
    if not normalized:
        raise ValueError("workspace paths must not be empty")
    candidate = PurePosixPath(normalized)
    if candidate.is_absolute():
        raise ValueError("workspace paths must be relative")
    if any(part in ("", ".", "..") for part in candidate.parts):
        raise ValueError("workspace paths must not traverse directories")
    normalized_path = candidate.as_posix()
    if _path_key(normalized_path) in {_path_key(path) for path in RESERVED_WORKSPACE_PATHS}:
        raise ValueError(f"workspace path '{normalized_path}' is reserved for runtime metadata")
    return normalized_path


def _path_key(value: str) -> str:
    return value.replace("\\", "/").strip("/").casefold()


def _limit_text(value: str, limit: int) -> str:
    collapsed = re.sub(r"\s+", " ", value).strip()
    if len(collapsed) <= limit:
        return collapsed
    trimmed = collapsed[: limit - 1].rstrip()
    if " " in trimmed:
        trimmed = trimmed.rsplit(" ", 1)[0]
    return f"{trimmed}…"


def _looks_like_website_task(prompt: str) -> bool:
    lowered = prompt.lower()
    keywords = ("website", "web app", "http server", "landing page", "homepage", "site")
    return any(keyword in lowered for keyword in keywords)


def _render_server_py() -> str:
    return """from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parent / "site"
    port = int(os.environ.get("PORT", "8080"))
    handler = partial(SimpleHTTPRequestHandler, directory=str(root))
    server = ThreadingHTTPServer(("0.0.0.0", port), handler)
    print(f"serving {root} on 0.0.0.0:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
"""


def _render_index_html(title: str, sections: Sequence[str]) -> str:
    cards = "\n".join(
        f"        <article class=\"card\"><p>{section}</p></article>" for section in sections
    )
    return f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{title}</title>
    <link rel="stylesheet" href="styles.css">
  </head>
  <body>
    <main class="shell">
      <section class="hero">
        <p class="eyebrow">Routed coding preview</p>
        <h1>{title}</h1>
        <p class="subheadline">A fallback workspace generated for build, deploy, and validation.</p>
      </section>
      <section class="grid">
{cards}
      </section>
    </main>
  </body>
</html>
"""


def _render_styles_css() -> str:
    return """:root {
  --bg: #f8f1eb;
  --ink: #161616;
  --muted: #5d564f;
  --card: rgba(255, 255, 255, 0.74);
  --accent: #ff6b35;
}

* {
  box-sizing: border-box;
}

body {
  margin: 0;
  min-height: 100vh;
  font-family: "Avenir Next", "Segoe UI", sans-serif;
  color: var(--ink);
  background:
    radial-gradient(circle at top left, rgba(255, 107, 53, 0.15), transparent 38%),
    linear-gradient(145deg, #fffaf5, var(--bg));
}

.shell {
  width: min(1040px, calc(100% - 2rem));
  margin: 0 auto;
  padding: 3rem 0;
}

.hero {
  padding: 2rem;
  border-radius: 28px;
  background: rgba(255, 255, 255, 0.88);
  box-shadow: 0 28px 80px rgba(22, 22, 22, 0.08);
}

.eyebrow {
  margin: 0 0 1rem;
  text-transform: uppercase;
  letter-spacing: 0.16em;
  font-size: 0.8rem;
  color: var(--accent);
}

h1 {
  margin: 0;
  font-family: "Iowan Old Style", "Palatino Linotype", serif;
  font-size: clamp(2.8rem, 7vw, 5rem);
  line-height: 0.94;
}

.subheadline {
  max-width: 40rem;
  margin: 1.2rem 0 0;
  color: var(--muted);
  line-height: 1.7;
}

.grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 1rem;
  margin-top: 1.2rem;
}

.card {
  padding: 1.2rem;
  border-radius: 22px;
  background: var(--card);
  box-shadow: 0 12px 32px rgba(22, 22, 22, 0.05);
}

.card p {
  margin: 0;
  line-height: 1.7;
}
"""


def _render_dockerfile() -> str:
    return """FROM python:3.13-slim
WORKDIR /app
COPY server.py /app/server.py
COPY site /app/site
ENV PORT=8080
EXPOSE 8080
CMD ["python", "server.py"]
"""


def _render_dockerignore() -> str:
    return """__pycache__/
*.pyc
deploy/
job.json
"""


def _render_workspace_readme(prompt: str, selected_model_id: str) -> str:
    return f"""# Generated Website Preview

This workspace was generated from the following task:

{prompt}

The routed coding model was `{selected_model_id}`.
"""
