import docker
import pytest

from mcp_sentry.config.target_configs import TARGET_CONFIGS
from mcp_sentry.session import SessionOrchestrator


def _docker_and_filesystem_image_available() -> bool:
    try:
        client = docker.from_env()
        client.ping()
        client.images.get("mcp-sentry/filesystem:local")
        return True
    except Exception:
        return False


@pytest.mark.asyncio
@pytest.mark.skipif(
    not _docker_and_filesystem_image_available(),
    reason="Docker daemon or mcp-sentry/filesystem:local image not available locally",
)
async def test_session_orchestrator_validates_real_filesystem_server() -> None:
    orchestrator = SessionOrchestrator()
    config = TARGET_CONFIGS["filesystem"]
    image = "mcp-sentry/filesystem:local"

    report = await orchestrator.run(config=config, image=image, timeout_s=60.0)

    assert report.target_name == "filesystem"
    assert len(report.verdicts) > 0
    assert report.observer_report is not None
    assert report.observer_report.crashed is False
    assert report.observer_report.timed_out is False
