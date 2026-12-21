import json
from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, patch

import docker
import httpx
import pytest

from mcp_sentry.api.app import app
from mcp_sentry.api.runs import _RUN_LOCK, _RUN_QUEUES, RUNS
from mcp_sentry.evaluation.verdict import Verdict
from mcp_sentry.models.schemas import (
    FuzzCase,
    ObserverReport,
    RunRecord,
    SessionReport,
    ToolCallResult,
)


def _docker_is_available() -> bool:
    try:
        client = docker.from_env()
        client.ping()
        return True
    except Exception:
        return False


@pytest.fixture(autouse=True)
def clean_runs_state() -> None:
    RUNS.clear()
    _RUN_QUEUES.clear()
    if _RUN_LOCK.locked():
        _RUN_LOCK.release()


def _parse_sse_events(lines: list[str]) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for line in lines:
        if line.startswith("data: "):
            events.append(json.loads(line[len("data: ") :]))
    return events


@pytest.mark.asyncio
async def test_stream_run_not_found_returns_404() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        res = await client.get("/runs/nonexistent-id/stream")
        assert res.status_code == 404


@pytest.mark.asyncio
async def test_get_target_details_returns_provenance() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        res = await client.get("/targets/details")
        assert res.status_code == 200
        by_name = {item["name"]: item for item in res.json()}
        assert by_name["healthy"]["provenance"] == "fixture"
        assert by_name["fragile"]["provenance"] == "fixture"
        assert by_name["leaky"]["provenance"] == "fixture"
        assert by_name["filesystem"]["provenance"] == "reference"


@pytest.mark.asyncio
async def test_sse_stream_emits_live_cases_and_done() -> None:
    case_one = FuzzCase(
        tool_name="get_order",
        arguments={"order_id": 1},
        result=ToolCallResult(success=True, content={"id": 1}, error=None, raw_exception_text=None),
    )
    case_two = FuzzCase(
        tool_name="parse_order_note",
        arguments={"note": "broken"},
        result=ToolCallResult(
            success=False,
            content=None,
            error="IndexError: list index out of range",
            raw_exception_text="Traceback ...",
        ),
    )
    mock_report = SessionReport(
        target_name="fragile",
        verdicts=[
            Verdict(fuzz_case=case_one, passed=True, reasons=["ok"], severity="info"),
            Verdict(
                fuzz_case=case_two,
                passed=False,
                reasons=["target crashed on input"],
                severity="critical",
            ),
        ],
        observer_report=ObserverReport(
            crashed=True,
            exit_code=1,
            timed_out=False,
            peak_memory_mb=15.0,
            peak_cpu_percent=4.0,
            stderr_tail="IndexError",
        ),
    )

    async def streaming_run(
        *args: object,
        on_case: Callable[[FuzzCase], Awaitable[None]] | None = None,
        **kwargs: object,
    ) -> SessionReport:
        if on_case is not None:
            await on_case(case_one)
            await on_case(case_two)
        return mock_report

    with patch("mcp_sentry.api.runs.SessionOrchestrator") as mock_orchestrator_cls:
        mock_instance = mock_orchestrator_cls.return_value
        mock_instance.run = AsyncMock(side_effect=streaming_run)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            start_res = await client.post("/runs", json={"target": "fragile"})
            assert start_res.status_code == 200
            run_id = start_res.json()["run_id"]

            raw_lines: list[str] = []
            async with client.stream("GET", f"/runs/{run_id}/stream") as stream_res:
                assert stream_res.status_code == 200
                assert "text/event-stream" in stream_res.headers["content-type"]
                async for line in stream_res.aiter_lines():
                    if line:
                        raw_lines.append(line)

            events = _parse_sse_events(raw_lines)
            case_events = [e for e in events if e.get("type") == "case"]
            done_events = [e for e in events if e.get("type") == "done"]

            assert len(case_events) == 2
            assert len(done_events) == 1
            assert done_events[0]["status"] == "completed"


@pytest.mark.asyncio
async def test_sse_stream_after_completion_closes_immediately() -> None:
    RUNS["done-run"] = RunRecord(run_id="done-run", status="completed")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        raw_lines: list[str] = []
        async with client.stream("GET", "/runs/done-run/stream") as stream_res:
            assert stream_res.status_code == 200
            async for line in stream_res.aiter_lines():
                if line:
                    raw_lines.append(line)

        events = _parse_sse_events(raw_lines)
        assert events == [{"type": "done", "status": "completed"}]


@pytest.mark.asyncio
@pytest.mark.skipif(not _docker_is_available(), reason="Docker daemon not running locally")
async def test_sse_stream_live_docker_fragile() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=60.0
    ) as client:
        start_res = await client.post("/runs", json={"target": "fragile"})
        assert start_res.status_code == 200
        run_id = start_res.json()["run_id"]

        raw_lines: list[str] = []
        async with client.stream("GET", f"/runs/{run_id}/stream") as stream_res:
            assert stream_res.status_code == 200
            async for line in stream_res.aiter_lines():
                if line:
                    raw_lines.append(line)

        events = _parse_sse_events(raw_lines)
        case_events = [e for e in events if e.get("type") == "case"]
        done_events = [e for e in events if e.get("type") == "done"]

        assert len(case_events) > 1
        assert len(done_events) == 1
        assert done_events[0]["status"] == "completed"
