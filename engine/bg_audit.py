# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only inventory of Blender files and their dependency graph."""

from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import posixpath
import re
import stat
import struct
from zipfile import BadZipFile, ZipFile

import bg_vram

try:
    import bpy
    from mathutils import Vector
except ModuleNotFoundError as error:
    if error.name != "bpy":
        raise

from bg_common import (
    FRAME_NUMBER, IMAGE_EXTENSIONS, TILE_TOKENS, BlendVersionIncompatible, absolute_path, absolute_render_path,
    blend_header, event,
    exr_metadata, file_signature, image_metadata, inside, open_scene, path_key,
    portable_parts, resolve_path, safe_name, sequence_files, sequence_name, sequence_siblings, sha256, snapshot_digest,
    tile_file, unc_path, unsafe_farm_path, unsafe_name,
    uv_tiles, walk_files, windows_farm_path,
)

FILE_TYPES = {
    "IMAGE": "images", "VDB": "volumes", "CACHE": "cache_files",
    "FONT": "fonts", "SOUND": "sounds", "MOVIE_CLIP": "movieclips",
}

ORPHAN_COLLECTIONS = ("images", "materials", "meshes", "node_groups", "actions", "textures", "objects")
DATA_SOCKETS = {"Normal", "Roughness", "Metallic", "Bump", "Displacement", "Specular", "Specular IOR Level",
                "Alpha", "Coat Roughness", "Height"}
DATA_NODES = {"ShaderNodeNormalMap", "ShaderNodeBump", "ShaderNodeDisplacement"}
COLOR_SOCKETS = {"Base Color", "Emission Color"}
SIMULATION_MODIFIERS = {"FLUID", "CLOTH", "SOFT_BODY", "DYNAMIC_PAINT", "PARTICLE_SYSTEM"}
FLUID_CACHE_DIRS = {"config", "data", "mesh", "noise", "particles", "guiding"}
FLUID_CACHE_SUFFIXES = {".uni", ".vdb", ".gz", ".raw", ".bphys", ".abc"}

FIXES = {
    "LIBRARY_MISSING": "补齐引用的 .blend 文件，恢复集合或数据块链接。",
    "MISSING_FILE": "补齐引用文件，或在 Blender 中重新链接该数据块。",
    "MISSING_TILE": "补齐缺失的 UDIM 瓦片，或修正材质 UV 布局和瓦片列表。",
    "MISSING_FRAME": "补齐对应编号的文件，或调整序列的帧范围与偏移。",
    "PATH_ESCAPE": "将依赖复制到交付目录内，再改用 Blender 相对路径。",
    "ABSOLUTE_PATH": "将引用改为相对于所属 .blend 文件的路径。",
    "CASEFOLD_BASENAME": "交付时保留各文件所在目录，避免同名文件相互覆盖。",
    "NON_ASCII_PATH": "目标环境要求 ASCII 路径时，打包时开启 ASCII 跨机改名。",
    "PORTABLE_NAME": "在交付副本中使用跨平台兼容的文件名。",
    "RELATIVE_TRAVERSAL": "核对交付根目录，并将引用重新指向目录内的文件。",
    "COVERAGE_LIMIT": "在 Blender 中复核该引用，必要时烘焙为受支持的文件。",
    "MISSING_CACHE": "补齐缓存文件与元数据，或在源工程中重新烘焙后交付。",
    "USD_INTERNAL_MISSING": "补齐 USD 引用的资源，再检查子层和资源路径。",
    "UNC_PATH": "将共享目录中的资源随工程一并交付。",
    "IMAGE_INVALID": "从原始素材重新导出一份可在 Blender 中打开的图像。",
    "VERSION_INCOMPATIBLE": "请切换至支持该工程文件版本的 Blender，再重新诊断。",
}

DETAILS = {
    "MISSING_FILE": "引用文件在解析后的路径处不存在。",
    "MISSING_TILE": "缺少 UDIM {tile} 瓦片。",
    "MISSING_FRAME": "用于场景第 {frames} 帧的序列文件缺失。",
    "PATH_ESCAPE": "引用解析到交付根目录之外。",
    "ABSOLUTE_PATH": "绝对路径依赖源机器的盘符或目录结构。",
    "NON_ASCII_PATH": "路径包含中文或其他非 ASCII 字符，部分目标环境可能无法解析。",
    "PORTABLE_NAME": "文件名含保留名称、不兼容字符或末尾空格、句点。",
    "RELATIVE_TRAVERSAL": "相对路径向上跳转后超出预检根目录。",
    "MISSING_CACHE": "外置缓存目录或所需缓存文件不存在。",
    "USD_INTERNAL_MISSING": "USD 内部引用的文件不存在。",
}


def issue(code, severity, ref=None, *, detail="", file=None, **extra):
    ref = ref or {}
    file = file or {}
    return {
        "code": code, "severity": severity, "name": ref.get("name"), "kind": ref.get("kind"),
        "owner": ref.get("owner"), "raw": ref.get("raw"), "path": file.get("path", ref.get("resolved")),
        "objects": ref.get("objects", []), "materials": ref.get("materials", []),
        "frames": file.get("frames", []), "tile": file.get("tile"), "number": file.get("number"),
        "ref_id": ref.get("ref_id"),
        "detail": detail or DETAILS.get(code, "").format(
            tile=file.get("tile"), frames="、".join(map(str, file.get("frames", ())))),
        "suggestion": FIXES.get(code, ""), **extra,
    }


def library_path(lib, entry, seen=()):
    if lib is None:
        return entry
    if lib.as_pointer() in seen:
        return resolve_path(lib.filepath, entry, real=False)
    parent = library_path(lib.parent, entry, (*seen, lib.as_pointer()))
    return resolve_path(lib.filepath, parent, real=False)


def library_users():
    libraries = {lib: getattr(lib, "users_id", None) for lib in bpy.data.libraries}
    if any(users is None for users in libraries.values()):
        legacy_users = defaultdict(list)
        for block in bpy.data.user_map():
            if block.library in libraries:
                legacy_users[block.library].append(block)
        return {lib: legacy_users[lib] if users is None else users for lib, users in libraries.items()}
    return libraries


def datablock_key(block):
    return block.bl_rna.identifier, block.name


def datablocks(local=False):
    for lib in bpy.data.libraries:
        if lib.filepath and (not local or lib.parent is None):
            yield "LIBRARY", lib, lib.parent, "filepath"
    for kind, collection in FILE_TYPES.items():
        for item in getattr(bpy.data, collection, ()):
            if local and item.library:
                continue
            if kind == "IMAGE" and item.source not in {"FILE", "TILED", "SEQUENCE", "MOVIE"}:
                continue
            if item.filepath and not item.filepath.startswith("<builtin"):
                yield kind, item, item.library, "filepath"


def point_caches():
    for obj in bpy.data.objects:
        for mod in obj.modifiers:
            cache = getattr(mod, "point_cache", None)
            if cache:
                for index, item in enumerate(cache.point_caches or (cache,)):
                    yield obj, "modifier", mod.name, index, item
            if mod.type == "FLUID" and mod.domain_settings:
                settings = mod.domain_settings
                if settings.cache_directory:
                    yield obj, "fluid", mod.name, 0, settings
            if mod.type == "DYNAMIC_PAINT" and mod.canvas_settings:
                for surface in mod.canvas_settings.canvas_surfaces:
                    if surface.point_cache:
                        yield obj, "paint", (mod.name, surface.name), 0, surface.point_cache
        for system in obj.particle_systems:
            if system.point_cache:
                for index, item in enumerate(system.point_cache.point_caches or (system.point_cache,)):
                    yield obj, "particle", system.name, index, item
    for scene in bpy.data.scenes:
        world = scene.rigidbody_world
        if world and world.point_cache:
            yield scene, "rigid", scene.name, 0, world.point_cache


