"""Render non-destructive clay views in a new Blender background process."""
import argparse
import json
import math
from pathlib import Path
import sys

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector


def surface(name, transparent=False):
    mat = bpy.data.materials.new(name)
    if bpy.app.version < (5, 0, 0):
        mat.use_nodes = True
    tree = mat.node_tree
    if transparent:
        shader = tree.nodes.new("ShaderNodeBsdfTransparent")
        shader.inputs[0].default_value = (.97, .99, 1, 1)
        tree.links.new(shader.outputs[0], tree.nodes.get("Material Output").inputs[0])
    else:
        tree.nodes.get("Principled BSDF").inputs["Base Color"].default_value = (.78, .76, .71, 1)
    return mat


def geometry(cfg, path):
    ext = path.suffix.lower()
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=str(path))
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=str(path))
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=str(path))
    else:
        raise ValueError("Expected .glb, .gltf, .obj or .fbx")
    clay, glass = surface("Shot clay"), surface("Shot glass", True)
    names = set(cfg.get("glass_names", []))
    found = set()
    meshes = {ob.data for ob in bpy.context.scene.objects if ob.type == "MESH"}
    if not meshes:
        raise ValueError("No imported meshes")
    for mesh in meshes:
        if not mesh.materials:
            mesh.materials.append(clay)
        for i, mat in enumerate(mesh.materials):
            if mat and mat.name in names:
                found.add(mat.name)
                mesh.materials[i] = glass
            else:
                mesh.materials[i] = clay
    if names - found:
        raise ValueError(f"Unknown glass materials: {names - found}")


def frame(cam, shot):
    cam.location = Vector(shot["eye"])
    axis = Vector(shot["target"]) - cam.location
    if axis.length < 1e-6 or not all(map(math.isfinite, axis)):
        raise ValueError("Need distinct finite eye and target")
    cam.rotation_euler = axis.to_track_quat("-Z", "Y").to_euler()
    c = cam.data
    c.sensor_width = 36
    c.sensor_fit = "HORIZONTAL"
    c.type = "ORTHO" if "ortho_width" in shot else "PERSP"
    if c.type == "ORTHO":
        if "lens" in shot or shot["ortho_width"] <= 0:
            raise ValueError("Specify positive ortho_width instead of lens")
        c.ortho_scale = shot["ortho_width"]
    else:
        if not 1 <= shot["lens"] <= 5000:
            raise ValueError("Invalid focal length")
        c.lens = shot["lens"]
    c.shift_x, c.shift_y = shot.get("shift", [0, 0])
    bpy.context.view_layer.update()


def main():
    if not bpy.app.background or bpy.data.filepath:
        raise RuntimeError("Use a separate Blender -b --factory-startup process without loading a .blend")
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:])
    cfg = json.loads(args.config.read_text(encoding="utf-8-sig"))
    model = (args.config.resolve().parent / cfg["model"]).resolve(strict=True)
    shots = cfg["shots"]
    if not shots:
        raise ValueError("At least one shot is required")
    args.out.mkdir(parents=True, exist_ok=False)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    geometry(cfg, model)
    for obj in scene.objects:
        if obj.type == "LIGHT":
            obj.hide_render = True
    scene.frame_set(cfg.get("frame", 1))
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = cfg.get("samples", 4)
    scene.cycles.use_denoising = True
    scene.cycles.transparent_max_bounces = 24
    scene.cycles.max_bounces = 6
    r = scene.render
    r.resolution_x, r.resolution_y = cfg["size"]
    r.resolution_percentage = 100
    r.image_settings.file_format = "PNG"
    r.use_stamp = False
    r.image_settings.color_mode = "RGB"
    scene.world = bpy.data.worlds.new("Sky")
    if bpy.app.version < (5, 0, 0):
        scene.world.use_nodes = True
    bg = scene.world.node_tree.nodes.get("Background")
    bg.inputs["Color"].default_value = (.86, .92, 1, 1)
    bg.inputs["Strength"].default_value = cfg.get("sky", 1.2)
    sun = bpy.data.objects.new("Sun", bpy.data.lights.new("Sun", "SUN"))
    scene.collection.objects.link(sun)
    sun.rotation_euler = Vector(cfg.get("sun_ray", [.5, -.8, -1.0])).to_track_quat("-Z", "Y").to_euler()
    sun.data.energy = cfg.get("sun", 3)
    sun.data.angle = math.radians(6)
    cam = bpy.data.objects.new("View", bpy.data.cameras.new("View"))
    scene.camera = cam
    scene.collection.objects.link(cam)
    cam.data.clip_start, cam.data.clip_end = cfg.get("clip", [.03, 5000])
    # Share only the numbers needed to review framing. Never copy input paths,
    # material names, user notes, source identifiers or the raw config.
    record = dict(size=[r.resolution_x, r.resolution_y], views=[])
    for index, shot in enumerate(shots, 1):
        frame(cam, shot)
        points = {}
        for key, pos in enumerate(cfg.get("anchors", {}).values(), 1):
            x, y, z = world_to_camera_view(scene, cam, Vector(pos))
            points[f"point_{key:02d}"] = dict(uv_top_left=[round(x, 5), round(1-y, 5)],
                               in_frame=0 <= x <= 1 and 0 <= y <= 1 and cam.data.clip_start <= z <= cam.data.clip_end)
        r.filepath = str(args.out.resolve() / (f"view_{index:02d}.png"))
        if "FINISHED" not in bpy.ops.render.render(write_still=True) or not Path(r.filepath).is_file():
            raise RuntimeError("Render failed")
        record["views"].append(dict(image=f"view_{index:02d}.png", anchors=points,
                                    eye=list(cam.location), target=list(Vector(shot["target"])),
                                    shift=[cam.data.shift_x,cam.data.shift_y],
                                    projection=cam.data.type,
                                    lens_mm=cam.data.lens if cam.data.type=="PERSP" else None,
                                    ortho_width=cam.data.ortho_scale if cam.data.type=="ORTHO" else None,
                                    matrix_world=[list(row) for row in cam.matrix_world]))
        (args.out / "shots.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
