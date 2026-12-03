import math
import shutil
import subprocess
import sys
from pathlib import Path

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))

from render_headphones_cg import build_scene


def aim_at(obj, target):
    obj.rotation_euler = (Vector(target) - obj.location).to_track_quat("-Z", "Y").to_euler()


def key_camera(camera, frame, location, target, lens):
    camera.location = location
    aim_at(camera, target)
    camera.data.lens = lens
    camera.keyframe_insert(data_path="location", frame=frame)
    camera.keyframe_insert(data_path="rotation_euler", frame=frame)
    camera.data.keyframe_insert(data_path="lens", frame=frame)


def add_neon_bar(name, location, color):
    material = bpy.data.materials.new(name)
    material.diffuse_color = (*color, 1)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    nodes.clear()
    emission = nodes.new("ShaderNodeEmission")
    emission.inputs["Color"].default_value = (*color, 1)
    emission.inputs["Strength"].default_value = 2.0
    output = nodes.new("ShaderNodeOutputMaterial")
    material.node_tree.links.new(emission.outputs["Emission"], output.inputs["Surface"])

    bpy.ops.mesh.primitive_cube_add(size=1, location=location)
    bar = bpy.context.object
    bar.name = name
    bar.dimensions = (0.045, 0.06, 3.2)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    bar.data.materials.append(material)
    return bar


def key_visibility(obj, visible_ranges, first_frame, last_frame):
    frames = {first_frame, last_frame}
    for start, end in visible_ranges:
        frames.update((start, end))
        if start > first_frame:
            frames.add(start - 1)
        if end < last_frame:
            frames.add(end + 1)
    for frame in sorted(frames):
        visible = any(start <= frame <= end for start, end in visible_ranges)
        obj.hide_render = not visible
        obj.keyframe_insert(data_path="hide_render", frame=frame)


def set_constant_visibility_curves(scene):
    action = scene.animation_data.action if scene.animation_data else None
    if action is None:
        return
    for curve in action.fcurves:
        if curve.data_path.endswith("hide_render"):
            for keyframe in curve.keyframe_points:
                keyframe.interpolation = "CONSTANT"


