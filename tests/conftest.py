import pytest


@pytest.fixture(autouse=True)
def no_real_gpu(monkeypatch):
    """Tests must not depend on how warm this computer's graphics card is."""
    monkeypatch.setattr(
        "ai_production_pipeline_studio.gpu.read_gpu_temperature", lambda: None
    )
    monkeypatch.setattr(
        "ai_production_pipeline_studio.gpu.read_gpu_heat_slowdown", lambda: None
    )