def local_orphans(collections=ORPHAN_COLLECTIONS):
    for name in collections:
        for block in getattr(bpy.data, name):
            if name == "images" and block.source == "VIEWER":
                continue  # Render and compositor viewers are Blender's runtime buffers.
            if block.library is None and block.users == 0 and not block.use_fake_user:
                yield name, block


def empty_orphan_counts():
    return dict.fromkeys((*ORPHAN_COLLECTIONS, "totalCount", "reclaimablePackedBytes"), 0)


def orphan_inventory():
    for collection, block in local_orphans():
        packed_bytes = 0
        if collection == "images" and not block.is_missing:
            packed = [entry.packed_file for entry in block.packed_files]
            if not packed:
                packed = [block.packed_file]
            packed_bytes = sum(item.size for item in packed if item)
        yield datablock_key(block), collection, packed_bytes


def orphan_counts(inventory):
    result = empty_orphan_counts()
    for _, collection, packed_bytes in inventory:
        result[collection] += 1
        result["totalCount"] += 1
        result["reclaimablePackedBytes"] += packed_bytes
    return result


def oversized_textures():
    for image in bpy.data.images:
        if image.is_missing or image.type in {"RENDER_RESULT", "COMPOSITING"}:
            continue
        width, height = image.size
        if max(width, height) > 4096:
            yield {"name": image.name, "width": width, "height": height, "path": image.filepath}


def color_space_uses(owner, by_image, data_images):
    for material in bpy.data.materials:
        if material.node_tree is None:
            continue
        pending = [material.node_tree]
        seen = set()
        while pending:
            tree = pending.pop()
            if tree.as_pointer() in seen:
                continue
            seen.add(tree.as_pointer())
            pending.extend(node.node_tree for node in reversed(tree.nodes[:])
                           if node.type == "GROUP" and node.node_tree)
            for link in tree.links:
                node, target = link.from_node, link.to_node
                if not link.is_valid or link.is_muted or node.bl_idname != "ShaderNodeTexImage" or not node.image:
                    continue
                socket = link.to_socket.name
                image = node.image
                identity = (image.name, str(library_path(image.library, owner)))
                expected = None
                if socket in DATA_SOCKETS or target.bl_idname in DATA_NODES:
                    expected = "Non-Color"
                    data_images.add(identity)
                elif socket in COLOR_SOCKETS:
                    expected = "sRGB"
                current = image.colorspace_settings.name
                if (expected, current) in {("Non-Color", "sRGB"), ("sRGB", "Non-Color")}:
                    row = {"material": material.name, "node": node.name, "image": image.name, "current": current,
                           "expected": expected, "socket": socket}
                    by_image.setdefault((identity, *row.values()), row)


def fluid_cache_baked(cache):
    return any(getattr(cache, attr, False) for attr in (
        "has_cache_baked_any", "has_cache_baked_data", "has_cache_baked_mesh",
        "has_cache_baked_noise", "has_cache_baked_particles", "has_cache_baked_guide",
    ))


def fluid_cache_files(directory):
    """Collect only genuine Mantaflow fluid cache files, never unrelated OS temp files."""
    directory = Path(directory)
    if not directory.is_dir():
        return []
    matched = []
    for path in walk_files(directory):
        try:
            parts = path.relative_to(directory).parts
        except ValueError:
            continue
        if not parts:
            continue
        suffix = path.suffix.casefold()
        if len(parts) >= 2 and parts[0].casefold() in FLUID_CACHE_DIRS:
            if suffix in FLUID_CACHE_SUFFIXES or (parts[0].casefold() == "config" and suffix == ".txt"):
                matched.append(path)
        elif len(parts) == 1 and suffix in FLUID_CACHE_SUFFIXES:
            matched.append(path)
    return matched


def cache_has_files(raw, owner, *, point_cache=False, fluid=False):
    if not raw:
        return False
    directory = resolve_path(raw, owner, real=False)
    if fluid:
        return bool(fluid_cache_files(directory))
    return any((not point_cache or file.suffix.casefold() == ".bphys") and file.is_file()
               for file in walk_files(directory))


def unbaked_simulations(entry):
    seen = set()
    for obj, kind, component, _, cache in point_caches():
        if kind == "rigid":
            continue
        if kind == "paint":
            mod = obj.modifiers.get(component[0])
        elif kind == "particle":
            mod = next((item for item in obj.modifiers if item.type == "PARTICLE_SYSTEM"
                        and item.particle_system and item.particle_system.name == component), None)
        else:
            mod = obj.modifiers.get(component)
        if not mod or mod.type not in SIMULATION_MODIFIERS:
            continue
        key = (obj, mod.name)
        if key in seen:
            continue
        owner = library_path(obj.library, entry)
        if kind == "fluid":
            unbaked = not fluid_cache_baked(cache) or not cache_has_files(cache.cache_directory, owner, fluid=True)
        else:
            unbaked = not cache.is_baked or (cache.use_external and not cache_has_files(cache.filepath, owner, point_cache=True))
        if unbaked:
            seen.add(key)
            yield {"object": obj.name, "modifier": mod.name, "type": mod.type}


def hygiene_summary(orphans, oversized=(), colors=(), simulations=()):
    result = {"orphans": orphans, "oversizedTextures": list(oversized), "colorSpaceIssues": list(colors),
              "unbakedSimulations": list(simulations)}
    count = orphans["totalCount"] + sum(len(result[key]) for key in
                                       ("oversizedTextures", "colorSpaceIssues", "unbakedSimulations"))
    return {**result, "issueCount": count, "status": "WARN" if count else "PASS"}


def farm_safety(references=(), outputs=None, package_root=None):
    counts = dict.fromkeys(("nonAsciiPaths", "unsafeCharsPaths", "absoluteOutputPaths", "windowsAbsoluteAssets"), 0)
    findings = []
    seen = set()

    def add(kind, path, *, owner=None, **context):
        key = (kind, path, context.get("scene"), owner)
        if key in seen:
            return
        seen.add(key)
        counts[kind] += 1
        if len(findings) < 100:
            findings.append({"kind": kind, "path": path, **context})

    def inspect(path, **context):
        if not path.isascii():
            add("nonAsciiPaths", path, **context)
        if unsafe_farm_path(path):
            add("unsafeCharsPaths", path, **context)

    def relative_file(path, owner):
        if not path:
            return None
        path = Path(path)
        for root in (package_root, owner.parent):
            if root and path.is_relative_to(root):
                return path.relative_to(root).as_posix()
        return path.as_posix()

    for ref in references:
        raw = ref["raw"]
        owner = Path(ref["owner"])
        if ref["packed"] or ref.get("bundled_system_asset"):
            continue
        inspect(raw, asset=ref["name"], owner=owner if raw.startswith("//") else None)
        if windows_farm_path(raw):
            add("windowsAbsoluteAssets", raw, asset=ref["name"])
        for resolved in (ref["resolved"], *(file["real_path"] for file in ref["files"])):
            path = relative_file(resolved, owner)
            if path and path != raw.removeprefix("//").replace("\\", "/"):
                inspect(path, asset=ref["name"])
    for (owner, name), path in (outputs or {}).items():
        inspect(path, scene=name, owner=owner)
        if absolute_render_path(path):
            add("absoluteOutputPaths", path, scene=name, owner=owner)
    count = sum(counts.values())
    return {**counts, "findings": findings, "issueCount": count, "status": "WARN" if count else "PASS"}


def frame_ranges(scenes, inherited):
    return sorted(set(inherited) | {(s.frame_start, s.frame_end, s.frame_step)
                                    for s in scenes if s.frame_end >= s.frame_start})


