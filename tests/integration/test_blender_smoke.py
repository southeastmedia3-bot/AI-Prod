import struct
import subprocess

import pytest

from ai_production_pipeline_studio.integrations.blender import (
    create_starter_scene,
    find_blender,
)

pytestmark = pytest.mark.skipif(find_blender() is None, reason="Blender is not installed")


def test_blender_renders_a_valid_still_image(tmp_path) -> None:
    executable = find_blender()
    assert executable is not None
    output_path = tmp_path / "smoke.png"
    script = (
        "import bpy\n"
        "scene = bpy.context.scene\n"
        "scene.render.engine = 'BLENDER_WORKBENCH'\n"
        "scene.render.resolution_x = 64\n"
        "scene.render.resolution_y = 64\n"
        "scene.render.resolution_percentage = 100\n"
        "scene.render.image_settings.file_format = 'PNG'\n"
        f"scene.render.filepath = {str(output_path)!r}\n"
        "bpy.ops.render.render(write_still=True)\n"
    )
    result = subprocess.run(
        [
            str(executable),
            "--background",
            "--factory-startup",
            "--python-expr",
            script,
        ],
        capture_output=True,
        check=False,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    image = output_path.read_bytes()
    assert image[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", image[16:24]) == (64, 64)


def test_blender_creates_and_reopens_a_verified_starter_scene(tmp_path) -> None:
    executable = find_blender()
    assert executable is not None

    result = create_starter_scene(
        executable,
        tmp_path / "output",
        "test-task",
        "Disposable shot",
    )

    assert result.artifact.is_file()
    assert result.artifact.stat().st_size > 12
    assert "BLENDER_STUDIO_SCENE_SAVED" in result.log
    assert "BLENDER_STUDIO_SCENE_VERIFIED" in result.log
