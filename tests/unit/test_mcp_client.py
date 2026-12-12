import pytest

from mcp_sentry.client import MCPClient, MCPConnectionError


@pytest.mark.anyio
async def test_discovers_healthy_server_tools() -> None:
    client = MCPClient(
        "uv",
        ["run", "python", "-m", "mcp_sentry.targets.healthy_server"],
    )

    async with client:
        tools = await client.discover_tools()

    assert {tool.name for tool in tools} == {
        "get_order",
        "list_orders",
        "update_order_status",
    }
    assert all(tool.input_schema for tool in tools)


@pytest.mark.anyio
async def test_connect_reports_missing_command() -> None:
    client = MCPClient("mcp-sentry-command-that-does-not-exist", [])

    with pytest.raises(MCPConnectionError, match="Could not start MCP server"):
        await client.connect()


@pytest.mark.anyio
async def test_discovery_requires_a_connection() -> None:
    client = MCPClient()

    with pytest.raises(MCPConnectionError, match="Connect to an MCP server"):
        await client.discover_tools()


@pytest.mark.anyio
async def test_call_tool_handles_empty_error_content() -> None:
    client = MCPClient()
    client._initialized = True

    class DummySession:
        async def call_tool(self, name: str, arguments: dict):
            class DummyResult:
                isError = True
                content = []

            return DummyResult()

    client.session = DummySession()
    result = await client.call_tool("test_tool", {})
    assert result.success is False
    assert result.error == "Tool execution failed with empty error content."


@pytest.mark.anyio
async def test_call_tool_handles_non_text_content() -> None:
    client = MCPClient()
    client._initialized = True

    class DummySession:
        async def call_tool(self, name: str, arguments: dict):
            class NonTextItem:
                data = "binary-blob"

                def __str__(self):
                    return "custom-binary-representation"

            class DummyResult:
                isError = True
                content = [NonTextItem()]

            return DummyResult()

    client.session = DummySession()
    result = await client.call_tool("test_tool", {})
    assert result.success is False
    assert result.error == "custom-binary-representation"


@pytest.mark.anyio
async def test_discovery_times_out_on_frozen_server(monkeypatch: pytest.MonkeyPatch) -> None:
    client = MCPClient()
    client._initialized = True

    class HangingSession:
        async def list_tools(self):
            import asyncio

            await asyncio.sleep(10)

    client.session = HangingSession()

    # Test with a short timeout to run fast
    import mcp_sentry.client.mcp_client as mcp_mod

    original_wait_for = mcp_mod.asyncio.wait_for

    async def fast_wait_for(coro, timeout):
        return await original_wait_for(coro, timeout=0.1)

    monkeypatch.setattr(mcp_mod.asyncio, "wait_for", fast_wait_for)

    err_msg = "Timed out while initializing or discovering tools"
    with pytest.raises(MCPConnectionError, match=err_msg):
        await client.discover_tools()


def test_build_safe_env_strips_host_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp_sentry.client.mcp_client import _build_safe_env

    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "super-secret-value")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/tmp/sa.json")
    env = _build_safe_env({"PYTHONPATH": "/app/src"})

    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert "GOOGLE_APPLICATION_CREDENTIALS" not in env
    assert env["PYTHONPATH"] == "/app/src"
    assert env["PYTHONUNBUFFERED"] == "1"


@pytest.mark.anyio
async def test_call_tool_times_out_on_hanging_tool() -> None:
    import asyncio

    client = MCPClient(call_timeout_s=0.05)
    client._initialized = True

    class HangingToolSession:
        async def call_tool(self, name: str, arguments: dict):
            await asyncio.sleep(5)

    client.session = HangingToolSession()

    with pytest.raises(MCPConnectionError, match="Timed out calling tool 'slow_tool'"):
        await client.call_tool("slow_tool", {})
    assert client.session is None