def scan_usage(entry):
    uses = defaultdict(lambda: {"objects": set(), "materials": set(),
                                "tiles": set(), "uv_unknown": set(), "timing": set()})

    def update(img, user, obj=None, material=None, context=None):
        if not img:
            return None
        key = (path_key(library_path(img.library, entry)), img.name)
        usage = uses[key]
        if obj:
            usage["objects"].add(obj.name)
        if material:
            usage["materials"].add(material.name)
        if context:
            usage["materials"].add(context)
        if user and img.source == "SEQUENCE":
            usage["timing"].add((user.frame_start, user.frame_duration,
                                 user.frame_offset, user.use_cyclic,
                                 getattr(user, "frame_step", 1)))
        return usage

    def visit_tree(tree, obj=None, material=None, slot=None, parents=(), active=(), context=None):
        if not tree or tree.as_pointer() in active:
            return
        for node in tree.nodes:
            if node.type == "GROUP":
                visit_tree(node.node_tree, obj, material, slot, (*parents, node),
                           (*active, tree.as_pointer()), context)
            img = getattr(node, "image", None)
            usage = update(img, getattr(node, "image_user", None), obj, material,
                           f"{context} / {node.name}" if context else None)
            if usage is None or obj is None or img.source != "TILED":
                continue
            faces = [face for face in obj.data.polygons if face.material_index == slot]
            if not faces:
                continue
            uv = next((layer for layer in obj.data.uv_layers if layer.active_render), None)
            socket = node.inputs.get("Vector")
            nesting = list(parents)
            seen_sockets = set()
            while socket and socket.is_linked:
                if socket.as_pointer() in seen_sockets:
                    uv = None
                    break
                seen_sockets.add(socket.as_pointer())
                link = socket.links[0]
                origin = link.from_node
                if origin.type == "REROUTE":
                    socket = origin.inputs[0]
                    continue
                if origin.type == "GROUP_INPUT" and nesting:
                    socket = next((s for s in nesting.pop().inputs
                                   if s.identifier == link.from_socket.identifier), None)
                    if not socket or not socket.is_linked:
                        uv = None
                    continue
                if origin.type == "UVMAP":
                    uv = obj.data.uv_layers.get(origin.uv_map) if origin.uv_map else uv
                elif origin.type != "TEX_COORD" or link.from_socket.identifier != "UV":
                    uv = None
                break
            if not uv:
                usage["uv_unknown"].add(f"{obj.name} / {node.name}")
                continue
            for face in faces:
                usage["tiles"].update(uv_tiles([tuple(uv.uv[i].vector) for i in face.loop_indices]))

    attached = set()
    for obj in bpy.data.objects:
        if obj.type == "MESH" and obj.data:
            for index, slot in enumerate(obj.material_slots):
                material = slot.material
                if material:
                    visit_tree(material.node_tree, obj, material, index)
                    attached.add(material.as_pointer())
        elif obj.type == "CAMERA" and obj.data:
            for bg in obj.data.background_images:
                update(bg.image, bg.image_user, obj)
    for mat in bpy.data.materials:
        if mat.as_pointer() not in attached:
            visit_tree(mat.node_tree, material=mat)
    for datablock in (*bpy.data.worlds, *bpy.data.lights, *bpy.data.scenes, *bpy.data.textures):
        tree = getattr(datablock, "compositing_node_group", None) or getattr(datablock, "node_tree", None)
        label = "世界环境" if isinstance(datablock, bpy.types.World) else "场景节点"
        visit_tree(tree, context=f"{label} / {datablock.name}")
        update(getattr(datablock, "image", None), getattr(datablock, "image_user", None))
    for tree in bpy.data.node_groups:
        visit_tree(tree)
    return uses


def packed_entries(item):
    rows = []
    for raw, number, block in bg_vram.packed_blocks(item):
        row = {"raw": raw, "bytes": block.size, "sha256": None}
        if number is not None:
            row["tile"] = number
        if 0 <= block.size <= bg_vram.MAX_PACKED:
            with memoryview(block.data) as payload:
                row["sha256"] = hashlib.sha256(payload).hexdigest()
        rows.append(row)
    return rows


def ref_record(kind, name, owner, raw):
    lexical = resolve_path(raw, owner, real=False)
    resolved = lexical if unc_path(raw) else lexical.resolve()
    return {"kind": kind, "name": name, "owner": str(owner.resolve()), "raw": raw,
            "lexical": str(lexical), "resolved": str(resolved), "packed": False,
            "packed_files": [], "files": [], "limits": [], "objects": [], "materials": []}


def file_info(file):
    path = Path(file["path"])
    real = path if unc_path(str(path)) else path.resolve()
    file["real_path"] = str(real)
    try:
        info = real.stat()
    except (OSError, ValueError):
        info = None
    file["exists"] = info is not None and stat.S_ISREG(info.st_mode)
    file["bytes"] = info.st_size if file["exists"] else 0
    if file["exists"]:
        file["file_signature"] = list(file_signature(info))


def describe(kind, item, owner, usages, ranges, object_users, *, header_only=False):
    ref = ref_record(kind, item.name, owner, item.filepath)
    path = Path(ref["lexical"])
    mode = item.source if kind in {"IMAGE", "MOVIE_CLIP"} else kind
    usage = usages.get((path_key(owner), item.name), {}) if kind == "IMAGE" else {}
    ref.update(source=mode, objects=sorted(usage.get("objects", set()) | object_users.get(item.as_pointer(), set())),
               materials=sorted(usage.get("materials", ())))
    if kind == "IMAGE":
        if header_only:
            ref.update(colorspace=item.colorspace_settings.name, format=None, dimensions=None)
        else:
            ref.update(image_metadata(item))
    packed = packed_entries(item)
    ref["packed_files"] = packed
    ref["packed"] = bool(packed)
    if kind == "VDB" and item.is_sequence:
        # A packed VDB payload is only a snapshot. Blender still reads the file sequence at render time.
        ref["packed"] = False
    if mode == "TILED":
        declared = {tile.number for tile in item.tiles}
        used = usage.get("tiles", set())
        ref.update(tiles_declared=sorted(declared), tiles_by_uv=sorted(used))
        if usage.get("uv_unknown"):
            ref["limits"].append("UV 坐标为动态计算或无法读取：" + "、".join(sorted(usage["uv_unknown"])))
        packed_tiles = {row.get("tile") for row in packed}
        if any(token in path.name for token in TILE_TOKENS):
            needed = used if used and not usage.get("uv_unknown") else declared | used
            ref["files"] = [{"path": str(tile_file(path, tile)), "tile": tile, "required": tile in needed}
                            for tile in sorted(declared | used) if tile not in packed_tiles]
            ref["packed"] = bool(packed) and not ref["files"]
        else:
            ref["limits"].append("无法识别 UDIM 文件名模板。")
            ref["files"] = [] if packed else [{"path": str(path)}]
    elif not ref["packed"] and (
        mode == "SEQUENCE" or (kind in {"VDB", "CACHE"} and getattr(item, "is_sequence", False))
    ):
        settings = sorted(usage.get("timing", ()))
        if kind in {"VDB", "MOVIE_CLIP"}:
            settings = [(item.frame_start, item.frame_duration, item.frame_offset,
                         getattr(item, "sequence_mode", "EXTEND"), getattr(item, "frame_step", 1))]
        if not settings and kind == "IMAGE":
            ref["limits"].append("未找到序列的图像使用设置，所需文件按场景帧范围估算。")
        timings = [(range(start, end + 1, step), *setting)
                   for start, end, step in ranges for setting in settings or [(start, end - start + 1, 0, False)]]
        if kind == "CACHE":
            def cache_frame(frame):
                return int((item.frame if item.override_frame else frame) - item.frame_offset)

            timings = [(range(start, end + 1, step), start, end - start + 1, 0, False)
                       for start, end, step in ranges]
            if FRAME_NUMBER.search(path.stem):
                files = defaultdict(list)
                for visible_frames, *_ in timings:
                    for frame in visible_frames:
                        files[cache_frame(frame)].append(frame)
                ref["files"] = [{"path": str(path.with_name(sequence_name(path, number))), "number": number,
                                 "frames": sorted(set(frames))} for number, frames in sorted(files.items())]
        else:
            ref["files"] = sequence_files(path, timings,
                                          first_number=1 if kind == "VDB" or kind == "IMAGE" and settings else None)
        ref["sequence"] = bool(FRAME_NUMBER.search(path.stem))
        if ref["sequence"]:
            known = {row["path"] for row in ref["files"]}
            ref["files"].extend({"path": str(file), "number": number, "frames": [], "required": False}
                                for number, file in sequence_siblings(path) if str(file) not in known)
        else:
            ref["limits"].append("无法从文件名识别序列帧编号。")
            ref["files"] = [{"path": str(path)}]
    elif not ref["packed"]:
        ref["files"] = [{"path": str(path)}]
    for row in ref["files"]:
        file_info(row)
    return ref


