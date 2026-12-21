import asyncio
import os
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from mcp_sentry.client import MCPClient
from mcp_sentry.config.target_configs import TargetConfig
from mcp_sentry.evaluation import EvaluationEngine, _compile_patterns
from mcp_sentry.evaluation.verdict import Verdict
from mcp_sentry.fuzzing.engine import FuzzEngine
from mcp_sentry.models.schemas import FuzzCase, ObserverReport, SessionReport
from mcp_sentry.sandbox.docker_runner import DockerSandbox, is_docker_available
from mcp_sentry.sandbox.observer import Observer

_TRANSPORT_FAILURE_MARKERS = (
    "Target connection closed",
    "exited during",
    "Timed out calling tool",
    "Timed out while initializing",
)


def _resolve_subprocess_target(
    config: TargetConfig,
) -> tuple[str, list[str], dict[str, str] | None]:
    """Resolve command, args, and minimal env without inheriting arbitrary host secrets."""
    if config.command == "uv" and "python" in config.args:
        py_idx = config.args.index("python")
        py_args = config.args[py_idx + 1 :]
        src_dir = str(Path(__file__).resolve().parent.parent)
        existing_pythonpath = os.environ.get("PYTHONPATH", "")
        pythonpath = f"{src_dir}:{existing_pythonpath}" if existing_pythonpath else src_dir
        return (
            sys.executable,
            ["-u", *py_args],
            {"PYTHONPATH": pythonpath, "PYTHONUNBUFFERED": "1"},
        )
    return config.command, list(config.args), None


def _is_culprit_case(case: FuzzCase) -> bool:
    """Return True if this fuzz case experienced a transport/timeout failure."""
    if case.result.success:
        return False
    blob = f"{case.result.error or ''} {case.result.raw_exception_text or ''}"
    return any(marker in blob for marker in _TRANSPORT_FAILURE_MARKERS)


class SessionOrchestrator:
    """
    Coordinates sandbox lifecycle, client connection, fuzzing execution,
    out-of-band observer metrics, and evaluation verdict scoring.
    """

    def __init__(self, sandbox: DockerSandbox | None = None) -> None:
        self.sandbox = sandbox
        self.evaluator = EvaluationEngine()
        self.fuzzer = FuzzEngine()

    def _evaluate_cases(
        self,
        fuzz_cases: list[FuzzCase],
        observer_report: ObserverReport,
        config: TargetConfig,
    ) -> list[Verdict]:
        compiled_patterns = _compile_patterns(config.leak_patterns)
        has_session_fault = observer_report.crashed or observer_report.timed_out
        if not has_session_fault:
            return [
                self.evaluator.evaluate(case, observer_report, compiled_patterns)
                for case in fuzz_cases
            ]

        clean_observer = observer_report.model_copy(update={"crashed": False, "timed_out": False})
        culprit_indices = {i for i, case in enumerate(fuzz_cases) if _is_culprit_case(case)}
        if not culprit_indices:
            failed_indices = [i for i, case in enumerate(fuzz_cases) if not case.result.success]
            if failed_indices:
                culprit_indices = {failed_indices[-1]}
            elif fuzz_cases:
                culprit_indices = {len(fuzz_cases) - 1}

        return [
            self.evaluator.evaluate(
                case,
                observer_report if idx in culprit_indices else clean_observer,
                compiled_patterns,
            )
            for idx, case in enumerate(fuzz_cases)
        ]

    async def run(
        self,
        config: TargetConfig,
        image: str,
        timeout_s: float = 60.0,
        on_case: Callable[[FuzzCase], Awaitable[None]] | None = None,
    ) -> SessionReport:
        if not is_docker_available():
            client = MCPClient()
            fuzz_cases: list[FuzzCase] = []
            timed_out = False
            stderr_tail = ""
            try:
                command, args, extra_env = _resolve_subprocess_target(config)
                await client.connect(command, args, env=extra_env)
                fuzz_cases = await asyncio.wait_for(
                    self.fuzzer.run(client, config, on_case=on_case),
                    timeout=timeout_s,
                )
            except TimeoutError:
                timed_out = True
                stderr_tail = f"Serverless subprocess fuzzing exceeded {timeout_s:g}s timeout."
            finally:
                try:
                    await client.close()
                except Exception:
                    pass

            observer_report = ObserverReport(
                crashed=False,
                exit_code=None if timed_out else 0,
                timed_out=timed_out,
                peak_memory_mb=0.0,
                peak_cpu_percent=0.0,
                stderr_tail=stderr_tail,
            )
            verdicts = self._evaluate_cases(fuzz_cases, observer_report, config)
            return SessionReport(
                target_name=config.name,
                verdicts=verdicts,
                observer_report=observer_report,
            )

        sandbox = self.sandbox or DockerSandbox()
        handle = await sandbox.start(image, timeout_s=timeout_s)
        client = MCPClient()
        stop_event = asyncio.Event()
        observer = Observer()
        observer_task = asyncio.create_task(
            observer.watch(handle, timeout_s=timeout_s, stop_event=stop_event)
        )

        try:
            await client.connect_to_container(handle)
            fuzz_cases = await self.fuzzer.run(client, config, on_case=on_case)
            stop_event.set()
            observer_report = await observer_task

            verdicts = self._evaluate_cases(fuzz_cases, observer_report, config)

            return SessionReport(
                target_name=config.name,
                verdicts=verdicts,
                observer_report=observer_report,
            )
        finally:
            stop_event.set()
            try:
                await client.close()
            except Exception:
                pass
            await sandbox.stop(handle)
