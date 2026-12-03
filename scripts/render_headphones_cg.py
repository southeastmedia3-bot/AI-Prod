import math
import sys
from pathlib import Path

import bpy
from mathutils import Vector


def material(name, color, metallic=0.0, roughness=0.4):
    value = bpy.data.materials.new(name)
    value.diffuse_color = (*color, 1)
    value.use_nodes = True
    shader = value.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = (*color, 1)
    shader.inputs["Metallic"].default_value = metallic
    shader.inputs["Roughness"].default_value = roughness
    return value


def assign(obj, value):
    obj.data.materials.append(value)
    return obj


def bevel(obj, width=0.04, segments=4):
    modifier = obj.modifiers.new("Soft machined edges", "BEVEL")
    modifier.width = width
    modifier.segments = segments
    obj.modifiers.new("Weighted corner normals", "WEIGHTED_NORMAL")
    return obj


def cylinder(name, location, radius, depth, value, rotation=(math.pi / 2, 0, 0)):
    bpy.ops.mesh.primitive_cylinder_add(
        vertices=96,
        radius=radius,
        depth=depth,
        location=location,
        rotation=rotation,
    )
    obj = bpy.context.object
    obj.name = name
    assign(obj, value)
    for face in obj.data.polygons:
        face.use_smooth = len(face.vertices) == 4
    bevel(obj, 0.035, 5)
    return obj


def torus(name, location, major_radius, minor_radius, value):
    bpy.ops.mesh.primitive_torus_add(
        major_segments=96,
        minor_segments=16,
        location=location,
        major_radius=major_radius,
        minor_radius=minor_radius,
        rotation=(math.pi / 2, 0, 0),
    )
    obj = bpy.context.object
    obj.name = name
    assign(obj, value)
    for face in obj.data.polygons:
        face.use_smooth = True
    return obj


def curve(name, points, radius, value):
    data = bpy.data.curves.new(name, "CURVE")
    data.dimensions = "3D"
    data.resolution_u = 24
    data.bevel_depth = radius
    data.bevel_resolution = 5
    spline = data.splines.new("POLY")
    spline.points.add(len(points) - 1)
    for point, coordinate in zip(spline.points, points):
        point.co = (*coordinate, 1)
    obj = bpy.data.objects.new(name, data)
    bpy.context.collection.objects.link(obj)
    assign(obj, value)
    return obj


def point_camera(camera, target):
    camera.rotation_euler = (Vector(target) - camera.location).to_track_quat("-Z", "Y").to_euler()


def area_light(name, location, target, color, power, size):
    data = bpy.data.lights.new(name, "AREA")
    data.energy = power
    data.shape = "DISK"
    data.size = size
    data.color = color
    obj = bpy.data.objects.new(name, data)
    bpy.context.collection.objects.link(obj)
    obj.location = location
    point_camera(obj, target)
    return obj