def prepare_campaign(output_path, frames, width, height):
    build_scene(output_path, render_still=False)
    scene = bpy.context.scene
    camera = scene.camera
    camera.data.dof.use_dof = False

    product = bpy.data.objects.new("Animated headphones", None)
    bpy.context.collection.objects.link(product)
    stationary_set = {
        "Seamless midnight slate stage",
        "Low machined slate display plinth",
        "Fine titanium rim on display plinth",
    }
    for obj in list(bpy.data.objects):
        if obj is product or obj.name in stationary_set:
            continue
        if obj.type not in {"MESH", "CURVE"}:
            continue
        world_matrix = obj.matrix_world.copy()
        obj.parent = product
        obj.matrix_world = world_matrix

    poses = (
        (1, (-2.0, -3.8, 1.05), (-0.94, 0.0, 0.30), 90),
        (149, (-1.45, -3.3, 0.75), (-0.93, 0.0, 0.34), 85),
        (151, (3.3, -7.6, 2.65), (0.0, 0.0, 0.65), 58),
        (285, (2.3, -7.8, 2.30), (0.0, 0.0, 0.70), 58),
        (419, (3.1, -7.5, 2.55), (0.0, 0.0, 0.68), 58),
        (421, (-3.6, -6.6, 1.1), (0.0, 0.0, 0.55), 62),
        (555, (-2.8, -7.1, 1.5), (0.0, 0.0, 0.62), 62),
        (689, (-3.8, -6.4, 1.0), (0.0, 0.0, 0.55), 62),
        (691, (0.0, -8.2, 2.4), (0.0, 0.0, 0.65), 56),
        (795, (0.5, -8.4, 2.1), (0.0, 0.0, 0.68), 56),
        (900, (0.0, -8.2, 2.4), (0.0, 0.0, 0.65), 56),
    )
    for frame, location, target, lens in poses:
        key_camera(camera, frame, location, target, lens)

    for frame, angle in ((1, -0.08), (149, 0.08), (151, -0.12), (419, 0.12),
                         (421, -0.2), (689, 0.2), (691, -0.08), (900, 0.08)):
        product.rotation_euler.z = angle
        product.keyframe_insert(data_path="rotation_euler", frame=frame)

    city_bars = [
        add_neon_bar("Neon city reflection left", (-2.7, 2.0, 1.35), (0.04, 0.34, 1.0)),
        add_neon_bar("Neon city reflection right", (2.6, 2.2, 1.55), (1.0, 0.08, 0.20)),
        add_neon_bar("Distant blue city light", (-4.2, 3.5, 1.25), (0.10, 0.18, 0.82)),
        add_neon_bar("Distant amber city light", (4.1, 3.0, 1.45), (1.0, 0.40, 0.08)),
    ]
    for bar in city_bars:
        key_visibility(bar, ((421, 689),), 1, frames)
    station_lights = [
        add_neon_bar("Subway platform light left", (-3.3, 2.6, 1.45), (0.78, 0.56, 0.32)),
        add_neon_bar("Subway platform light center-left", (-1.9, 3.0, 1.55), (0.54, 0.70, 1.0)),
        add_neon_bar("Subway platform light center-right", (1.9, 3.0, 1.55), (0.54, 0.70, 1.0)),
        add_neon_bar("Subway platform light right", (3.3, 2.6, 1.45), (0.78, 0.56, 0.32)),
    ]
    for light in station_lights:
        key_visibility(light, ((151, 419),), 1, frames)

    scene.frame_start = 1
    scene.frame_end = frames
    scene.render.fps = 30
    scene.render.fps_base = 1.0
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.eevee.taa_render_samples = 48
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    frame_directory = output_path.parent / f"{output_path.stem}_frames"
    frame_directory.mkdir(parents=True, exist_ok=True)
    scene.render.filepath = str(frame_directory / "frame_")
    scene.render.use_file_extension = True
    scene.frame_set(1)
    set_constant_visibility_curves(scene)
    bpy.ops.wm.save_as_mainfile(filepath=str(output_path.with_suffix(".blend")))
    bpy.ops.render.render(animation=True)
    frame_paths = [frame_directory / f"frame_{frame:04d}.png" for frame in range(1, frames + 1)]
    missing_frames = [path for path in frame_paths if not path.is_file() or path.stat().st_size == 0]
    if missing_frames:
        raise RuntimeError(f"Blender failed to render {len(missing_frames)} frame(s).")
    ffmpeg = options_ffmpeg()
    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing video: {output_path}")
    print("BLENDER_CG_ENCODING_STARTED", flush=True)
    result = subprocess.run(
        [
            str(ffmpeg),
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-framerate",
            "30",
            "-start_number",
            "1",
            "-i",
            str(frame_directory / "frame_%04d.png"),
            "-frames:v",
            str(frames),
            "-c:v",
            "libx264",
            "-crf",
            "18",
            "-preset",
            "medium",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(output_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"FFmpeg failed to encode the Blender frames: {detail[-3000:]}")
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError("FFmpeg completed without producing the campaign video.")
    print("BLENDER_CG_ENCODING_COMPLETED", flush=True)
    shutil.rmtree(frame_directory)


def options_ffmpeg():
    if "--ffmpeg" in cli_options:
        value = Path(cli_options["--ffmpeg"]).expanduser().resolve()
        if not value.is_file():
            raise FileNotFoundError(f"FFmpeg executable does not exist: {value}")
        return value
    available = shutil.which("ffmpeg")
    if available is None:
        raise FileNotFoundError(
            "FFmpeg was not found. Pass its path using --ffmpeg <ffmpeg.exe>."
        )
    return Path(available)


if __name__ == "__main__":
    arguments = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    if not arguments:
        raise SystemExit(
            "Usage: blender --background --python render_headphones_cg_campaign.py -- "
            "<output.mp4> [--frames 900] [--width 1920] [--height 1080]"
        )
    output = Path(arguments[0]).expanduser().resolve()
    options = dict(zip(arguments[1::2], arguments[2::2]))
    cli_options = options
    prepare_campaign(
        output,
        frames=int(options.get("--frames", "900")),
        width=int(options.get("--width", "1920")),
        height=int(options.get("--height", "1080")),
    )