def geometry(scene):
    view = bpy.context.view_layer
    depsgraph = bpy.context.evaluated_depsgraph_get()
    render_objects = set()
    pending = [view.layer_collection]
    while pending:
        layer = pending.pop()
        if not layer.exclude and not layer.collection.hide_render:
            render_objects.update(obj.as_pointer() for obj in layer.collection.objects)
            pending.extend(layer.children)
    count = vertices = 0
    lo = hi = None
    for instance in depsgraph.object_instances:
        obj = instance.object
        if obj.type != "MESH" or obj.hide_render or obj.original.is_missing or not instance.show_self:
            continue
        if instance.parent and instance.parent.hide_render:
            continue
        root_object = instance.parent if instance.is_instance else obj
        if root_object and root_object.original.as_pointer() not in render_objects:
            continue
        count += 1
        vertices += len(obj.data.vertices)
        for corner in obj.bound_box:
            point = instance.matrix_world @ Vector(corner)
            lo = list(point) if lo is None else [min(x, y) for x, y in zip(lo, point)]
            hi = list(point) if hi is None else [max(x, y) for x, y in zip(hi, point)]
    return {
        "scene": scene.name, "view_layer": view.name,
        "visible_mesh_objects": count, "total_vertices": vertices,
        "library_count": len(bpy.data.libraries),
        "bbox": {"min": lo, "max": hi}, "camera": scene.camera.name if scene.camera else None,
        "frame_start": scene.frame_start, "frame_end": scene.frame_end, "snapshot_frame": scene.frame_current,
    }


def inspect_caches(entry):
    for item, cache_type, component, index, cache in point_caches():
        if item.library:
            continue
        implicit = False
        file_walker = None
        if cache_type == "fluid":
            raw = cache.cache_directory
            baked = fluid_cache_baked(cache)
            file_walker = fluid_cache_files
            target_dir = resolve_path(raw, entry, real=False)
            may_write = cache.cache_type == "REPLAY" and inside(target_dir, entry.parent)
            if not baked and not fluid_cache_files(target_dir) and not may_write:
                # Unbaked fluid domains commonly default to /tmp/ or C:\tmp\; do not sweep OS temp files.
                continue
        else:
            external = cache.use_external
            if not external and not cache.use_disk_cache:
                continue
            implicit = not external
            raw = f"//blendcache_{entry.stem}" if implicit else cache.filepath
            may_write = implicit and not cache.is_baked
        name = f"{item.name} / {component}"
        locator = ["point", item.name, cache_type, component, index]
        ref = directory_reference("POINT_CACHE", name, entry, raw, locator, file_walker=file_walker)
        ref.update(objects=[item.name] if isinstance(item, bpy.types.Object) else [],
                   cache_may_write=may_write, implicit_cache=implicit, cache_type=cache_type)
        yield ref, cache, "cache_directory" if cache_type == "fluid" else "filepath"


def ignored_cache_paths(owner):
    """Paths emitted by blend_paths() for in-memory or unbaked caches with no on-disk payload."""
    ignored = set()
    for item, cache_type, _, _, cache in point_caches():
        if item.library:
            continue
        if cache_type == "fluid":
            if cache.cache_directory and not fluid_cache_baked(cache):
                directory = resolve_path(cache.cache_directory, owner, real=False)
                if not fluid_cache_files(directory):
                    ignored.add(cache.cache_directory)
        elif not cache.use_external and not cache.use_disk_cache:
            implicit = f"//blendcache_{owner.stem}"
            ignored.update((implicit, implicit + "/", implicit + "\\"))
    return ignored


def directory_reference(kind, name, owner, raw, locator, *, file_walker=None):
    ref = ref_record(kind, name, owner, raw or "//")
    directory = Path(ref["lexical"])
    ref.update(locator=locator, directory=True)
    if not raw:
        return ref
    for path in (file_walker(directory) if file_walker else walk_files(directory)):
        row = {"path": str(path), "relative": path.relative_to(directory).as_posix()}
        file_info(row)
        if row["exists"]:
            ref["files"].append(row)
    return ref


def scene_meta(scene, header):
    view = scene.view_settings
    ids = (*bpy.data.objects, *bpy.data.collections, *bpy.data.meshes, *bpy.data.materials,
           *bpy.data.node_groups, *bpy.data.worlds, *bpy.data.cameras, *bpy.data.lights)
    return {
        "blender_version": bpy.app.version_string,
        "blend_file_version": ".".join(map(str, bpy.data.version)),
        "render_engine": scene.render.engine,
        "resolution_x": scene.render.resolution_x,
        "resolution_y": scene.render.resolution_y,
        "resolution_percentage": scene.render.resolution_percentage,
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "frame_step": scene.frame_step,
        "fps": scene.render.fps / max(scene.render.fps_base, 1e-9),
        "camera_name": scene.camera.name if scene.camera else None,
        "samples": scene.cycles.samples if scene.render.engine == "CYCLES" else None,
        "color_management": {"view_transform": view.view_transform, "look": view.look},
        "object_count": len(bpy.data.objects),
        "material_count": len(bpy.data.materials),
        "is_compressed_blend": header.compression is not None,
        "override_count": sum(bool(item.override_library) for item in ids),
        "library_count": len(bpy.data.libraries),
    }


USD_SUFFIXES = {".usd", ".usda", ".usdc", ".usdz"}
USD_ASSET = re.compile(r"@@@(.*?)@@@|@([^@\r\n]+)@", re.S)
USD_PATH_BYTES = re.compile(
    rb"(?i)[\x20-\x7e]{1,512}\.(?:png|jpe?g|exr|hdr|tiff?|tga|webp|bmp|psd|dds|vdb|abc|usd[acz]?)(?=\x00|$)"
)


def usd_asset_strings(data):
    if data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"#usda"):
        text = data.decode("utf-8-sig")
        return {first or second for first, second in USD_ASSET.findall(text) if first or second}
    if not data.startswith(b"PXR-USDC"):
        raise ValueError("无法识别 USD 层格式。")
    return {match.decode("ascii").strip() for match in USD_PATH_BYTES.findall(data)}


def usd_layer_assets(identifier, read_bytes):
    try:
        from pxr import UsdUtils
    except ImportError:
        return usd_asset_strings(read_bytes())
    # OpenUSD extracts authored Sdf asset fields without composing a stage or loading payloads.
    sublayers, references, payloads = UsdUtils.ExtractExternalReferences(str(identifier))
    return set(sublayers) | set(references) | set(payloads)


def usd_document_assets(document):
    if document.suffix.casefold() != ".usdz":
        for raw in sorted(usd_layer_assets(document, document.read_bytes)):
            yield raw, "", False
        return
    with ZipFile(document) as archive:
        members = set()
        for member in archive.infolist():
            if member.is_dir():
                continue
            name = member.orig_filename
            portable_parts(name)
            if name.casefold() in members:
                raise ValueError("USDZ 成员路径重复。")
            members.add(name.casefold())
        names = set(archive.namelist())
        for name in sorted(names):
            if PurePosixPath(name).suffix.casefold() not in USD_SUFFIXES - {".usdz"}:
                continue
            identifier = f"{document.as_posix()}[{name}]"
            for raw in sorted(usd_layer_assets(identifier, lambda: archive.read(name))):
                asset = raw.split("[", 1)[0].replace("\\", "/")
                relative = posixpath.normpath(posixpath.join(posixpath.dirname(name), asset))
                yield raw, name, relative in names or asset in names


