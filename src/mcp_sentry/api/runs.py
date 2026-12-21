import asyncio
import json
import logging
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from mcp_sentry.config.target_configs import TARGET_CONFIGS
from mcp_sentry.models.schemas import FuzzCase, RunRecord, RunRequest
from mcp_sentry.session import SessionOrchestrator

router = APIRouter(prefix="/runs", tags=["runs"])
logger = logging.getLogger(__name__)

MAX_STORED_RUNS = 50
RUNS: OrderedDict[str, RunRecord] = OrderedDict()
_RUN_QUEUES: dict[str, asyncio.Queue[FuzzCase | None]] = {}
_RUN_LOCK = asyncio.Lock()
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


def _store_run(record: RunRecord) -> None:
    """Insert a run record and evict the oldest finished runs beyond MAX_STORED_RUNS."""
    RUNS[record.run_id] = record
    while len(RUNS) > MAX_STORED_RUNS:
        oldest_finished = next(
            (rid for rid, rec in RUNS.items() if rec.status in {"completed", "failed"}),
            None,
        )
        if oldest_finished is None:
            break
        del RUNS[oldest_finished]
        _RUN_QUEUES.pop(oldest_finished, None)


async def _execute_run(run_id: str, target: str) -> None:
    record = RUNS[run_id]
    queue = _RUN_QUEUES.get(run_id)

    async def _on_case(case: FuzzCase) -> None:
        if queue is not None:
            await queue.put(case)

    try:
        record.status = "running"
        orchestrator = SessionOrchestrator()
        config = TARGET_CONFIGS[target]
        image = f"mcp-sentry/{target}:local"
        report = await orchestrator.run(config=config, image=image, on_case=_on_case)
        record.status = "completed"
        record.report = report
    except asyncio.CancelledError:
        record.status = "failed"
        record.error = "Run was cancelled."
        raise
    except Exception as exc:
        record.status = "failed"
        logger.exception("Run %s failed: %s", run_id, exc)
        if hasattr(exc, "exceptions"):
            sub_msgs = "; ".join(f"{type(e).__name__}: {e}" for e in exc.exceptions)
            record.error = f"{type(exc).__name__}: {sub_msgs}"
        else:
            record.error = f"{type(exc).__name__}: {exc}"
    finally:
        if queue is not None:
            await queue.put(None)
        if _RUN_LOCK.locked():
            _RUN_LOCK.release()


@router.post("", response_model=RunRecord, status_code=200)
async def create_run(req: RunRequest) -> RunRecord:
    if req.target not in TARGET_CONFIGS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown target '{req.target}'. Allowed targets: {list(TARGET_CONFIGS.keys())}",
        )

    if _RUN_LOCK.locked():
        raise HTTPException(
            status_code=409,
            detail="A fuzzing run is already in progress.",
        )

    await _RUN_LOCK.acquire()

    run_id = str(uuid.uuid4())
    record = RunRecord(run_id=run_id, status="pending")
    _RUN_QUEUES[run_id] = asyncio.Queue()
    _store_run(record)

    task = asyncio.create_task(_execute_run(run_id, req.target))
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)

    return record


@router.get("/{run_id}/stream")
async def stream_run(run_id: str) -> StreamingResponse:
    """Stream live fuzz cases as Server-Sent Events until the run completes."""
    record = RUNS.get(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found.")

    queue = _RUN_QUEUES.get(run_id)

    async def event_generator() -> AsyncIterator[str]:
        while True:
            if queue is None:
                break
            if record.status in {"completed", "failed"} and queue.empty():
                break
            item = await queue.get()
            if item is None:
                break
            payload = json.dumps({"type": "case", "case": item.model_dump()})
            yield f"data: {payload}\n\n"

        done_payload = json.dumps({"type": "done", "status": record.status})
        yield f"data: {done_payload}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{run_id}", response_model=RunRecord)
async def get_run(run_id: str) -> RunRecord:
    record = RUNS.get(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found.")
    return record


@router.get("", response_model=list[RunRecord])
async def list_runs() -> list[RunRecord]:
    return list(RUNS.values())
