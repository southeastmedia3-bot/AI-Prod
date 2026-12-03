import pytest

from ai_production_pipeline_studio.config import AppSettings
from ai_production_pipeline_studio.integrations.comfyui import (
    ComfyUIClient,
    ComfyUIUnavailableError,
)


def test_local_comfyui_health_check() -> None:
    settings = AppSettings()
    try:
        health = ComfyUIClient(
            settings.comfyui_base_url,
            settings.connection_timeout_seconds,
        ).health_check()
    except ComfyUIUnavailableError as exc:
        pytest.skip(f"Local ComfyUI is not ready: {exc}")

    assert health.connected