def usd_static_references(refs, replacements, root):
    documents = [Path(row["real_path"]) for ref in refs for row in ref["files"]
                 if row["exists"] and Path(row["path"]).suffix.casefold() in USD_SUFFIXES]
    seen = set()
    while documents:
        document = documents.pop()
        key = path_key(document)
        if key in seen or (root and not inside(document, root)):
            continue
        seen.add(key)
        try:
            for raw, member, embedded in usd_document_assets(document):
                if embedded or not raw or raw.startswith("anon:"):
                    continue
                asset = raw.split("[", 1)[0]
                ref = ref_record("USD_ASSET", f"{document.name} / {raw}", document, asset)
                if member:
                    ref["usd_archive_member"] = member
                    member_path = PurePosixPath(member)
                    adjacent = document.parent / member_path.parent / asset
                    if not absolute_path(asset) and adjacent.is_file():
                        ref["lexical"] = str(adjacent.absolute())
                        ref["resolved"] = str(adjacent.resolve())
                ref.update(usd_document=str(document), usd_literal=raw, source="USD",
                           locator=["usd", member, raw])
                target = Path(ref["lexical"])
                if any(token in target.name for token in TILE_TOKENS):
                    expression = re.escape(target.name)
                    expression = expression.replace(re.escape("<UDIM>"), r"(\d{4})")
                    expression = expression.replace(re.escape("<UVTILE>"), r"(u\d+_v\d+)")
                    matches = sorted(path for path in target.parent.glob("*") if re.fullmatch(expression, path.name))
                    ref["files"] = [{"path": str(path)} for path in matches] or [{"path": str(target)}]
                    ref["usd_pattern"] = True
                else:
                    ref["files"] = [{"path": str(target)}]
                identify(ref)
                for row in ref["files"]:
                    file_info(row)
                    actual = replacements.get((ref["ref_id"], row["path"])) or row["real_path"]
                    if Path(actual).suffix.casefold() in USD_SUFFIXES and (row["exists"] or actual != row["real_path"]):
                        documents.append(Path(actual))
                yield ref
        except (OSError, ValueError, RuntimeError, BadZipFile) as exc:
            ref = ref_record("USD_ASSET", document.name, document, str(document))
            ref["limits"].append("无法读取 USD 层的资源引用。")
            ref["parse_error"] = str(exc)
            yield ref


def sequence_strips(scene):
    editor = scene.sequence_editor
    if editor is None:
        return ()
    if hasattr(editor, "strips_all"):
        return editor.strips_all
    return editor.sequences_all


def special_bindings(owner, *, inventory=True):
    """Yield a stable locator and the RNA property that stores each local path."""
    for collection in ("materials", "worlds", "lights", "node_groups"):
        for item in getattr(bpy.data, collection):
            if item.library:
                continue
            tree = item if collection == "node_groups" else item.node_tree
            if tree is None:
                continue
            for node in tree.nodes:
                if node.bl_idname == "ShaderNodeTexIES" and node.mode == "EXTERNAL" and node.filepath:
                    locator = ["node", collection, item.name, node.name]
                    ref = ref_record("IES", f"{item.name} / {node.name}", owner, node.filepath)
                    ref["locator"] = locator
                    yield ref, node, "filepath"

    for scene in bpy.data.scenes:
        if scene.library:
            continue
        for strip in sequence_strips(scene):
            locator = ["strip", scene.name, strip.name, strip.type]
            if strip.type in {"MOVIE", "SOUND"}:
                sound = getattr(strip, "sound", None)
                if sound is not None and getattr(sound, "packed_file", None):
                    continue
                item = strip if hasattr(strip, "filepath") else sound
                if item and item.filepath:
                    ref = ref_record(f"VSE_{strip.type}", strip.name, owner, item.filepath)
                    ref["locator"] = locator
                    yield ref, item, "filepath"
            elif strip.type == "IMAGE" and strip.elements:
                ref = ref_record("VSE_IMAGE", strip.name, owner, strip.directory or "//")
                ref.update(locator=locator, directory=True, strip_images=True)
                if inventory:
                    for index, element in enumerate(strip.elements):
                        path = Path(ref["lexical"]) / element.filename
                        ref["files"].append({"path": str(path), "relative": element.filename,
                                             "frames": [int(strip.frame_start) + index]})
                    ref["alternate_raw"] = [
                        (ref["raw"] + ("" if ref["raw"].endswith(("/", "\\")) else "/") + element.filename)
                        for element in strip.elements
                    ]
                yield ref, strip, "directory"

    for cache in bpy.data.cache_files:
        if not cache.library:
            for index, layer in enumerate(getattr(cache, "layers", ())):
                if layer.filepath:
                    ref = ref_record("CACHE_LAYER", f"{cache.name} / {index + 1}", owner, layer.filepath)
                    ref["locator"] = ["cache_layer", cache.name, index]
                    yield ref, layer, "filepath"

    for obj in bpy.data.objects:
        if obj.library:
            continue
        for mod in obj.modifiers:
            if mod.type == "MESH_CACHE" and mod.filepath:
                ref = ref_record("MESH_CACHE", f"{obj.name} / {mod.name}", owner, mod.filepath)
                ref.update(locator=["mesh_cache", obj.name, mod.name], objects=[obj.name])
                yield ref, mod, "filepath"
            if mod.type != "NODES":
                continue
            for bake in getattr(mod, "bakes", ()):
                target = getattr(bake, "bake_target", "INHERIT")
                if target == "INHERIT":
                    target = getattr(mod, "bake_target", "DISK")
                if target != "DISK":
                    continue
                if bake.use_custom_path:
                    raw = bake.directory
                else:
                    base = mod.bake_directory or f"//blendcache_{owner.stem}/{obj.name}_{mod.name}"
                    raw = f"{base.rstrip('/' + chr(92))}/{bake.bake_id}"
                locator = ["bake", obj.name, mod.name, bake.bake_id]
                ref = directory_reference("GEONODES_BAKE", f"{obj.name} / {mod.name} / {bake.bake_id}",
                                          owner, raw, locator) if inventory else {
                                              "kind": "GEONODES_BAKE", "name": mod.name, "locator": locator}
                if inventory:
                    if not bake.use_custom_path and not mod.bake_directory and not ref["files"]:
                        continue
                    ref.update(objects=[obj.name], bake_mode=bake.bake_mode, bake_start=bake.frame_start,
                               bake_end=bake.frame_end, bake_custom_range=bake.use_custom_simulation_frame_range,
                               alternate_raw=[mod.bake_directory, bake.directory])
                    if not raw:
                        ref["files"] = []
                yield ref, bake, "directory"

    if inventory:
        yield from inspect_caches(owner)
    else:
        for item, cache_type, component, index, cache in point_caches():
            if not item.library:
                yield {"kind": "POINT_CACHE", "locator": ["point", item.name, cache_type, component, index]}, \
                    cache, "cache_directory" if cache_type == "fluid" else "filepath"


def identify(ref):
    locator = ref.get("locator") or [ref["kind"], ref["name"]]
    ref["ref_id"] = hashlib.sha256(
        json.dumps([ref["owner"], locator], ensure_ascii=False).encode("utf-8")).hexdigest()[:24]
    return ref


def bake_blobs(value):
    if isinstance(value, dict):
        name, start, size = value.get("name"), value.get("start"), value.get("size")
        if isinstance(name, str) and name.endswith(".blob") and isinstance(start, int) and isinstance(size, int):
            yield name, start + size
        for item in value.values():
            yield from bake_blobs(item)
    elif isinstance(value, list):
        for item in value:
            yield from bake_blobs(item)


