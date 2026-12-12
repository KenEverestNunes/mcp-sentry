import asyncio
import atexit
from dataclasses import dataclass, field
from typing import Protocol, cast

import docker
from docker.errors import APIError, ImageNotFound, NotFound
from docker.models.containers import Container


class StdioSocket(Protocol):
    """Minimal socket protocol for attached container stdio transport."""

    def recv(self, bufsize: int, /) -> bytes: ...
    def sendall(self, data: bytes, /) -> None: ...
    def close(self) -> None: ...


_ACTIVE_CONTAINERS: set[Container] = set()


def _cleanup_lingering_containers() -> None:
    """Best-effort cleanup handler on process termination."""
    for container in list(_ACTIVE_CONTAINERS):
        try:
            container.remove(v=True, force=True)
        except Exception:
            pass
    _ACTIVE_CONTAINERS.clear()


atexit.register(_cleanup_lingering_containers)


class SandboxStartError(Exception):
    """Raised when a sandboxed container fails to start."""


@dataclass
class ContainerHandle:
    container: Container
    socket: StdioSocket
    watchdog: asyncio.Task[None] | None = field(default=None, repr=False)


class DockerSandbox:
    def __init__(self, client: docker.DockerClient | None = None) -> None:
        self._client = client

    @property
    def client(self) -> docker.DockerClient:
        if self._client is None:
            self._client = docker.from_env()
        return self._client

    async def start(self, image: str, timeout_s: float = 15.0) -> ContainerHandle:
        try:
            container = await asyncio.to_thread(
                self.client.containers.run,
                image,
                detach=True,
                stdin_open=True,
                tty=False,
                mem_limit="256m",
                nano_cpus=500_000_000,
                pids_limit=64,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                network_disabled=True,
                auto_remove=False,
                labels={"managed-by": "mcp-sentry"},
            )
            _ACTIVE_CONTAINERS.add(container)
        except (APIError, ImageNotFound) as exc:
            raise SandboxStartError(
                f"Failed to start container for image {image!r}: {exc}"
            ) from exc

        socket = await asyncio.to_thread(
            container.attach_socket,
            params={"stdin": 1, "stdout": 1, "stream": 1},
        )

        raw_socket = cast(StdioSocket, getattr(socket, "_sock", socket))
        handle = ContainerHandle(container=container, socket=raw_socket)
        handle.watchdog = asyncio.create_task(self._kill_after_timeout(handle, timeout=timeout_s))
        return handle

    async def _kill_after_timeout(self, handle: ContainerHandle, timeout: float) -> None:
        await asyncio.sleep(timeout)
        try:
            await asyncio.to_thread(handle.container.kill)
        except (NotFound, APIError):
            pass  # already stopped normally, nothing to kill

    async def stop(self, handle: ContainerHandle) -> None:
        if handle.watchdog:
            handle.watchdog.cancel()

        # Close attached socket if present
        if hasattr(handle.socket, "close"):
            try:
                handle.socket.close()
            except Exception:
                pass

        try:
            await asyncio.to_thread(handle.container.stop, timeout=1)
        except (NotFound, APIError):
            pass

        try:
            await asyncio.to_thread(handle.container.remove, v=True, force=True)
        except (NotFound, APIError):
            pass
        finally:
            _ACTIVE_CONTAINERS.discard(handle.container)


def is_docker_available() -> bool:
    """Check if the Docker daemon is reachable locally."""
    try:
        docker.from_env().ping()
        return True
    except Exception:
        return False
