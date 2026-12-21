from unittest.mock import AsyncMock

import pytest

from mcp_sentry.config.target_configs import TARGET_CONFIGS
from mcp_sentry.fuzzing.engine import FuzzEngine
from mcp_sentry.models.schemas import FuzzCase, ToolCallResult, ToolSchema


@pytest.mark.asyncio
async def test_fuzz_engine_invokes_on_case_for_each_case() -> None:
    client = AsyncMock()
    client.discover_tools = AsyncMock(
        return_value=[
            ToolSchema(
                name="ping",
                description="Ping tool",
                input_schema={"type": "object", "properties": {"msg": {"type": "string"}}},
            )
        ]
    )
    client.call_tool = AsyncMock(
        return_value=ToolCallResult(
            success=True,
            content="pong",
            error=None,
            raw_exception_text=None,
        )
    )

    streamed: list[FuzzCase] = []

    async def capture(case: FuzzCase) -> None:
        streamed.append(case)

    engine = FuzzEngine()
    all_cases = await engine.run(client, TARGET_CONFIGS["healthy"], on_case=capture)

    assert len(all_cases) > 0
    assert len(streamed) == len(all_cases)
    assert streamed == all_cases
