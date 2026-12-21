from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass
class TargetConfig:
    name: str
    command: str
    args: list[str]
    leak_patterns: list[str]
    default_overrides: dict[str, Any] = field(default_factory=dict)
    provenance: Literal["fixture", "reference"] = "fixture"
    description: str = ""


TARGET_CONFIGS = {
    "healthy": TargetConfig(
        name="healthy",
        command="uv",
        args=["run", "python", "-m", "mcp_sentry.targets.healthy_server"],
        leak_patterns=[],
        provenance="fixture",
        description="Intentionally well-behaved test fixture (clean -32602 rejection baseline)",
    ),
    "fragile": TargetConfig(
        name="fragile",
        command="uv",
        args=["run", "python", "-m", "mcp_sentry.targets.fragile_server"],
        leak_patterns=[],
        provenance="fixture",
        description=(
            "Intentionally vulnerable test fixture (unhandled KeyError and IndexError crashes)"
        ),
    ),
    "leaky": TargetConfig(
        name="leaky",
        command="uv",
        args=["run", "python", "-m", "mcp_sentry.targets.leaky_server"],
        leak_patterns=[
            r"DB_CONNECTION_STRING",
            r"/home/\w+",
            r"AKIA[0-9A-Z]{16}",
        ],
        provenance="fixture",
        description=(
            "Intentionally vulnerable test fixture (secret and path disclosure under verbose mode)"
        ),
    ),
    "filesystem": TargetConfig(
        name="filesystem",
        command="mcp-server-filesystem",
        args=["/data"],
        leak_patterns=[],
        default_overrides={
            "path": "/data/readme.txt",
            "source": "/data/readme.txt",
            "destination": "/data/copy_target.txt",
            "paths": ["/data/readme.txt"],
        },
        provenance="reference",
        description=(
            "Unmodified third-party reference server (@modelcontextprotocol/server-filesystem)"
        ),
    ),
}
