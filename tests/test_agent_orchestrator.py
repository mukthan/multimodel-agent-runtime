from pathlib import Path

import pytest

from multimodel_agent.orchestrator import (
    CodeJobRequest,
    DeploymentSpec,
    GeneratedCodeBundle,
    GeneratedFile,
    JobCommands,
    run_code_job,
)
from multimodel_runtime.config import load_config


CONFIG = load_config(
    Path(__file__).resolve().parents[1] / "config" / "minikube.cpu-dual.yaml"
)


def test_run_code_job_writes_generic_workspace(tmp_path: Path, monkeypatch) -> None:
    def fake_request_generated_bundle(
        runtime_url: str,
        prompt: str,
        current_bundle=None,
        failure_detail=None,
        attempt: int = 0,
    ):
        return (
            GeneratedCodeBundle(
                summary="Small Fibonacci helper library with tests.",
                task_kind="library",
                files=[
                    GeneratedFile(
                        path="fib.py",
                        content=(
                            "def fib(n: int) -> int:\n"
                            "    if n < 2:\n"
                            "        return n\n"
                            "    return fib(n - 1) + fib(n - 2)\n"
                        ),
                    ),
                    GeneratedFile(
                        path="test_fib.py",
                        content=(
                            "from fib import fib\n\n"
                            "def test_fib() -> None:\n"
                            "    assert fib(7) == 13\n"
                        ),
                    ),
                ],
                commands=JobCommands(
                    build="python -m py_compile fib.py",
                    test="pytest -q",
                    run=None,
                ),
                deployment=None,
            ),
            "qwen-coder-cpu",
        )

    monkeypatch.setattr(
        "multimodel_agent.orchestrator._request_generated_bundle",
        fake_request_generated_bundle,
    )

    result = run_code_job(
        CONFIG,
        CodeJobRequest(
            prompt="Create a Fibonacci helper library with tests.",
            runtime_url="http://runtime.test",
            workspace_root=str(tmp_path),
            run_workspace_build=False,
            run_tests=False,
            deploy=False,
            run_validation=False,
        ),
    )

    workspace_dir = Path(result.workspace_dir)
    assert result.selected_skill_id == "code_generation"
    assert result.selected_model_id == "qwen-coder-cpu"
    assert result.task_kind == "library"
    assert result.deployable is False
    assert (workspace_dir / "fib.py").exists()
    assert (workspace_dir / "test_fib.py").exists()
    assert (workspace_dir / "job.json").exists()


def test_run_code_job_can_fallback_for_website_prompt(tmp_path: Path) -> None:
    result = run_code_job(
        CONFIG,
        CodeJobRequest(
            prompt="Build a website with an HTTP server for preview validation.",
            runtime_url=None,
            workspace_root=str(tmp_path),
            run_workspace_build=False,
            run_tests=False,
            deploy=False,
            run_validation=False,
        ),
    )

    workspace_dir = Path(result.workspace_dir)
    assert result.selected_skill_id == "code_generation"
    assert result.deployable is True
    assert (workspace_dir / "server.py").exists()
    assert (workspace_dir / "site" / "index.html").exists()
    assert any("deterministic fallback" in note for note in result.notes)


def test_run_code_job_can_validate_fallback_workspace_locally(tmp_path: Path) -> None:
    result = run_code_job(
        CONFIG,
        CodeJobRequest(
            prompt="Build a website with an HTTP server for preview validation.",
            runtime_url=None,
            workspace_root=str(tmp_path),
            run_workspace_build=True,
            run_tests=True,
            deploy=False,
            run_validation=True,
        ),
    )

    assert result.status == "validated"
    assert result.deployable is True
    assert result.validation_command == "python -m py_compile server.py"
    assert result.validation_excerpt == "validation command completed successfully"
    assert any(
        step.name == "validate-workspace" and step.status == "completed"
        for step in result.steps
    )


def test_run_code_job_uses_repair_loop_after_build_failure(
    tmp_path: Path, monkeypatch
) -> None:
    calls = {"generation": 0, "build": 0}

    def fake_request_generated_bundle(
        runtime_url: str,
        prompt: str,
        current_bundle=None,
        failure_detail=None,
        attempt: int = 0,
    ):
        calls["generation"] += 1
        if calls["generation"] == 1:
            return (
                GeneratedCodeBundle(
                    summary="Broken script on first attempt.",
                    task_kind="script",
                    files=[
                        GeneratedFile(path="main.py", content="print('broken attempt')\n"),
                        GeneratedFile(path="stale.py", content="print('remove me')\n"),
                    ],
                    commands=JobCommands(
                        build="python -m py_compile stale.py",
                        test=None,
                        run="python main.py",
                    ),
                    deployment=None,
                ),
                "qwen-coder-cpu",
            )
        return (
            GeneratedCodeBundle(
                summary="Fixed script after repair.",
                task_kind="script",
                files=[
                    GeneratedFile(path="main.py", content="print('fixed attempt')\n")
                ],
                commands=JobCommands(
                    build="python -m py_compile main.py",
                    test=None,
                    run="python main.py",
                ),
                deployment=None,
            ),
            "qwen-coder-cpu",
        )

    def fake_run_workspace_command(command: str, cwd: Path) -> str:
        calls["build"] += 1
        if calls["build"] == 1:
            raise RuntimeError("simulated build failure")
        return ""

    monkeypatch.setattr(
        "multimodel_agent.orchestrator._request_generated_bundle",
        fake_request_generated_bundle,
    )
    monkeypatch.setattr(
        "multimodel_agent.orchestrator._run_workspace_command",
        fake_run_workspace_command,
    )

    result = run_code_job(
        CONFIG,
        CodeJobRequest(
            prompt="Create a small Python script and make sure it builds.",
            runtime_url="http://runtime.test",
            workspace_root=str(tmp_path),
            run_workspace_build=True,
            run_tests=False,
            deploy=False,
            run_validation=False,
            max_repair_attempts=1,
        ),
    )

    workspace_dir = Path(result.workspace_dir)
    assert result.attempts == 2
    assert any(step.name == "repair" for step in result.steps)
    assert result.build_command == "python -m py_compile main.py"
    assert (workspace_dir / "main.py").read_text() == "print('fixed attempt')\n"
    assert not (workspace_dir / "stale.py").exists()


