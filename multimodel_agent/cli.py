from __future__ import annotations

import argparse
import json
from typing import Optional

from multimodel_runtime.config import load_config

from multimodel_agent.orchestrator import CodeJobRequest, run_code_job


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="multimodel-agent",
        description="Agent orchestration workflows layered on top of the multimodel runtime",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser(
        "run",
        help=(
            "Generate a coding workspace through the routed runtime, then optionally "
            "build, deploy, and validate it"
        ),
    )
    run.add_argument("--config", required=True, help="Path to a fleet YAML file")
    run.add_argument("--prompt", required=True, help="Coding task to execute")
    run.add_argument(
        "--app-name",
        default=None,
        help="Optional job/app name; otherwise one is derived from the prompt",
    )
    run.add_argument(
        "--runtime-url",
        default="http://127.0.0.1:9001",
        help="Base URL of the routed runtime used for code generation and repair",
    )
    run.add_argument(
        "--workspace-root",
        default="generated-jobs",
        help="Directory where generated workspaces should be written",
    )
    run.add_argument(
        "--namespace",
        default="generated-previews",
        help="Kubernetes namespace for deployable preview apps",
    )
    run.add_argument(
        "--image-tag",
        default=None,
        help="Optional docker image tag; otherwise one is derived from the job id",
    )
    run.add_argument(
        "--local-validation-port",
        type=int,
        default=18080,
        help="Local port used during HTTP preview validation via kubectl port-forward",
    )
    run.add_argument(
        "--max-repair-attempts",
        type=int,
        default=1,
        help="How many times the agent should attempt to repair a failed job",
    )
    run.add_argument(
        "--skip-workspace-build",
        action="store_true",
        help="Skip generated workspace build commands",
    )
    run.add_argument(
        "--skip-tests",
        action="store_true",
        help="Skip generated workspace test commands",
    )
    run.add_argument(
        "--skip-deploy",
        action="store_true",
        help="Do not build an image or deploy a preview to Minikube",
    )
    run.add_argument(
        "--skip-validate",
        action="store_true",
        help="Skip final validation, including HTTP previews and local validation commands",
    )

    return parser


def main(argv: Optional[list] = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "run":
        config = load_config(args.config)
        try:
            result = run_code_job(
                config,
                CodeJobRequest(
                    prompt=args.prompt,
                    app_name=args.app_name,
                    runtime_url=args.runtime_url or None,
                    workspace_root=args.workspace_root,
                    namespace=args.namespace,
                    image_tag=args.image_tag,
                    run_workspace_build=not args.skip_workspace_build,
                    run_tests=not args.skip_tests,
                    deploy=not args.skip_deploy,
                    run_validation=not args.skip_validate,
                    local_validation_port=args.local_validation_port,
                    max_repair_attempts=args.max_repair_attempts,
                ),
            )
        except (RuntimeError, ValueError) as exc:
            raise SystemExit(str(exc)) from exc

        print(json.dumps(result.model_dump(mode="json"), indent=2))
        return

    parser.error(f"Unhandled command '{args.command}'")
