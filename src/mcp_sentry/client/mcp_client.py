import asyncio
import os
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError

from mcp_sentry.models.schemas import ToolCallResult, ToolSchema
from mcp_sentry.sandbox.docker_runner import ContainerHandle
from mcp_sentry.sandbox.docker_transport import docker_socket_client

DEFAULT_CALL_TIMEOUT_S = 10.0

SAFE_SUBPROCESS_ENV_KEYS = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "COMSPEC",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "APPDATA",
    "VIRTUAL_ENV",
    "UV_CACHE_DIR",
    "UV_PYTHON_INSTALL_DIR",
)


def _build_safe_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a minimal allowlisted subprocess environment without leaking host secrets."""
    safe_env = {key: os.environ[key] for key in SAFE_SUBPROCESS_ENV_KEYS if key in os.environ}
    if extra_env is not None:
        safe_env.update(extra_env)
    safe_env["PYTHONUNBUFFERED"] = "1"
    return safe_env


class MCPConnectionError(RuntimeError):
    """Raised when an MCP server cannot be started or initialized."""


class MCPClient:
    def __init__(
        self,
        command: str | None = None,
        args: list[str] | None = None,
        call_timeout_s: float = DEFAULT_CALL_TIMEOUT_S,
    ) -> None:
        self._command = command
        self._args = args
        self._call_timeout_s = call_timeout_s
        self._stack = AsyncExitStack()
        self.session: ClientSession | None = None
        self._initialized = False

    async def connect_to_container(self, handle: ContainerHandle) -> None:
        if self.session is not None:
            return
        self._stack = AsyncExitStack()
        try:
            read_stream, write_stream = await self._stack.enter_async_context(
                docker_socket_client(handle)
            )
            self.session = await self._stack.enter_async_context(
                ClientSession(read_stream, write_stream)
            )
        except OSError as exc:
            await self.close()
            raise MCPConnectionError("Could not connect to the sandboxed container.") from exc

    async def connect(
        self,
        command: str | None = None,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str | Path | None = None,
    ) -> None:
        if self.session is not None:
            return

        command = command or self._command
        args = args if args is not None else self._args
        if command is None or args is None:
            raise MCPConnectionError("A server command and argument list are required.")

        self._command = command
        self._args = args
        self._stack = AsyncExitStack()

        merged_env = _build_safe_env(env)

        server_params = StdioServerParameters(
            command=command,
            args=args,
            env=merged_env,
            cwd=cwd,
        )
        try:
            read_stream, write_stream = await self._stack.enter_async_context(
                stdio_client(server_params)
            )
            self.session = await self._stack.enter_async_context(
                ClientSession(read_stream, write_stream)
            )
        except Exception as exc:
            await self.close()
            raise MCPConnectionError(
                f"Could not start MCP server with command {command!r}."
            ) from exc

    async def discover_tools(self) -> list[ToolSchema]:
        if self.session is None:
            raise MCPConnectionError("Connect to an MCP server before discovering tools.")

        try:
            if not self._initialized:
                await asyncio.wait_for(self.session.initialize(), timeout=25)
                self._initialized = True
            result = await asyncio.wait_for(self.session.list_tools(), timeout=20)
        except TimeoutError as exc:
            await self.close()
            raise MCPConnectionError("Timed out while initializing or discovering tools.") from exc
        except Exception as exc:
            await self.close()
            raise MCPConnectionError(
                "The MCP server exited during initialization or discovery."
            ) from exc

        return [
            ToolSchema(
                name=tool.name,
                description=tool.description,
                input_schema=tool.inputSchema,
            )
            for tool in result.tools
        ]

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        timeout_s: float | None = None,
    ) -> ToolCallResult:
        if self.session is None:
            raise MCPConnectionError("Connect to an MCP server before calling tools.")

        effective_timeout = self._call_timeout_s if timeout_s is None else timeout_s

        try:
            if not self._initialized:
                await asyncio.wait_for(self.session.initialize(), timeout=5)
                self._initialized = True
        except TimeoutError as exc:
            await self.close()
            raise MCPConnectionError("Timed out while initializing the MCP server.") from exc
        except Exception as exc:
            await self.close()
            raise MCPConnectionError("The MCP server exited during tool execution.") from exc

        try:
            result = await asyncio.wait_for(
                self.session.call_tool(name, arguments),
                timeout=effective_timeout,
            )
        except McpError as exc:
            return ToolCallResult(
                success=False,
                content=None,
                error=str(exc),
                raw_exception_text=str(exc),
            )
        except TimeoutError as exc:
            await self.close()
            raise MCPConnectionError(
                f"Timed out calling tool '{name}' after {effective_timeout:g}s."
            ) from exc
        except Exception as exc:
            await self.close()
            raise MCPConnectionError("The MCP server exited during tool execution.") from exc

        if result.isError:
            error_msg = ""
            if result.content:
                text_parts = [
                    item.text if hasattr(item, "text") else str(item) for item in result.content
                ]
                error_msg = "\n".join(text_parts)
            else:
                error_msg = "Tool execution failed with empty error content."

            return ToolCallResult(
                success=False,
                content=result.content,
                error=error_msg,
                raw_exception_text=error_msg,
            )
        else:
            return ToolCallResult(
                success=True,
                content=result.content,
                error=None,
                raw_exception_text=None,
            )

    async def close(self) -> None:
        await self._stack.aclose()
        self._stack = AsyncExitStack()
        self.session = None
        self._initialized = False

    async def __aenter__(self) -> "MCPClient":
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        await self.close()