def test_run_code_job_marks_deployable_when_bundle_has_dockerfile(tmp_path: Path, monkeypatch) -> None:
    def fake_request_generated_bundle(
        runtime_url: str,
        prompt: str,
        current_bundle=None,
        failure_detail=None,
        attempt: int = 0,
    ):
        return (
            GeneratedCodeBundle(
                summary="Simple HTTP app with Docker support.",
                task_kind="service",
                files=[
                    GeneratedFile(path="app.py", content="print('hello')\n"),
                    GeneratedFile(path="Dockerfile", content="FROM python:3.13-slim\n"),
                ],
                commands=JobCommands(build=None, test=None, run="python app.py"),
                deployment=DeploymentSpec(
                    dockerfile_path="Dockerfile",
                    container_port=8080,
                    service_port=8080,
                    validate_path="/",
                ),
            ),
            "qwen-coder-cpu",
        )

    monkeypatch.setattr(
        "multimodel_agent.orchestrator._request_generated_bundle",
        fake_request_generated_bundle,
    )

    result = run_code_job(
        CONFIG,
        CodeJobRequest(
            prompt="Create a simple HTTP app with a Dockerfile.",
            runtime_url="http://runtime.test",
            workspace_root=str(tmp_path),
            run_workspace_build=False,
            run_tests=False,
            deploy=False,
            run_validation=False,
        ),
    )

    assert result.deployable is True
    assert "Dockerfile" in result.files_written


def test_run_code_job_can_run_local_validation_for_generic_task(
    tmp_path: Path, monkeypatch
) -> None:
    def fake_request_generated_bundle(
        runtime_url: str,
        prompt: str,
        current_bundle=None,
        failure_detail=None,
        attempt: int = 0,
    ):
        return (
            GeneratedCodeBundle(
                summary="CLI tool with a local validation command.",
                task_kind="cli",
                files=[
                    GeneratedFile(
                        path="cli.py",
                        content=(
                            "import sys\n\n"
                            "def main() -> None:\n"
                            "    sys.stdout.write('validation passed')\n\n"
                            "if __name__ == '__main__':\n"
                            "    main()\n"
                        ),
                    )
                ],
                commands=JobCommands(
                    build="python -m py_compile cli.py",
                    test=None,
                    run="python cli.py",
                    validation="python cli.py",
                ),
                deployment=None,
            ),
            "qwen-coder-cpu",
        )

    def fake_run_workspace_command(
        command: str, cwd: Path, timeout_seconds: int | None = None
    ) -> str:
        if command == "python cli.py":
            return "validation passed"
        return ""

    monkeypatch.setattr(
        "multimodel_agent.orchestrator._request_generated_bundle",
        fake_request_generated_bundle,
    )
    monkeypatch.setattr(
        "multimodel_agent.orchestrator._run_workspace_command",
        fake_run_workspace_command,
    )

    result = run_code_job(
        CONFIG,
        CodeJobRequest(
            prompt="Create a CLI tool that validates itself locally.",
            runtime_url="http://runtime.test",
            workspace_root=str(tmp_path),
            run_workspace_build=True,
            run_tests=False,
            deploy=False,
            run_validation=True,
        ),
    )

    assert result.status == "validated"
    assert result.deployable is False
    assert result.validation_command == "python cli.py"
    assert result.validation_excerpt == "validation passed"
    assert any(
        step.name == "validate-workspace" and step.status == "completed"
        for step in result.steps
    )


def test_generated_file_allows_empty_init_modules() -> None:
    generated = GeneratedFile(path="pkg/__init__.py", content="")

    assert generated.path == "pkg/__init__.py"
    assert generated.content == ""


def test_generated_file_rejects_reserved_runtime_metadata_paths() -> None:
    with pytest.raises(ValueError):
        GeneratedFile(path="job.json", content="reserved")

    with pytest.raises(ValueError):
        GeneratedFile(path="deploy/preview.yaml", content="reserved")
