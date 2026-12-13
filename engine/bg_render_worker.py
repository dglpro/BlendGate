# SPDX-License-Identifier: GPL-3.0-or-later
"""One isolated, supervisor-authorized Blender attempt. No scheduling or state writes."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import re
import struct
import sys
import threading
import time
import traceback
import uuid
import zlib

import bg_common as common

ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
SHA = re.compile(r"[0-9a-f]{64}")
GPU = {"OPTIX", "CUDA", "HIP", "ONEAPI", "METAL"}
INVALID = "BATCH_REQUEST_INVALID"
PREFLIGHT = "BATCH_PREFLIGHT_FAILED"
CHANGED = "BATCH_INPUT_CHANGED"
BAD = "BATCH_FRAME_INVALID"
CONFLICT = "BATCH_OUTPUT_CONFLICT"


class Refusal(Exception):
    def __init__(self, code, detail):
        self.code = code
        super().__init__(detail)


def require(condition, detail, code=INVALID):
    if not condition:
        raise Refusal(code, detail)


def exact(value, keys):
    require(isinstance(value, dict) and set(value) == set(keys.split()), "Expected fields: " + keys)


def integer(x, lo=-(2**53 - 1), hi=2**53 - 1):
    return type(x) is int and lo <= x <= hi


def label(x):
    return isinstance(x, str) and x.strip() and "\0" not in x


def binding(d, enumerate_only=False):
    backend, key = d["backend"], d["deviceId"]
    require((d["engine"] == "CYCLES" and backend in GPU | {"CPU"}) or
            (d["engine"] == "EEVEE" and backend == "GRAPHICS"), "Invalid device backend")
    require(key is None if enumerate_only or backend not in GPU else label(key), "Invalid device ID")


def validate_spec(s):
    exact(s, "scene start end step engine backend deviceId format depth chunkSize maxRetries idleTimeoutSec "
             "hardFrameTimeoutSec consecutiveBadLimit pixelGate")
    binding(s)
    require(s["scene"] is None or label(s["scene"]), "Invalid scene")
    require(integer(s["depth"]) and s["depth"] in {"PNG": (8, 16), "OPEN_EXR": (16, 32)}.get(s["format"], ()),
            "Invalid format/depth")
    for key, low, high in (("chunkSize", 1, 16 if s["engine"] == "CYCLES" else 1), ("maxRetries", 0, 2),
                           ("idleTimeoutSec", 15, 3600), ("hardFrameTimeoutSec", 60, 86400),
                           ("consecutiveBadLimit", 1, 10)):
        require(integer(s[key], low, high), key)
    require(s["idleTimeoutSec"] <= s["hardFrameTimeoutSec"], "Timeout order")
    gate = s["pixelGate"]
    exact(gate, "mode sampleEvery magentaThresholdPct blackThresholdPct")
    require(gate["mode"] in ("all", "sampled", "off") and integer(gate["sampleEvery"], 2, 1000), "Pixel mode")
    for key in ("magentaThresholdPct", "blackThresholdPct"):
        require(type(gate[key]) in (float, int) and 0 <= gate[key] <= 100, key)
    require(gate["blackThresholdPct"] > 0, "Black threshold")
    start, end, step = s["start"], s["end"], s["step"]
    require(integer(start) and integer(end) and integer(step, 1) and start <= end and
            (end - start) // step < 10000, "Invalid frame range")
    return range(start, end + 1, step)


def controlled(path, root):
    require(path.is_absolute() and ".." not in path.parts and path.is_relative_to(root), str(path))
    if os.name == "nt":
        require(re.fullmatch("[A-BD-Z]:", path.drive.upper()) and ":" not in str(path)[2:],
                "Non-local or system drive")
    for part in (*reversed(path.parents), path):
        if os.path.lexists(part):
            require(not common.reparse_point(part), "Link: " + str(part))
            if part.is_relative_to(root):
                require(part.stat().st_dev == root.stat().st_dev, "Volume change")
    require(path.resolve() == path, "Path alias")
    if path.is_file():
        require(path.stat().st_nlink == 1, "Hard link")
    return path


def local_volume(root):
    if os.name == "nt":
        import ctypes
        kernel = ctypes.windll.kernel32
        name = ctypes.create_unicode_buffer(64)
        require(kernel.GetDriveTypeW(root.anchor) == 3 and
                kernel.GetVolumeInformationW(root.anchor, None, 0, None, None, None, name, len(name))
                and name.value == "NTFS", "Expected local NTFS")
    elif sys.platform == "darwin":
        # statfs(2) for Darwin's 64-bit inode ABI. f_flags/MNT_LOCAL and f_fstypename.
        import ctypes
        info = ctypes.create_string_buffer(4096)
        libc = ctypes.CDLL(None)
        statfs = getattr(libc, "statfs$INODE64", libc.statfs)
        require(statfs(os.fsencode(root), info) == 0 and
                struct.unpack_from("=I", info.raw, 64)[0] & 0x1000 and
                info.raw[72:88].split(b"\0")[0] == b"apfs", "Expected local APFS")


def read(path, root):
    controlled(path, root)
    require(path.is_file() and path.stat().st_size <= 16 << 20, "Invalid JSON file")
    return common.load_json(path)


def sync_dir(directory):
    if os.name != "nt":
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic(path, data, root):
    controlled(path, root)
    require(not path.exists(), "Existing " + path.name, CONFLICT)
    temporary = path.with_name(uuid.uuid4().hex[:12] + ".tmp")
    with temporary.open("x", encoding="utf8") as f:
        json.dump(data, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, path)
    sync_dir(path.parent)


def validate_request(bpy, root, req, job):
    mode = req["mode"]
    fields = {"prepare": "", "probe": "operation inputManifestSha256 engine backend deviceId",
              "render": "inputManifestSha256 frames device waitForAck"}
    exact(req, "schemaVersion jobId attemptId jobSha256 mode " + fields[mode])
    standalone = root.parent.name == ".probes"
    exact(job, "schemaVersion jobId blender" + ("" if standalone else " source spec"))
    require(job["jobId"] == root.name and integer(job["schemaVersion"], 1, 1)
            and integer(req["schemaVersion"], 1, 1) and SHA.fullmatch(req["jobSha256"])
            and common.sha256(root / "job.json") == req["jobSha256"], "Job identity")
    binary = job["blender"]
    exact(binary, "path version arch sha256")
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    exe = Path(binary["path"])
    require(exe.is_absolute() and exe.resolve() == Path(bpy.app.binary_path).resolve()
            and binary["arch"] == arch and SHA.fullmatch(binary["sha256"])
            and binary["version"] in (".".join(map(str, bpy.app.version)), bpy.app.version_string)
            and common.snapshot_digest(exe).sha256 == binary["sha256"], "Selected Blender changed", CHANGED)
    if standalone:
        require(mode == "probe" and req["inputManifestSha256"] is None, "Expected standalone probe")
    else:
        source = Path(job["source"])
        require(source.is_absolute() and source.suffix.lower() == ".blend" and not common.inside(root, source.parent)
                and not common.inside(source, root.parent), "Source overlaps queue")
        spec = job["spec"]
        order = validate_spec(spec)
        if mode != "prepare":
            require(SHA.fullmatch(req["inputManifestSha256"]), "Invalid manifest hash")
        if mode == "render":
            frames = req["frames"]
            require(type(req["waitForAck"]) is bool and isinstance(frames, list) and
                    1 <= len(frames) <= spec["chunkSize"] and all(integer(n) and n in order for n in frames)
                    and frames == sorted(set(frames)) and (len(frames) == 1 or req["waitForAck"]), "Invalid chunk")
            exact(req["device"], "engineId backend deviceId label")
            require(label(req["device"]["label"]) and label(req["device"]["engineId"]) and
                    all(req["device"][k] == spec[k] for k in ("backend", "deviceId")), "Device mismatch")
    if mode == "probe":
        require(req["operation"] in ("enumerate", "validate"), "Invalid probe")
        binding(req, req["operation"] == "enumerate")
        if not standalone:
            require(all(req[k] == spec[k] for k in ("engine", "backend")) and
                    (req["operation"] == "enumerate" or spec["deviceId"] == req["deviceId"]), "Wrong probe")


def safe_settings(bpy):
    prefs = bpy.context.preferences
    prefs.use_preferences_save = False
    prefs.filepaths.use_auto_save_temporary_files = False
    for scene in bpy.data.scenes:
        for name in ("use_texture_cache", "use_auto_generate_texture_cache", "use_render_cache",
                     "use_persistent_data", "use_save_buffers"):
            if hasattr(scene.render, name):
                setattr(scene.render, name, False)


def nodes(tree, seen):
    if tree and tree not in seen:
        seen.add(tree)
        for node in tree.nodes:
            if not node.mute:
                yield node
                yield from nodes(getattr(node, "node_tree", None), seen)


def inspect_scene(bpy, spec, *, evaluated=None):
    import bg_audit
    if evaluated is None:
        safe_settings(bpy)
    scene = evaluated or (bpy.data.scenes.get(spec["scene"]) if spec["scene"] else bpy.context.scene)
    require(scene and not scene.library, "Missing or linked scene", PREFLIGHT)
    require(scene.frame_start <= spec["start"] <= spec["end"] <= scene.frame_end, "Outside scene range", PREFLIGHT)
    require(not bpy.app.autoexec_fail and not any(t.use_module for t in bpy.data.texts),
            "Script required: " + bpy.app.autoexec_fail_message, PREFLIGHT)
    pending, visited, trees = [scene], set(), set()
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        render = current.render
        require(not render.use_multiview and not render.use_border and not render.is_movie_format
                and render.engine in ("CYCLES", "BLENDER_EEVEE_NEXT", "BLENDER_EEVEE", "BLENDER_WORKBENCH")
                and render.image_settings.file_format in {"AVIF", "BMP", "IRIS", "PNG", "JPEG", "JPEG2000", "TARGA",
                    "TARGA_RAW", "CINEON", "DPX", "OPEN_EXR_MULTILAYER", "OPEN_EXR", "HDR", "TIFF", "WEBP"},
                "Unsupported output, engine, multiview or border: " + current.name, PREFLIGHT)
        if render.use_compositing:
            tree = getattr(current, "compositing_node_group", None)
            if tree is None and getattr(current, "use_nodes", False):
                tree = getattr(current, "node_tree", None)
            for node in nodes(tree, trees):
                require(node.bl_idname != "CompositorNodeOutputFile", current.name + ": " + node.name,
                        "BATCH_OUTPUT_WRITE_RISK")
                require(node.type != "UNDEFINED", "Missing compositor plugin", PREFLIGHT)
                if getattr(node, "scene", None):
                    pending.append(node.scene)
        strips = [x for x in bg_audit.sequence_strips(current) if not x.mute] if render.use_sequencer else []
        pending.extend(x.scene for x in strips if getattr(x, "scene", None))
        require(current.camera or any(x.type != "SOUND" for x in strips), "CAMERA_MISSING: " + current.name, PREFLIGHT)
        world = current.rigidbody_world
        require(not world or not world.enabled or world.point_cache.is_baked, "Unbaked rigid body", PREFLIGHT)
        if evaluated is not None:
            # Compositor groups, referenced scenes and enabled outputs may change with animation.
            continue
        for obj in current.objects:
            if obj.hide_render:
                continue
            for mod in obj.modifiers:
                if not mod.show_render:
                    continue
                if mod.type == "NODES":
                    tree = mod.node_group
                    require(tree, "Missing geometry nodes", PREFLIGHT)
                    if any(n.bl_idname == "GeometryNodeSimulationOutput" for n in nodes(tree, set())):
                        bakes = list(getattr(mod, "bakes", ()))
                        require(bakes and all(getattr(b, "is_baked", False) for b in bakes),
                                "Unverified simulation: " + obj.name, PREFLIGHT)
                if mod.type == "FLUID" and mod.domain_settings:
                    require(bg_audit.fluid_cache_baked(mod.domain_settings), "Unbaked fluid", PREFLIGHT)
    if evaluated is not None:
        return scene
    for block in bpy.data.user_map():
        animation = getattr(block, "animation_data", None)
        if animation:
            require(all(d.driver.is_valid and
                        (d.driver.type != "SCRIPTED" or d.driver.is_simple_expression)
                        for d in animation.drivers if not d.mute), "Scripted or invalid driver: " + block.name, PREFLIGHT)
        if isinstance(block, (bpy.types.Material, bpy.types.World, bpy.types.Light)):
            for n in nodes(getattr(block, "node_tree", None), trees):
                require(n.type != "UNDEFINED" and n.bl_idname != "ShaderNodeScript",
                        "Missing plugin or script: " + n.name, PREFLIGHT)
    bpy.context.window.scene = scene
    return scene


def dimensions(scene):
    r = scene.render
    return [max(1, d * r.resolution_percentage // 100) for d in (r.resolution_x, r.resolution_y)]


def inventory(entry, folder=None):
    import bg_audit
    audit = bg_audit.audit(entry, package_root=folder, vram_profile=True)
    for problem in audit["issues"]:
        require(problem["severity"] != "FAIL", json.dumps(problem, ensure_ascii=False), PREFLIGHT)
    for ref in audit["references"]:
        require(not ref.get("cache_may_write"), "Writable cache: " + ref["resolved"], PREFLIGHT)
        require(not ref.get("missing_id"), "Missing dependency: " + ref["name"], PREFLIGHT)
        if folder and not ref.get("packed") and not ref.get("bundled_system_asset") and ref.get("raw"):
            require(common.inside(ref["resolved"], folder), "PATH_ESCAPE: " + ref["resolved"], PREFLIGHT)
    sims = audit["hygiene"]["unbakedSimulations"]
    require(not sims, "Unbaked simulations: " + str(sims), PREFLIGHT)
    return audit


def frozen(root, digest):
    import bg_packager
    folder = controlled(root / "input", root)
    try:
        bg_packager.check_tree(folder)
        return common.checked_manifest(folder, manifest_sha256=digest)["entry"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refusal(CHANGED, str(error)) from error


def prepare(bpy, root, job):
    import bg_audit
    import bg_packager
    source = Path(job["source"])
    target = controlled(root / "input", root)
    require(not target.exists(), "Unregistered input", CHANGED)
    original = common.snapshot_digest(source)
    audit = inventory(source)
    bg_audit._header_scene(source)
    scene = inspect_scene(bpy, job["spec"])
    name, size = scene.name, dimensions(scene)
    owners = {Path(p): common.snapshot_digest(Path(p)) for p in audit["owners"]}
    delivery = bg_packager.build(audit, target)
    require(not delivery["issues"], str(delivery["issues"]), PREFLIGHT)
    digest = common.sha256(target / common.MANIFEST)
    entry = frozen(root, digest)
    inventory(target / entry, target)
    bg_audit._header_scene(target / entry)
    copy = inspect_scene(bpy, job["spec"])
    require(copy.name == name and dimensions(copy) == size, "Prepared scene changed", PREFLIGHT)
    require(original == common.snapshot_digest(source) and
            all(d == common.snapshot_digest(p) for p, d in owners.items()), "Owner changed", CHANGED)
    for ref in audit["references"]:
        for row in ref["files"]:
            if row.get("sha256"):
                path = Path(row["real_path"])
                require(common.snapshot_digest(path).sha256 == row["sha256"] and
                        row.get("file_signature", list(common.file_signature(path.stat()))) ==
                        list(common.file_signature(path.stat())), "Dependency changed: " + str(path), CHANGED)
    return dict(entry=entry, manifestSha256=digest, sourceSha256=original.sha256, scene=name, size=size)


def device_code(spec):
    return "BATCH_EEVEE_HEADLESS_UNAVAILABLE" if spec["engine"] == "EEVEE" else "BATCH_DEVICE_UNAVAILABLE"


def devices(bpy, scene, selection, bind):
    backend, key = selection["backend"], selection["deviceId"]
    code = device_code(selection)
    try:
        if backend == "GRAPHICS":
            ids = ["BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"]
            for engine in ids if bpy.app.version >= (5, 0) else reversed(ids):
                try:
                    scene.render.engine = engine
                    if scene.render.engine == engine:
                        return [dict(engineId=engine, backend=backend, deviceId=None, label="EEVEE")]
                except (TypeError, RuntimeError):
                    continue
            raise Refusal(code, "No registered EEVEE engine")
        scene.render.engine = "CYCLES"
        if backend == "CPU":
            scene.cycles.device = "CPU"
            return [dict(engineId="CYCLES", backend=backend, deviceId=None, label="CPU")]
        require((backend == "METAL") == (sys.platform == "darwin"), backend, code)
        addons = bpy.context.preferences.addons
        if not addons.get("cycles"):
            import importlib.util
            module = importlib.util.find_spec("cycles")
            require(module and module.origin and common.inside(module.origin, bpy.utils.resource_path("LOCAL")),
                    "Missing built-in Cycles", code)
            bpy.ops.preferences.addon_enable(module="cycles")
        prefs = addons["cycles"].preferences
        prefs.compute_device_type = backend
        if hasattr(prefs, "get_devices_for_type"):
            prefs.get_devices_for_type(backend)
        else:
            prefs.refresh_devices()
        found = [d for d in prefs.devices if d.type == backend]
        if bind:
            for d in prefs.devices:
                d.use = False
            match = next((d for d in found if d.id == key), None)
            require(match, "Selected device not found", code)
            match.use = True
            scene.cycles.device = "GPU"
            require([d.id for d in prefs.devices if d.use] == [key] and prefs.compute_device_type == backend,
                    "GPU binding failed", code)
            found = [match]
        return [dict(engineId="CYCLES", backend=backend, deviceId=d.id, label=d.name) for d in found]
    except (TypeError, RuntimeError, AttributeError, KeyError, ImportError) as exc:
        raise Refusal(code, str(exc)) from exc


def check_png(f, size, depth, length):
    require(f.read(8) == b"\x89PNG\r\n\x1a\n", "PNG signature", BAD)
    first, compressed, ended = True, 0, False
    while True:
        count, kind = struct.unpack(">I4s", f.read(8))
        require(count <= min(0x7fffffff, length - f.tell() - 4), "PNG length", BAD)
        require((kind == b"IHDR") == first, "PNG header order", BAD)
        crc = zlib.crc32(kind)
        if first:
            require(count == 13, "IHDR size", BAD)
            data = f.read(count)
            require(data == struct.pack(">IIBBBBB", *size, depth, 6, 0, 0, 0), "PNG layout", BAD)
            crc = zlib.crc32(data, crc)
            first = False
        else:
            if kind == b"IDAT":
                require(not ended, "Nonconsecutive IDAT", BAD)
                compressed += count
            elif compressed:
                ended = True
            left = count
            while left:
                block = f.read(min(1 << 20, left))
                require(block, "Truncated PNG", BAD)
                crc = zlib.crc32(block, crc)
                left -= len(block)
        require(f.read(4) == struct.pack(">I", crc), "PNG CRC", BAD)
        if kind == b"IEND":
            require(not count and compressed and f.tell() == length, "PNG end", BAD)
            return


def check_exr(f, size, depth, length):
    require(f.read(4) == b"v/1\x01" and struct.unpack("<I", f.read(4))[0] in (2, 1026), "EXR version", BAD)
    attrs = {}
    for key, kind, data in common.exr_attributes(f):
        require(key not in attrs and f.tell() < 32 << 20, "EXR metadata", BAD)
        attrs[key] = (kind, data)
    w, h = size
    window = (b"box2i", struct.pack("<4i", 0, 0, w - 1, h - 1))
    require(attrs[b"dataWindow"] == attrs[b"displayWindow"] == window and
            attrs[b"compression"] == (b"compression", b"\x03") and
            attrs.get(b"type", (None, b"scanlineimage"))[1] == b"scanlineimage", "EXR windows or codec", BAD)
    kind, data = attrs[b"channels"]
    require(kind == b"chlist" and len(data) == 73 and data[-1] == 0, "EXR channels", BAD)
    for i, name in enumerate(b"ABGR"):
        channel, pixel_type, linear, sx, sy = struct.unpack_from("<2siB3xii", data, i * 18)
        require(channel == bytes([name, 0]) and pixel_type == depth // 16 and linear <= 1 and sx == sy == 1,
                "EXR RGBA type", BAD)
    count = (h + 15) // 16
    offsets = struct.unpack(f"<{count}Q", f.read(count * 8))
    lower = f.tell()
    for i, offset in sorted(enumerate(offsets), key=lambda row: row[1]):
        require(lower <= offset <= length - 8, "EXR offset", BAD)
        f.seek(offset)
        y, n = struct.unpack("<ii", f.read(8))
        lower = offset + 8 + n
        require(y == i * 16 and 0 < n <= w * min(16, h - y) * 4 * (depth // 8)
                and lower <= length, "EXR chunk", BAD)
    require(lower == length, "Unexpected EXR tail", BAD)


def structure(path, size, spec):
    try:
        require(path.is_file() and not common.reparse_point(path) and path.stat().st_nlink == 1, "Regular frame", BAD)
        with path.open("rb") as f:
            check = check_png if spec["format"] == "PNG" else check_exr
            check(f, size, spec["depth"], os.fstat(f.fileno()).st_size)
    except (OSError, ValueError, KeyError, struct.error, OverflowError) as exc:
        raise Refusal(BAD, str(exc)) from exc


def selected(spec, frame, retry=False):
    gate = spec["pixelGate"]
    total = (spec["end"] - spec["start"]) // spec["step"]
    index = (frame - spec["start"]) // spec["step"]
    return gate["mode"] == "all" or (gate["mode"] == "sampled" and
                                    (retry or index == total or index % gate["sampleEvery"] == 0))


def rows(path, size):
    w, h = size
    try:
        if os.getenv("BG_DISABLE_OIIO") == "1":
            raise ImportError
        import OpenImageIO as oiio
    except ImportError:
        require(w * h * 64 <= 1 << 30, "Fallback decode budget exceeded", "BATCH_FRAME_CHECK_UNAVAILABLE")
        pixels = common.read_rgba(path, raw=True)
        require(pixels.shape == (h, w, 4), "Decode dimensions", BAD)
        yield from pixels
        return
    config = oiio.ImageSpec()
    config.attribute("oiio:UnassociatedAlpha", 1)
    image = oiio.ImageInput.open(str(path), config)
    require(image, "Decode failed", BAD)
    try:
        for y in range(h):
            row = image.read_scanline(y, 0, oiio.FLOAT)
            require(row is not None and row.size == w * 4, "Unreadable scanline", BAD)
            yield row.reshape(w, 4)
    finally:
        image.close()


def pixel_gate(path, size, gate):
    total = magenta = black = 0
    try:
        import numpy as np
        for row in rows(path, size):
            require(np.isfinite(row).all(), "Non-finite pixel", BAD)
            valid = row[:, 3] > 0
            total += int(valid.sum())
            r, g, b = row[:, :3].T
            magenta += int((valid & (r >= .8) & (g <= .2) & (b >= .8)).sum())
            black += int((valid & (r == 0) & (g == 0) & (b == 0)).sum())
    except (MemoryError, ImportError, AttributeError, TypeError) as exc:
        raise Refusal("BATCH_FRAME_CHECK_UNAVAILABLE", str(exc)) from exc
    except (ValueError, RuntimeError, OSError) as exc:
        raise Refusal(BAD, str(exc)) from exc
    require(total, "No visible pixels", "BATCH_FRAME_TRANSPARENT")
    m, b = 100 * magenta / total, 100 * black / total
    require(m <= gate["magentaThresholdPct"], str(m), "BATCH_FRAME_MAGENTA")
    require(b < gate["blackThresholdPct"], str(b), "BATCH_FRAME_BLACK")
    return dict(domain="PNG_DISPLAY" if path.suffix == ".png" else "EXR_LINEAR", magentaPct=m, blackPct=b)


def stem(n):
    return "frame_" + ("-" if n < 0 else "") + f"{abs(n):06d}"


def configure(scene, path, spec):
    render = scene.render
    render.filepath = str(path)
    render.use_file_extension = True
    settings = render.image_settings
    settings.file_format = spec["format"]
    settings.color_mode = "RGBA"
    settings.color_depth = str(spec["depth"])
    if spec["format"] == "OPEN_EXR":
        settings.exr_codec = "ZIP"


def probe(bpy, req, attempt, result):
    scene = bpy.context.scene
    validate = req["operation"] == "validate"
    candidates = devices(bpy, scene, req, validate)
    if not validate:
        result["devices"] = candidates
        return
    code = device_code(req)
    try:
        target = controlled(attempt / "staging" / "probe.png", attempt)
        require(not target.exists(), "Existing probe", CONFLICT)
        scene.render.resolution_x = scene.render.resolution_y = 16
        scene.render.resolution_percentage = 100
        scene.cycles.samples = 1
        scene.cycles.use_denoising = False
        spec = dict(format="PNG", depth=8)
        configure(scene, target, spec)
        require(bpy.ops.render.render(write_still=True) == {"FINISHED"}, "Probe failed", code)
        structure(target, [16, 16], spec)
        result["device"] = candidates[0]
    except (Refusal, RuntimeError, OSError) as error:
        raise Refusal(code, str(error)) from error


class Events:
    def __init__(self, request):
        self.ids = {k: request[k] for k in ("schemaVersion", "jobId", "attemptId")}
        self.seq = 0
        self.frame = None
        self.lock = threading.Lock()
        self.cancelled = False

    def emit(self, stage, phase, message="", code=None):
        with self.lock:
            self.seq += 1
            common.event(stage, message or stage, **self.ids, seq=self.seq, frame=self.frame, phase=phase, code=code)

    @contextmanager
    def handlers(self, bpy):
        last = -float("inf")

        def callback(name):
            def heartbeat(*args):
                nonlocal last
                if name == "render_stats":
                    now = time.monotonic()
                    if now - last < 2:
                        return
                    last = now
                if name == "render_cancel":
                    self.cancelled = True
                self.emit("batch_heartbeat", "write" if name == "render_write" else "render", name)
            return heartbeat

        registered = []
        try:
            for name in ("render_init", "render_pre", "render_post", "render_write", "render_complete",
                         "render_cancel", "render_stats"):
                handlers, fn = getattr(bpy.app.handlers, name), callback(name)
                handlers.append(fn)
                registered.append((handlers, fn))
            yield
        finally:
            for handlers, fn in registered:
                if fn in handlers:
                    handlers.remove(fn)


def publish(root, attempt, req, path, size, pixels, events):
    final = root / "frames" / path.name
    controlled(path, root)
    with path.open("r+b") as f:
        os.fsync(f.fileno())
    digest = common.snapshot_digest(path)
    receipt = {k: req[k] for k in ("schemaVersion", "jobId", "attemptId", "jobSha256", "inputManifestSha256")}
    receipt.update(frame=events.frame, file="frames/" + path.name, bytes=digest.signature[0],
                   sha256=digest.sha256, size=size, pixels=pixels)
    atomic(attempt / "receipts" / (path.stem + ".json"), receipt, root)
    require(not os.path.lexists(final), "Existing output: " + final.name, CONFLICT)
    controlled(final, root)
    require(common.file_signature(path.stat()) == digest.signature, "Staging changed", BAD)
    os.replace(path, final)
    sync_dir(final.parent)
    events.emit("batch_frame_ready", "commit")


def wait_ack(attempt, req, frame, following):
    path = attempt / "acks" / (stem(frame) + ".json")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if os.path.lexists(path):
            ack = read(path, attempt)
            exact(ack, "jobId attemptId frame nextFrame")
            require(ack["jobId"] == req["jobId"] and ack["attemptId"] == req["attemptId"]
                    and integer(ack["frame"]) and ack["frame"] == frame, "Wrong ACK")
            if ack["nextFrame"] is None:
                return False
            require(integer(ack["nextFrame"]) and ack["nextFrame"] == following, "Unauthorized next frame")
            return True
        time.sleep(.05)
    return False


def render(bpy, root, attempt, req, job, entry, events, result):
    import bg_audit
    spec, frames = job["spec"], req["frames"]
    bg_audit._header_scene(root / "input" / entry)
    scene = inspect_scene(bpy, spec)
    size = dimensions(scene)
    device = devices(bpy, scene, spec, True)[0]
    require(device == req["device"], "Device changed", device_code(spec))
    result["device"] = device
    scene.render.use_persistent_data = len(frames) > 1 and spec["engine"] == "CYCLES"
    extension = ".png" if spec["format"] == "PNG" else ".exr"
    with events.handlers(bpy):
        events.emit("batch_ready", "startup")
        for i, frame in enumerate(frames):
            events.frame = frame
            retry = False
            state_file = root / "queue_state.json"
            if state_file.exists():
                state = read(state_file, root)
                row = next(x for x in state["frames"] if x["frame"] == frame)
                require(state["jobId"] == req["jobId"] and state["jobSha256"] == req["jobSha256"]
                        and state["active"]["attemptId"] == req["attemptId"] and row["status"] == "RUNNING"
                        and row["attemptId"] == req["attemptId"] and state["active"]["frame"] == frame
                        and state["active"]["chunk"] == frames and state["input"]["size"] == size
                        and state["input"]["scene"] == scene.name and state["input"]["entry"] == entry
                        and state["input"]["manifestSha256"] == req["inputManifestSha256"], "Frame not authorized")
                retry = row["attempts"] > 1
            path = controlled(attempt / "staging" / (stem(frame) + extension), root)
            require(not path.exists(), "Existing staging frame", CONFLICT)
            events.emit("batch_frame_start", "render")
            scene.frame_set(frame)
            inspect_scene(bpy, spec, evaluated=scene)
            require(dimensions(scene) == size and not scene.render.use_border and not scene.render.use_multiview
                    and scene.render.engine == device["engineId"] and (spec["engine"] != "CYCLES" or
                    scene.cycles.device == ("CPU" if spec["backend"] == "CPU" else "GPU")),
                    "Animated output settings", PREFLIGHT)
            configure(scene, path, spec)
            try:
                status = bpy.ops.render.render(write_still=True)
            except RuntimeError as error:
                code = "BATCH_OOM" if re.search(r"out of memory|allocat(?:ion|e).*fail", str(error), re.I) \
                    else "BATCH_RENDER_ABORTED"
                raise Refusal(code, str(error)) from error
            require(not events.cancelled and status == {"FINISHED"}, "Render cancelled", "BATCH_RENDER_ABORTED")
            events.emit("batch_heartbeat", "validate")
            structure(path, size, spec)
            pixels = pixel_gate(path, size, spec["pixelGate"]) if selected(spec, frame, retry) else None
            publish(root, attempt, req, path, size, pixels, events)
            following = frames[i + 1] if i + 1 < len(frames) else None
            if req["waitForAck"] and not wait_ack(attempt, req, frame, following):
                break


def run_worker(path):
    import bpy
    import bg_audit
    import bg_packager
    attempt, root = path.parent, path.parent.parent.parent
    try:
        require(path.is_absolute() and path.name == "request.json" and attempt.parent.name == "attempts"
                and ID.fullmatch(attempt.name) and ID.fullmatch(root.name), "Request path")
        req = read(path, root)
        local_volume(root)
        require(req["jobId"] == root.name and req["attemptId"] == attempt.name, "Request identity")
        require(not os.path.lexists(attempt / "attempt_result.json"), "Attempt reused")
    except Exception as exc:
        print("BATCH_REQUEST_INVALID:", exc, flush=True)
        return 2
    result = dict(schemaVersion=1, jobId=root.name, attemptId=attempt.name, ok=False, code=None,
                  detail=None, frame=None, prepared=None, device=None, devices=[])
    events = Events(result)
    phase = "startup"
    original = bg_audit.event, bg_packager.event
    try:
        try:
            job = read(root / "job.json", root)
            validate_request(bpy, root, req, job)
        except (ValueError, TypeError, AttributeError, KeyError, OSError) as error:
            raise Refusal(INVALID, str(error)) from error
        safe_settings(bpy)
        for directory in (attempt / "staging", attempt / "receipts", attempt / "acks", root / "frames"):
            controlled(directory, root).mkdir(exist_ok=True)
        bg_audit.event = bg_packager.event = lambda stage, msg, **kw: events.emit("batch_heartbeat", phase, msg)
        entry = frozen(root, req["inputManifestSha256"]) if req.get("inputManifestSha256") else None
        if req["mode"] == "prepare":
            try:
                result["prepared"] = prepare(bpy, root, job)
            except (ValueError, RuntimeError, FileNotFoundError) as error:
                raise Refusal(PREFLIGHT, str(error)) from error
        elif req["mode"] == "probe":
            with events.handlers(bpy):
                probe(bpy, req, attempt, result)
        else:
            phase = "render"
            render(bpy, root, attempt, req, job, entry, events, result)
        result["ok"] = True
    except Exception as error:
        if isinstance(error, Refusal):
            code = error.code
        else:
            traceback.print_exc()
            code = "BATCH_OOM" if isinstance(error, MemoryError) else (
                "BATCH_STATE_IO" if isinstance(error, OSError) else "BATCH_SCRIPT_ERROR")
        result.update(code=code, detail=str(error)[:4096], frame=events.frame)
        events.emit("batch_error", phase, result["detail"], code)
    finally:
        bg_audit.event, bg_packager.event = original
    atomic(attempt / "attempt_result.json", result, root)
    events.emit("batch_complete", "commit", code=result["code"])
    return 0 if result["ok"] else 2 if result["code"] in (INVALID, "BATCH_SCRIPT_ERROR") else 1