def bake_issues(ref, root, verify):
    files = ref["files"]
    metadata = [row for row in files if PurePosixPath(row["relative"]).suffix.casefold() == ".json"]
    if not metadata:
        yield issue("MISSING_CACHE", "FAIL", ref, detail="节点烘焙缺少索引文件。")
        return
    blob_sizes = {item["relative"]: item["bytes"] for item in files}
    requirements = {}
    for row in metadata:
        if verify and not inside(row["real_path"], root):
            continue
        try:
            with Path(row["real_path"]).open(encoding="utf-8") as stream:
                for name, end in bake_blobs(json.load(stream)):
                    portable_parts(name)
                    requirements[name] = max(end, requirements.get(name, 0))
        except (OSError, ValueError, RecursionError):
            yield issue("MISSING_CACHE", "FAIL", ref, file=row, detail="节点烘焙索引无法读取。")
    for name, size in requirements.items():
        relative = f"blobs/{name}"
        if blob_sizes.get(relative, blob_sizes.get(name, -1)) < size:
            row = {"path": str(Path(ref["lexical"]) / relative), "relative": relative,
                   "exists": False, "bytes": 0, "real_path": str(Path(ref["resolved"]) / relative)}
            if relative not in blob_sizes:
                ref["files"].append(row)
            yield issue("MISSING_CACHE", "FAIL", ref, file=row, detail="节点烘焙索引引用的数据文件缺失或不完整。")


def inspect_image(path):
    try:
        if path.stat().st_size == 0:
            return None
        if path.suffix.casefold() == ".exr":
            return exr_metadata(path)
        image = bpy.data.images.load(str(path), check_existing=False)
        try:
            return image_metadata(image) if all(image.size) else None
        finally:
            bpy.data.images.remove(image)
    except (OSError, RuntimeError, ValueError, struct.error):
        return None


def find_object_users():
    owners = defaultdict(set)
    for obj in bpy.data.objects:
        if obj.data:
            owners[obj.data.as_pointer()].add(obj.name)
        for mod in obj.modifiers:
            cache = getattr(mod, "cache_file", None)
            if cache:
                owners[cache.as_pointer()].add(obj.name)
        for constraint in obj.constraints:
            cache = getattr(constraint, "cache_file", None)
            if cache:
                owners[cache.as_pointer()].add(obj.name)
        if obj.type == "FONT":
            for style in ("font", "font_bold", "font_italic", "font_bold_italic"):
                font = getattr(obj.data, style)
                if font:
                    owners[font.as_pointer()].add(obj.name)
    return owners


def bundled_library(lib, path, ids):
    """Recognize Blender's own shipped Essentials asset libraries (nodes and brushes)."""
    parts = PureWindowsPath(lib.filepath.removeprefix("//")).parts
    if len(parts) < 4:
        return None, None
    head = tuple(x.casefold() for x in parts[-4:-1])
    if head not in {("datafiles", "assets", "nodes"), ("datafiles", "assets", "brushes")}:
        return None, None
    category = head[2]
    version = f"{bpy.app.version[0]}.{bpy.app.version[1]}"
    if category == "nodes" and (len(parts) < 5 or parts[-5] != version):
        return None, None
    directory = bpy.utils.system_resource("DATAFILES", path=f"assets/{category}")
    candidate = Path(directory) / path.name if directory else None
    if candidate is None or not candidate.is_file():
        return None, None
    ids = list(ids)
    if category == "nodes":
        if any(not isinstance(item, bpy.types.NodeTree) for item in ids):
            return None, None
        with bpy.data.libraries.load(str(candidate), link=False) as (available, _):
            if not {item.name for item in ids} <= set(available.node_groups):
                return None, None
    else:
        brush_types = (bpy.types.Brush, bpy.types.Texture, bpy.types.Image, bpy.types.Palette,
                       bpy.types.NodeTree, bpy.types.Material)
        if any(not isinstance(item, brush_types) for item in ids):
            return None, None
        with bpy.data.libraries.load(str(candidate), link=False) as (available, _):
            wanted_brushes = {item.name for item in ids if isinstance(item, bpy.types.Brush)}
            if not wanted_brushes <= set(available.brushes):
                return None, None
    return candidate.resolve(), category


def version_issue(error, path):
    path = error.path or path
    return issue("VERSION_INCOMPATIBLE", "FAIL", {"name": path.name, "resolved": str(path)},
                 detail=str(error), saved_version=error.saved, active_version=error.active)


def incompatible_audit(entry, header, version, error):
    saved_version = ".".join(map(str, header.version)) if header.version else None
    info = entry.stat()
    return {"entry": str(entry), "owners": [str(entry)], "entry_bytes": info.st_size,
            "entry_mtime_ns": info.st_mtime_ns, "entry_signature": list(file_signature(info)),
            "geometry": {}, "scene_meta": {"blender_version": version, "blend_file_version": saved_version,
                                          "is_compressed_blend": header.compression is not None},
            "references": [], "issues": [version_issue(error, entry)], "size": {},
            "hygiene": hygiene_summary(empty_orphan_counts()), "farmSafety": farm_safety()}


def _header_scene(path, header=None):
    bpy.context.preferences.use_preferences_save = False
    bpy.context.preferences.filepaths.use_auto_save_temporary_files = False
    scene = open_scene(bpy, path, header=header)
    for item in bpy.data.scenes:
        for name in ("use_texture_cache", "use_auto_generate_texture_cache", "use_persistent_data"):
            if hasattr(item.render, name):
                setattr(item.render, name, False)
    return scene


def _unavailable(entry, header, error, info):
    if isinstance(error, BlendVersionIncompatible):
        result = incompatible_audit(entry, header, bpy.app.version_string, error)
    else:
        result = {"entry": str(entry), "owners": [str(entry)], "entry_bytes": info.st_size if info else None,
                  "entry_mtime_ns": info.st_mtime_ns if info else None,
                  "entry_signature": list(file_signature(info)) if info else None,
                  "geometry": {}, "scene_meta": {"blender_version": bpy.app.version_string},
                  "references": [], "size": {}, "hygiene": hygiene_summary(empty_orphan_counts()),
                  "farmSafety": farm_safety(), "issues": [issue("RESOURCE_UNREADABLE", "FAIL",
                      {"resolved": str(entry)}, detail="无法打开工程文件。", diagnostic=str(error))]}
    result.update(inventoryMode="vram-header", vramProfile=bg_vram.unavailable())
    return result


