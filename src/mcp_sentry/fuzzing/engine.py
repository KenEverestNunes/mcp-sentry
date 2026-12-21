from collections.abc import Awaitable, Callable

from mcp_sentry.fuzzing.generators import DEFAULT_VALUES, resolve_schema_type
from mcp_sentry.fuzzing.payloads import MALICIOUS_PAYLOADS

from ..client import MCPClient, MCPConnectionError
from ..config import TargetConfig
from ..models import FuzzCase, ToolCallResult
from .generators import generate_edge_cases


class FuzzEngine:
    async def run(
        self,
        client: MCPClient,
        config: TargetConfig,
        on_case: Callable[[FuzzCase], Awaitable[None]] | None = None,
    ) -> list[FuzzCase]:
        fuzz_cases: list[FuzzCase] = []
        tools = await client.discover_tools()

        for tool in tools:
            cases = generate_edge_cases(
                tool.input_schema,
                default_overrides=config.default_overrides,
            )
            properties = tool.input_schema.get("properties", {})

            baseline = {}
            for prop_name, prop_schema in properties.items():
                if config.default_overrides and prop_name in config.default_overrides:
                    baseline[prop_name] = config.default_overrides[prop_name]
                else:
                    prop_type = resolve_schema_type(prop_schema)
                    baseline[prop_name] = DEFAULT_VALUES.get(prop_type) if prop_type else None

            for prop_name, prop_schema in properties.items():
                if resolve_schema_type(prop_schema) == "string":
                    for category, payloads in MALICIOUS_PAYLOADS.items():
                        for payload in payloads:
                            case = baseline.copy()
                            case[prop_name] = payload
                            cases.append(case)

            if not cases:
                cases = [{}]

            for case_args in cases:
                try:
                    result = await client.call_tool(tool.name, case_args)
                except MCPConnectionError as exc:
                    result = ToolCallResult(
                        success=False,
                        content=None,
                        error=f"Target connection closed during call_tool: {exc}",
                        raw_exception_text=str(exc),
                    )
                fuzz_case = FuzzCase(tool_name=tool.name, arguments=case_args, result=result)
                fuzz_cases.append(fuzz_case)
                if on_case is not None:
                    await on_case(fuzz_case)

        return fuzz_cases
