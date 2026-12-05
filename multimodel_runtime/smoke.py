from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Sequence

from multimodel_runtime.schema import FleetConfig


DEFAULT_GENERAL_PROMPT = "Summarize this incident ticket into three bullet points."
DEFAULT_CODE_PROMPT = "Fix this Python API bug and add a unit test for the stack trace."


@dataclass(frozen=True)
class SmokeCase:
    name: str
    prompt: str
    expected_model: str


def resolve_expected_model(
    config: FleetConfig, skill_id: str, override: Optional[str] = None
) -> str:
    if override:
        return override

    skills = config.skills_by_id()
    skill = skills.get(skill_id)
    if not skill:
        raise ValueError(f"Smoke test requires a '{skill_id}' skill in the config")

    if skill.preferred_models:
        return skill.preferred_models[0]

    for model in config.models:
        if skill_id in model.skills:
            return model.id

    raise ValueError(
        f"Smoke test could not resolve an expected model for skill '{skill_id}'"
    )


def default_cases(
    config: FleetConfig,
    general_prompt: str = DEFAULT_GENERAL_PROMPT,
    code_prompt: str = DEFAULT_CODE_PROMPT,
    expected_general_model: Optional[str] = None,
    expected_code_model: Optional[str] = None,
) -> List[SmokeCase]:
    return [
        SmokeCase(
            name="general-chat",
            prompt=general_prompt,
            expected_model=resolve_expected_model(
                config, "general_chat", expected_general_model
            ),
        ),
        SmokeCase(
            name="code-chat",
            prompt=code_prompt,
            expected_model=resolve_expected_model(
                config, "code_generation", expected_code_model
            ),
        ),
    ]


def build_chat_payload(prompt: str, route_only: bool = False) -> Dict[str, object]:
    payload: Dict[str, object] = {
        "model": "auto",
        "messages": [{"role": "user", "content": prompt}],
    }
    if route_only:
        payload["route_only"] = True
    return payload


def validate_chat_response(
    body: Dict[str, object],
    headers: Mapping[str, str],
    expected_model: str,
    route_only: bool,
) -> str:
    if route_only:
        selected_model = body.get("selected_model_id")
        if selected_model != expected_model:
            raise RuntimeError(
                f"Expected routed model '{expected_model}', got '{selected_model}'"
            )
        return str(selected_model)

    routed_model = _header_value(headers, "x-routed-model")
    if routed_model != expected_model:
        raise RuntimeError(
            f"Expected routed model header '{expected_model}', got '{routed_model}'"
        )

    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise RuntimeError(
            "Expected proxied chat response to include a non-empty 'choices' list"
        )
    return str(routed_model)


def run_live_smoke_test(
    config: FleetConfig,
    namespace: Optional[str] = None,
    service: Optional[str] = None,
    router_deployment: Optional[str] = None,
    local_port: int = 9000,
    remote_port: int = 9000,
    timeout_seconds: int = 300,
    route_only: bool = False,
    skip_model_wait: bool = False,
    general_prompt: str = DEFAULT_GENERAL_PROMPT,
    code_prompt: str = DEFAULT_CODE_PROMPT,
    expected_general_model: Optional[str] = None,
    expected_code_model: Optional[str] = None,
) -> List[SmokeCase]:
    namespace = namespace or config.fleet.namespace
    service = service or config.fleet.runtime.service_name
    router_deployment = router_deployment or config.fleet.runtime.deployment_name

    cases = default_cases(
        config,
        general_prompt=general_prompt,
        code_prompt=code_prompt,
        expected_general_model=expected_general_model,
        expected_code_model=expected_code_model,
    )

    _wait_for_deployment(namespace, router_deployment, timeout_seconds)
    if not route_only and not skip_model_wait:
        for model_id in _unique_model_ids(cases):
            _wait_for_deployment(namespace, model_id, timeout_seconds)

    with _port_forward(namespace, service, local_port, remote_port) as process:
        base_url = f"http://127.0.0.1:{local_port}"
        _wait_for_health(base_url, process, timeout_seconds)
        for case in cases:
            body, headers = _post_json(
                f"{base_url}/v1/chat/completions",
                build_chat_payload(case.prompt, route_only=route_only),
            )
            resolved_model = validate_chat_response(
                body,
                headers,
                case.expected_model,
                route_only=route_only,
            )
            print(f"[pass] {case.name}: routed to {resolved_model}")
    return cases


def _wait_for_deployment(namespace: str, deployment: str, timeout_seconds: int) -> None:
    print(f"Waiting for deployment/{deployment} in namespace {namespace}...")
    _run_kubectl(
        [
            "rollout",
            "status",
            f"deployment/{deployment}",
            "-n",
            namespace,
            f"--timeout={timeout_seconds}s",
        ]
    )


def _run_kubectl(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["kubectl", *args],
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("kubectl is required for smoke tests but was not found") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        stdout = (exc.stdout or "").strip()
        message = stderr or stdout or f"kubectl {' '.join(args)} failed"
        raise RuntimeError(message) from exc


@contextmanager
def _port_forward(namespace: str, service: str, local_port: int, remote_port: int):
    try:
        process = subprocess.Popen(
            [
                "kubectl",
                "port-forward",
                f"service/{service}",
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
        raise RuntimeError("kubectl is required for smoke tests but was not found") from exc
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


def _wait_for_health(base_url: str, process: subprocess.Popen, timeout_seconds: int) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("kubectl port-forward exited before the runtime became ready")
        try:
            request = urllib.request.Request(f"{base_url}/healthz", method="GET")
            with urllib.request.urlopen(request, timeout=2) as response:
                if response.status == 200:
                    return
        except urllib.error.URLError:
            time.sleep(0.5)
    raise RuntimeError("Timed out waiting for the runtime health endpoint")


def _post_json(url: str, payload: Dict[str, object]) -> tuple[Dict[str, object], Dict[str, str]]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            raw_body = response.read().decode("utf-8")
            body = json.loads(raw_body)
            return body, dict(response.getheaders())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Runtime returned HTTP {exc.code} for {url}: {detail}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach the runtime at {url}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Runtime returned non-JSON output for {url}") from exc


def _header_value(headers: Mapping[str, str], name: str) -> Optional[str]:
    for header_name, value in headers.items():
        if header_name.lower() == name.lower():
            return value
    return None


def _unique_model_ids(cases: Sequence[SmokeCase]) -> List[str]:
    seen = set()
    ordered: List[str] = []
    for case in cases:
        if case.expected_model in seen:
            continue
        seen.add(case.expected_model)
        ordered.append(case.expected_model)
    return ordered