def build_scene(output_path, *, render_still=True):
    output_path.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    for datablocks in (bpy.data.materials, bpy.data.curves, bpy.data.meshes, bpy.data.cameras, bpy.data.lights):
        for datablock in list(datablocks):
            if datablock.users == 0:
                datablocks.remove(datablock)

    graphite = material("Satin graphite polymer", (0.018, 0.026, 0.035), 0.28, 0.24)
    cushion = material("Soft black acoustic leather", (0.009, 0.012, 0.016), 0.02, 0.68)
    titanium = material("Brushed titanium", (0.34, 0.39, 0.42), 0.82, 0.24)
    accent = material("Dark titanium trim", (0.075, 0.095, 0.11), 0.72, 0.28)
    slate = material("Midnight slate", (0.012, 0.02, 0.032), 0.18, 0.38)
    pedestal_material = material("Machined slate display plinth", (0.028, 0.04, 0.054), 0.32, 0.3)

    outer_points = []
    inner_points = []
    for index in range(65):
        angle = math.pi * index / 64
        outer_points.append((1.0 * math.cos(angle), 0.0, 0.22 + 1.48 * math.sin(angle)))
        inner_points.append((0.88 * math.cos(angle), 0.0, 0.23 + 1.35 * math.sin(angle)))
    curve("Continuous sprung headband", outer_points, 0.115, graphite)
    curve("Cushioned inner headband", inner_points, 0.065, cushion)
    curve(
        "Precision titanium headband inlay",
        [(1.0 * math.cos(math.pi * index / 64), -0.01, 0.22 + 1.48 * math.sin(math.pi * index / 64)) for index in range(65)],
        0.012,
        titanium,
    )

    for side in (-1, 1):
        x = side * 0.92
        sign = "Left" if side < 0 else "Right"
        cylinder(f"{sign} earcup chassis", (x, 0.06, 0.04), 0.43, 0.3, graphite)
        cylinder(f"{sign} earcup outer shell", (x, -0.12, 0.04), 0.375, 0.08, graphite)
        torus(f"{sign} earcup titanium bezel", (x, -0.18, 0.04), 0.345, 0.014, titanium)
        cylinder(f"{sign} acoustic face", (x, -0.19, 0.04), 0.322, 0.025, accent)
        cylinder(f"{sign} inset acoustic face", (x, -0.208, 0.04), 0.292, 0.012, graphite)
        torus(f"{sign} cushioned ear seal", (x, 0.23, 0.04), 0.405, 0.073, cushion)

        cylinder(
            f"{sign} brushed-metal hinge",
            (side * 0.97, -0.02, 0.34),
            0.075,
            0.19,
            titanium,
            rotation=(0, math.pi / 2, 0),
        )
        curve(
            f"{sign} articulated fork",
            [
                (side * 0.98, 0.02, 0.31),
                (side * 1.02, 0.02, 0.22),
                (side * 1.02, 0.02, 0.02),
                (side * 0.99, 0.02, -0.12),
            ],
            0.045,
            titanium,
        )
        for offset in (-0.13, 0.13):
            cylinder(
                f"{sign} micro-perforation",
                (x + offset, -0.219, 0.04),
                0.012,
                0.009,
                titanium,
            )

    bpy.ops.mesh.primitive_cylinder_add(
        vertices=160,
        radius=1.65,
        depth=0.34,
        location=(0, 0, -0.60),
    )
    pedestal = bpy.context.object
    pedestal.name = "Low machined slate display plinth"
    assign(pedestal, pedestal_material)
    bevel(pedestal, 0.055, 6)
    bpy.ops.mesh.primitive_torus_add(
        major_segments=160,
        minor_segments=20,
        location=(0, 0, -0.425),
        major_radius=1.51,
        minor_radius=0.012,
    )
    podium_ring = bpy.context.object
    podium_ring.name = "Fine titanium rim on display plinth"
    assign(podium_ring, titanium)
    for face in podium_ring.data.polygons:
        face.use_smooth = True

    bpy.ops.mesh.primitive_plane_add(size=200, location=(0, 0, -0.62))
    floor = bpy.context.object
    floor.name = "Seamless midnight slate stage"
    assign(floor, slate)

    world = bpy.data.worlds.new("Deep blue-black studio")
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.008, 0.014, 0.024, 1)
    world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.22
    bpy.context.scene.world = world

    area_light("Warm softbox key", (-3.8, -4.4, 5.2), (0, 0, 0.55), (1.0, 0.66, 0.38), 700, 4.0)
    area_light("Cool frontal fill", (4.5, -3.2, 2.8), (0, 0, 0.65), (0.42, 0.68, 1.0), 520, 3.2)
    area_light("Blue rim strip", (0.2, 2.3, 4.6), (0, 0, 0.65), (0.22, 0.48, 1.0), 1050, 2.6)
    area_light("Low titanium glint", (-3.0, -1.0, 0.2), (0, 0, 0.15), (1.0, 0.78, 0.5), 110, 1.5)

    camera_data = bpy.data.cameras.new("Product camera")
    camera = bpy.data.objects.new("Product camera", camera_data)
    bpy.context.collection.objects.link(camera)
    camera.location = (3.4, -7.5, 2.55)
    camera_data.lens = 58
    point_camera(camera, (0, 0, 0.63))

    scene = bpy.context.scene
    scene.camera = camera
    scene.render.engine = "BLENDER_EEVEE"
    scene.eevee.taa_render_samples = 96
    scene.render.resolution_x = 1920
    scene.render.resolution_y = 1080
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.film_transparent = False
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Medium High Contrast"
    scene.render.filepath = str(output_path)
    scene.camera.data.dof.use_dof = True
    scene.camera.data.dof.focus_object = bpy.data.objects.get("Left earcup outer shell")
    scene.camera.data.dof.aperture_fstop = 8.0
    scene.render.resolution_percentage = 100
    scene.render.image_settings.color_depth = "8"
    scene.render.use_file_extension = True
    bpy.ops.wm.save_as_mainfile(filepath=str(output_path.with_suffix(".blend")))
    if render_still:
        bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    arguments = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    if not arguments:
        raise SystemExit("Usage: blender --background --python render_headphones_cg.py -- <output.png>")
    build_scene(Path(arguments[0]).expanduser().resolve())