def audit(entry, package_root=None, replacements=None, *, hash_cache=None, vram_profile=False):
    entry = Path(entry).resolve()
    package_root = Path(package_root).resolve() if package_root is not None else None
    replacements = replacements or {}
    entry_info = header = None
    try:
        entry_info = entry.stat()
        if vram_profile and not stat.S_ISREG(entry_info.st_mode):
            raise ValueError("Expected a regular .blend file.")
        header = blend_header(entry)
        scene = _header_scene(entry, header) if vram_profile else open_scene(bpy, entry, header=header)
    except BlendVersionIncompatible as error:
        if vram_profile:
            return _unavailable(entry, header, error, entry_info)
        return incompatible_audit(entry, header, bpy.app.version_string, error)
    except (OSError, RuntimeError, ValueError) as error:
        if vram_profile:
            return _unavailable(entry, header, error, entry_info)
        raise
    snapshot = {} if vram_profile else geometry(scene)
    ranges = frame_ranges(bpy.data.scenes, ())
    meta = scene_meta(scene, header)
    visible = scan_usage(entry)
    local_spares, linked_users = {}, defaultdict(set)
    oversized, colors, simulations, outputs = {}, {}, {}, {}
    data_images = set()
    records = {}
    owners = {}
    issues = []
    pending = [entry]
    while pending:
        owner = pending.pop()
        key = path_key(owner)
        if key in owners:
            continue
        owners[key] = str(owner)
        event("audit", "正在扫描 Blender 工程", path=str(owner), scanned=len(owners))
        if owner != entry:
            try:
                if vram_profile:
                    _header_scene(owner)
                else:
                    open_scene(bpy, owner)
            except BlendVersionIncompatible as error:
                issues.append(version_issue(error, owner))
                continue
            except (OSError, RuntimeError, ValueError) as exc:
                if not vram_profile and not isinstance(exc, RuntimeError):
                    raise
                issues.append(issue("LIBRARY_MISSING", "FAIL", {"resolved": str(owner)},
                                    detail="Blender 无法打开此外链库。", diagnostic=str(exc)))
                continue
            for use_key, usage in scan_usage(owner).items():
                for k, values in usage.items():
                    visible[use_key][k].update(values)
        local_spares[key] = list(orphan_inventory())
        if not vram_profile:
            for found in oversized_textures():
                oversized.setdefault(tuple(found.values()), found)
        color_space_uses(owner, colors, data_images)
        for found in unbaked_simulations(owner):
            simulations.setdefault(tuple(found.values()), found)
        for item in bpy.data.scenes:
            if item.library is None:
                outputs[(key, item.name)] = item.render.filepath
        active_ranges = frame_ranges(bpy.data.scenes, ranges)
        object_users = find_object_users()
        libraries = library_users()
        known_raw = set()
        known_library_paths = set()
        for kind, item, parent, _ in datablocks():
            actual_owner = library_path(parent, owner)
            ref_key = (path_key(actual_owner), kind, item.name)
            if ref_key not in records or not parent:
                ref = describe(kind, item, actual_owner, visible, active_ranges, object_users,
                               header_only=vram_profile)
                ref["missing_id"] = item.is_missing
                identify(ref)
                records[ref_key] = ref
            else:
                ref = records[ref_key]
            if parent is None:
                known_raw.add(item.filepath)
            if kind == "LIBRARY":
                known_library_paths.update((ref["lexical"].casefold(), ref["resolved"].casefold()))
            if kind == "LIBRARY" and not ref["packed"] and ref["files"]:
                row = ref["files"][0]
                candidate = replacements.get((ref["ref_id"], row["path"]))
                if not candidate:
                    bundled, bundled_cat = bundled_library(item, Path(ref["lexical"]), libraries[item])
                    if bundled and (
                        bundled_cat == "brushes"
                        or (not package_root and not row["exists"])
                        or (package_root and not inside(Path(ref["resolved"]), package_root))
                    ):
                        ref["bundled_replacement"] = str(bundled)
                        if bundled_cat == "brushes":
                            ref["bundled_system_asset"] = True
                        candidate = bundled
                if ref.get("bundled_system_asset"):
                    continue
                dependency = Path(candidate or ref["resolved"])
                if (candidate or row["exists"]) and (package_root is None or inside(dependency, package_root)):
                    pending.append(dependency)
                    linked_users[path_key(dependency)].update(map(datablock_key, libraries[item]))
        if vram_profile and owner == entry:
            def owner_of(block):
                return library_path(block.library, entry)

            def reference_for(image):
                actual = owner_of(image)
                identity = (path_key(actual), "IMAGE", image.name)
                if identity not in records:
                    # Generated or pathless images have no external dependency to hash.
                    ref = identify(ref_record("IMAGE", image.name, actual, image.filepath))
                    ref.update(source=image.source, packed_files=packed_entries(image),
                               tiles_declared=[tile.number for tile in image.tiles] if image.source == "TILED" else [],
                               tiles_by_uv=[], colorspace=image.colorspace_settings.name, dimensions=None, format=None)
                    ref["packed"] = bool(ref["packed_files"])
                    records[identity] = ref
                return records[identity]

            ledger = bg_vram.profile(scene, bpy.context.view_layer, owner_of, reference_for)
        for ref, item, property_name in special_bindings(owner):
            identify(ref)
            known_raw.update((ref["raw"], getattr(item, property_name), *ref.pop("alternate_raw", [])))
            for row in ref["files"]:
                if "exists" not in row:
                    file_info(row)
            if not ref.get("directory"):
                row = {"path": ref["lexical"]}
                file_info(row)
                ref["files"] = [row]
            records[(key, ref["kind"], ref["ref_id"])] = ref
        known_raw.update(ignored_cache_paths(owner))
        weak_paths = {item.library_weak_reference.filepath for item in bpy.data.user_map()
                      if getattr(item, "library_weak_reference", None)}
        known_paths = {str(resolve_path(raw, owner, real=False)).casefold() for raw in known_raw if raw}
        known_paths.update(known_library_paths)
        # Blender exposes a sound strip's playback path through Sound.filepath. Some
        # versions also return the editor's stale strip filename from blend_paths.
        strip_sound_names = {Path(ref["lexical"]).name.casefold() for ref in records.values()
                             if ref["kind"] == "VSE_SOUND" and ref["owner"] == str(owner)}
        for raw in sorted(set(bpy.utils.blend_paths(absolute=False, packed=False, local=True)) - known_raw - weak_paths):
            if not raw:
                continue
            if str(resolve_path(raw, owner, real=False)).casefold() in known_paths:
                continue
            name = PureWindowsPath(raw).name
            if name.casefold() in strip_sound_names or safe_name(name, True).casefold() in strip_sound_names:
                continue
            ref = ref_record("OTHER", raw, owner, raw)
            ref["limits"].append("检测到此引用，当前版本尚无法识别对应的数据块类型。")
            records[(key, "OTHER", raw)] = ref
        for lib, blocks in libraries.items():
            missing = [block.name for block in blocks if block.is_missing]
            if missing:
                ref = records.get((path_key(library_path(lib.parent, owner)), "LIBRARY", lib.name))
                issues.append(issue("LIBRARY_MISSING", "FAIL", ref,
                                    detail="无法解析的外链数据块：" + "、".join(sorted(missing))))
    references = [identify(ref) for ref in records.values()]
    library_targets = {ref["resolved"].casefold() for ref in references if ref["kind"] == "LIBRARY"}
    references = [ref for ref in references
                  if ref["kind"] != "OTHER" or ref["resolved"].casefold() not in library_targets]
    references.extend(usd_static_references(references, replacements, package_root))
    hashes, images = {}, {}
    changed = False
    for ref in references:
        for file in ref["files"]:
            if not file["exists"] or (package_root and not inside(file["real_path"], package_root)):
                continue
            real = file["real_path"]
            try:
                if real not in hashes:
                    if hash_cache is None:
                        hashes[real] = sha256(real)
                    else:
                        path = Path(real)
                        info = path.stat()
                        cached = hash_cache.get(real)
                        if not cached or cached.signature != file_signature(info):
                            cached = hash_cache[real] = snapshot_digest(path, info)
                        hashes[real] = cached.sha256
                if (vram_profile and "file_signature" in file
                        and file["file_signature"] != list(file_signature(Path(real).stat()))):
                    changed = True
                    issues.append(issue("RESOURCE_UNREADABLE", "FAIL", ref, file=file,
                                        detail="盘点期间资源发生变化，无法确认指纹。"))
                    continue
                file["sha256"] = hashes[real]
                if (not vram_profile and ref["kind"] in {"IMAGE", "VSE_IMAGE", "MOVIE_CLIP", "USD_ASSET"}
                        and Path(real).suffix.casefold() in IMAGE_EXTENSIONS):
                    if real not in images:
                        images[real] = inspect_image(Path(real))
                    metadata = images[real]
                    if not metadata:
                        issues.append(issue("IMAGE_INVALID", "FAIL", ref, file=file,
                                            detail="图像为空或无法解码。"))
                    else:
                        file.update(format=metadata["format"], dimensions=metadata["dimensions"])
                        if ref.get("dimensions") is None:
                            ref["dimensions"] = metadata["dimensions"]
                        if ref["kind"] == "IMAGE" and Path(real).suffix.casefold() == ".exr":
                            ref["format"] = metadata["format"]
            except OSError:
                issues.append(issue("RESOURCE_UNREADABLE", "FAIL", ref, file=file,
                                    detail="资源存在，但无法读取其内容以计算指纹。"))
    issues.extend(check_references(references, package_root or entry.parent, package_root is not None))
    if vram_profile:
        refs = {ref["ref_id"]: ref for ref in references}
        try:
            if file_signature(entry_info) != file_signature(entry.stat()):
                raise OSError("Source changed during inventory")
        except OSError as error:
            issues.append(issue("RESOURCE_UNREADABLE", "FAIL", {"resolved": str(entry)},
                                detail="盘点期间源工程发生变化或不可读取。", diagnostic=str(error)))
            changed = True
        if changed or any(row["code"] == "VERSION_INCOMPATIBLE" for row in issues):
            ledger = bg_vram.unavailable()
        else:
            if any(row["code"] == "LIBRARY_MISSING" for row in issues):
                ledger["gaps"].append(dict(code=bg_vram.PARTIAL, refId=None,
                                           detail="Missing library; linked geometry may be incomplete"))
            limited = {g["refId"] for g in ledger["gaps"] if g["code"] == bg_vram.LIMIT}
            for ref in references:
                if ref["ref_id"] not in limited and any(p["sha256"] is None for p in ref["packed_files"]):
                    ledger["gaps"].append(dict(code=bg_vram.LIMIT, refId=ref["ref_id"],
                                               detail="Packed fingerprint exceeds 64 MiB"))
            if ledger["gaps"]:
                ledger["coverage"] = "PARTIAL"
        for gap in ledger["gaps"]:
            issues.append(issue(gap["code"], "WARN", refs.get(gap["refId"]), detail=gap["detail"]))
    unique = {(i["code"], i["path"], i["name"], i["detail"], tuple(i["frames"])): i for i in issues}
    color_findings = {tuple(row.values()): row for key, row in colors.items()
                      if row["expected"] == "Non-Color" or key[0] not in data_images}
    orphans = orphan_counts(row for key, inventory in local_spares.items() for row in inventory
                            if row[0] not in linked_users.get(key, ()))
    return {**({"inventoryMode": "vram-header", "vramProfile": ledger} if vram_profile else {}),
            "entry": str(entry), "owners": list(owners.values()), "geometry": snapshot, "scene_meta": meta,
            "references": references, "issues": list(unique.values()), "size": size_breakdown(references, owners),
            "entry_bytes": entry_info.st_size, "entry_mtime_ns": entry_info.st_mtime_ns,
            "entry_signature": list(file_signature(entry_info)),
            "hygiene": hygiene_summary(orphans, oversized.values(), color_findings.values(), simulations.values()),
            "farmSafety": farm_safety(references, outputs, package_root)}


