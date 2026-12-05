from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Optional

from multimodel_runtime.config import load_config
from multimodel_runtime.k8s import render_yaml
from multimodel_runtime.routing import Router, TaskRequest
from multimodel_runtime.smoke import (
    DEFAULT_CODE_PROMPT,
    DEFAULT_GENERAL_PROMPT,
    run_live_smoke_test,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="multimodel-runtime",
        description="Specialist runtime for lightweight open-source model fleets",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate = subparsers.add_parser("validate", help="Validate a fleet configuration")
    validate.add_argument("--config", required=True, help="Path to a fleet YAML file")

    route = subparsers.add_parser("route", help="Route a task against a fleet config")
    route.add_argument("--config", required=True, help="Path to a fleet YAML file")
    route.add_argument("--task", required=True, help="Task text to route")
    route.add_argument(
        "--task-type",
        default="auto",
        choices=["auto", "chat", "embedding", "rerank", "classification"],
    )
    route.add_argument("--skill", default=None, help="Optional explicit skill hint")
    route.add_argument(
        "--requires-json",
        action="store_true",
        help="Prefer models that advertise json output",
    )
    route.add_argument(
        "--max-output-tokens",
        type=int,
        default=None,
        help="Expected output token budget",
    )
    route.add_argument(
        "--latency-slo-ms",
        type=int,
        default=None,
        help="Target latency objective in milliseconds",
    )

    render = subparsers.add_parser(
        "render-k8s",
        help="Render Kubernetes manifests for the configured runtime and models",
    )
    render.add_argument("--config", required=True, help="Path to a fleet YAML file")
    render.add_argument(
        "--output",
        default=None,
        help="Optional output path for rendered YAML; defaults to stdout",
    )

    serve = subparsers.add_parser("serve", help="Serve the routing runtime API")
    serve.add_argument("--config", required=True, help="Path to a fleet YAML file")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=9000)

    smoke = subparsers.add_parser(
        "smoke-test",
        help="Run a live Kubernetes smoke test against the router runtime",
    )
    smoke.add_argument("--config", required=True, help="Path to a fleet YAML file")
    smoke.add_argument(
        "--namespace",
        default=None,
        help="Override the Kubernetes namespace from the config",
    )
    smoke.add_argument(
        "--service",
        default=None,
        help="Override the router service name from the config",
    )
    smoke.add_argument(
        "--router-deployment",
        default=None,
        help="Override the router deployment name from the config",
    )
    smoke.add_argument("--local-port", type=int, default=9000)
    smoke.add_argument("--remote-port", type=int, default=9000)
    smoke.add_argument("--timeout-seconds", type=int, default=300)
    smoke.add_argument(
        "--route-only",
        action="store_true",
        help="Validate routing decisions without proxying to upstream models",
    )
    smoke.add_argument(
        "--skip-model-wait",
        action="store_true",
        help="Wait only for the router deployment before testing",
    )
    smoke.add_argument(
        "--general-prompt",
        default=DEFAULT_GENERAL_PROMPT,
        help="Prompt used to verify the general model route",
    )
    smoke.add_argument(
        "--code-prompt",
        default=DEFAULT_CODE_PROMPT,
        help="Prompt used to verify the code model route",
    )
    smoke.add_argument(
        "--expected-general-model",
        default=None,
        help="Override the expected general model id",
    )
    smoke.add_argument(
        "--expected-code-model",
        default=None,
        help="Override the expected code model id",
    )

    return parser


def main(argv: Optional[list] = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "validate":
        config = load_config(args.config)
        print(
            f"Validated fleet '{config.fleet.name}' with "
            f"{len(config.models)} models and {len(config.skills)} skills."
        )
        return

    if args.command == "route":
        config = load_config(args.config)
        router = Router(config)
        decision = router.route(
            TaskRequest(
                task=args.task,
                task_type=args.task_type,
                skill_hint=args.skill,
                requires_json=args.requires_json,
                max_output_tokens=args.max_output_tokens,
                latency_slo_ms=args.latency_slo_ms,
            )
        )
        print(json.dumps(decision.model_dump(mode="json"), indent=2))
        return

    if args.command == "render-k8s":
        config = load_config(args.config)
        yaml_text = render_yaml(config)
        if args.output:
            output_path = Path(args.output)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(yaml_text)
            print(f"Wrote {output_path}")
        else:
            print(yaml_text)
        return

    if args.command == "serve":
        from multimodel_runtime.service import create_app
        import uvicorn

        config = load_config(args.config)
        uvicorn.run(create_app(config), host=args.host, port=args.port)
        return

    if args.command == "smoke-test":
        config = load_config(args.config)
        try:
            cases = run_live_smoke_test(
                config,
                namespace=args.namespace,
                service=args.service,
                router_deployment=args.router_deployment,
                local_port=args.local_port,
                remote_port=args.remote_port,
                timeout_seconds=args.timeout_seconds,
                route_only=args.route_only,
                skip_model_wait=args.skip_model_wait,
                general_prompt=args.general_prompt,
                code_prompt=args.code_prompt,
                expected_general_model=args.expected_general_model,
                expected_code_model=args.expected_code_model,
            )
        except (RuntimeError, ValueError) as exc:
            raise SystemExit(str(exc)) from exc
        print(f"Smoke test passed for {len(cases)} cases.")
        return

    parser.error(f"Unhandled command '{args.command}'")