def check_references(refs, root, verify):
    names = defaultdict(set)
    for ref in refs:
        for detail in ref["limits"]:
            yield issue("USD_READ_FAILED" if ref.get("parse_error") else "COVERAGE_LIMIT",
                        "FAIL" if ref.get("parse_error") else "WARN", ref, detail=detail)
        if ref["packed"]:
            continue
        if ref.get("bundled_replacement"):
            detail = ("原路径指向 Blender 自带基础画笔库，已在当前 Blender 安装中核对，无需随工程打包。"
                      if ref.get("bundled_system_asset") else
                      "原路径指向 Blender 自带节点库，已在同版本便携安装中核对所需数据块。")
            yield issue("BUNDLED_LIBRARY", "INFO", ref, detail=detail)
            continue
        raw = ref["raw"]
        target = Path(ref["resolved"])
        if absolute_path(raw):
            yield issue("ABSOLUTE_PATH", "WARN", ref)
        if unc_path(raw):
            yield issue("UNC_PATH", "WARN", ref, detail="引用使用局域网 UNC 共享路径，目标计算机必须能访问同一共享位置。")
        if not raw.isascii() or not str(target).isascii():
            yield issue("NON_ASCII_PATH", "WARN", ref)
        if any(unsafe_name(part) for part in PureWindowsPath(raw.removeprefix("//")).parts
               if part not in {".", ".."} and part != PureWindowsPath(raw).anchor):
            yield issue("PORTABLE_NAME", "WARN", ref)
        escapes = not inside(target, root)
        if ".." in PureWindowsPath(raw.removeprefix("//")).parts and escapes and not absolute_path(raw):
            yield issue("RELATIVE_TRAVERSAL", "WARN", ref)
        if verify and escapes:
            yield issue("PATH_ESCAPE", "FAIL", ref)
        for file in ref["files"]:
            names[Path(file["path"]).name.casefold()].add(file["real_path"])
            out = verify and not inside(file["real_path"], root)
            if out and (not escapes or file["real_path"] != ref["resolved"]):
                yield issue("PATH_ESCAPE", "FAIL", ref, file={**file, "path": file["real_path"]})
            if ref["kind"] == "LIBRARY" and (out or not file["exists"] or ref["missing_id"]):
                yield issue("LIBRARY_MISSING", "FAIL", ref, file=file,
                            detail="交付目录未包含所需的外链库。" if out else "无法读取所需的外链库。")
            elif not file["exists"] and file.get("required", True):
                code = ("USD_INTERNAL_MISSING" if ref["kind"] == "USD_ASSET" else
                        "MISSING_CACHE" if ref["kind"] in {"POINT_CACHE", "GEONODES_BAKE"} else
                        "MISSING_TILE" if "tile" in file else "MISSING_FRAME" if "frames" in file else "MISSING_FILE")
                yield issue(code, "FAIL", ref, file=file)
        if ref["kind"] in {"POINT_CACHE", "GEONODES_BAKE"}:
            if ref["kind"] == "GEONODES_BAKE":
                yield from bake_issues(ref, root, verify)
            elif not ref["files"]:
                yield issue("MISSING_CACHE", "FAIL", ref)
    for items in names.values():
        if len(items) > 1:
            yield issue("CASEFOLD_BASENAME", "WARN" if not verify else "INFO",
                        detail="以下文件名相同或仅大小写不同：" + "、".join(sorted(items)), paths=sorted(items))


def size_breakdown(refs, owners):
    files = {}
    totals = Counter()
    packed_by_owner = Counter()
    for ref in refs:
        category = "UDIM" if ref.get("source") == "TILED" else (
            "IMAGE_SEQUENCE" if ref["kind"] == "IMAGE" and ref.get("source") == "SEQUENCE" else ref["kind"])
        for file in ref["files"]:
            if file["exists"]:
                path = file["real_path"]
                row = files.setdefault(path_key(path), {"path": path, "bytes": file["bytes"], "category": category,
                                                         "categories": set()})
                row["categories"].add(category)
        packed_by_owner[ref["owner"]] += sum(file["bytes"] for file in ref["packed_files"])
    for row in files.values():
        row["categories"] = sorted(row["categories"])
        row["category"] = row["categories"][0] if len(row["categories"]) == 1 else "SHARED"
        totals[row["category"]] += row["bytes"]
    total = sum(totals.values())
    packed = sum(packed_by_owner.values())
    blends = [Path(path) for path in owners.values() if Path(path).is_file()]
    blend_disk = sum(path.stat().st_size for path in blends)
    return {"external_bytes": total, "packed_bytes": packed, "blend_disk_bytes": blend_disk,
            "packed_share_percent": round(100 * packed / max(1, packed + total), 4),
            "packed_payload_to_blend_disk_percent": round(100 * packed / max(1, blend_disk), 4),
            "packed_by_owner": dict(packed_by_owner),
            "categories": [{"category": k, "bytes": v, "percent": round(100 * v / max(1, total), 4)}
                           for k, v in totals.most_common()],
            "top15": sorted(files.values(), key=lambda f: (-f["bytes"], f["path"]))[:15]}
