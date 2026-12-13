# SPDX-License-Identifier: GPL-3.0-or-later
"""Isolated texture conversion and publication of visually verified delivery copies."""

from collections import Counter
import hashlib
import os
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
from uuid import uuid4
import zlib

import numpy as np

from bg_common import (MANIFEST, TILE_TOKENS, _png_chunk, blender_relative, checked_manifest, event,
                       exr_attributes, file_signature, inside, load_json, package_options, portable_parts,
                       reparse_point, sha256, status_of, tile_file, write_json)
import bg_vram as v

CAPS = {
    "conservative": {v.COLOR: 8192, v.NORMAL: 4096, v.SCALAR: 4096},
    "balanced": {v.COLOR: 4096, v.NORMAL: 2048, v.SCALAR: 2048},
    "aggressive": {v.COLOR: 2048, v.NORMAL: 1024, v.SCALAR: 1024},
}
MAX_WORKING = 1 << 30
INFO = {"TEXOPT_PROTECTED_ROLE", "TEXOPT_SOURCE_UNSUPPORTED", "TEXOPT_NOT_OVERSIZE"}
UNSUPPORTED = "TEXOPT_SOURCE_UNSUPPORTED"
PRECISION = "TEXOPT_PRECISION_GUARD"
INCOMPLETE = "TEXOPT_UDIM_INCOMPLETE"
PACK = "TEXOPT_PACK_GUARD"
STAGE = "TEXOPT_STAGE_INVALID"
UNAVAILABLE = "TEXOPT_VERIFY_UNAVAILABLE"
VISUAL = "TEXOPT_VISUAL_REJECTED"


class Guard(ValueError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


def check(ok, code, detail):
    if not ok:
        raise Guard(code, detail)


def backend():
    if os.environ.get("BG_DISABLE_OIIO") != "1":
        try:
            import OpenImageIO
            return OpenImageIO
        except (ImportError, OSError):
            pass
    return None


def dimensions(sizes, cap):
    # Exact half-up rounding of d * cap / longest; never round each tile's scale.
    longest = max(max(size) for size in sizes)
    scale = min(cap, longest)
    return [[max(1, (2 * d * scale + longest) // (2 * longest)) for d in size] for size in sizes]


def memory_check(size, target):
    # Float RGBA, codec/Blender buffers, filter, transfer function and area workspace.
    w, h = size
    tw, th = target
    check(48 * w * h + 64 * tw * th <= MAX_WORKING, "TEXOPT_MEMORY_LIMIT",
          "Source, destination and working buffers exceed 1 GiB")


def _area_axis(array, length, axis):
    """Integrate piecewise-constant samples over exact output pixel footprints."""
    n = array.shape[axis]
    if length == n:
        return array
    rows = np.moveaxis(array, axis, 0)
    result = np.empty((length, *rows.shape[1:]), np.float32)
    for i in range(length):
        start, stop = i * n, (i + 1) * n
        a, b = start // length, (stop - 1) // length
        value = rows[a] * ((a + 1) * length - start)
        if b > a + 1:
            value += rows[a + 1:b].sum(axis=0, dtype=np.float64) * length
        result[i] = (value + rows[b] * (stop - b * length)) / n
    return np.moveaxis(result, 0, axis)


def resize(array, target, oiio):
    w, h = target
    if oiio is None:
        return _area_axis(_area_axis(array, w, 1), h, 0)
    buf = oiio.ImageBuf(np.ascontiguousarray(array, dtype=np.float32))
    dst = oiio.ImageBuf(oiio.ImageSpec(w, h, array.shape[-1], oiio.FLOAT))
    check(oiio.ImageBufAlgo.resize(dst, buf, "triangle"), PRECISION, dst.geterror())
    return dst.get_pixels(oiio.FLOAT).reshape(h, w, array.shape[-1])


def filter_pixels(array, target, role, space, alpha, oiio=None):
    """Input and output are unmodified file sample conventions, never display-transformed."""
    check(np.isfinite(array).all(), PRECISION, "Non-finite source samples")
    check(alpha in {"NONE", "PREMUL", "STRAIGHT", "CHANNEL_PACKED"}, PRECISION, "Unknown alpha mode")
    c = array.shape[-1]
    color = slice(0, 1 if c <= 2 else 3)
    srgb = role == v.COLOR and space == "sRGB"
    straight = role == v.COLOR and c in (2, 4) and alpha == "STRAIGHT"
    if role == v.COLOR:
        check(space in {"sRGB", "Linear", "Linear Rec.709"}, PRECISION, "Unconfirmed color transform")
        if srgb:
            for start in range(0, len(array), 64):
                rgb = array[start:start + 64, :, color]
                rgb[:] = np.where(rgb <= .04045, rgb / 12.92, ((rgb + .055).clip(min=0) / 1.055) ** 2.4)
        if straight:
            array[..., color] *= array[..., -1:]
    else:
        check(role in (v.NORMAL, v.SCALAR) and space == "Non-Color", PRECISION, "Expected Non-Color")
        if role == v.NORMAL:
            check(c in (3, 4), PRECISION, "Normal map requires RGB")
            array[..., :3] *= 2
            array[..., :3] -= 1

    out = resize(array, target, oiio)
    rgb = out[..., color]
    degenerate = 0
    if role == v.NORMAL:
        length = np.linalg.norm(rgb, axis=2)
        zero = length < 1e-6
        degenerate = int(zero.sum())
        np.divide(rgb, length[..., None], out=rgb, where=~zero[..., None])
        rgb[zero] = (0, 0, 1)
        rgb[:] = .5 * rgb + .5
    elif role == v.COLOR:
        if straight:
            a = out[..., -1:]
            np.divide(rgb, a, out=rgb, where=a != 0)
            rgb[a[..., 0] == 0] = 0
        if srgb:
            rgb[:] = np.where(rgb <= .0031308, 12.92 * rgb, 1.055 * rgb.clip(min=0) ** (1 / 2.4) - .055)
    check(np.isfinite(out).all(), PRECISION, "Non-finite filtered samples")
    return out, degenerate


def _png_write(path, array, depth, color_chunks):
    h, w, channels = array.shape
    color = {1: 0, 2: 4, 3: 2, 4: 6}[channels]
    ihdr = struct.pack(">IIBBBBB", w, h, depth, color, 0, 0, 0)
    encoder = zlib.compressobj()
    with path.open("xb") as stream:
        stream.write(b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr))
        for tag, payload in color_chunks:
            stream.write(_png_chunk(tag, payload))
        for row in array:
            encoded = np.rint(row.clip(0, 1) * ((1 << depth) - 1)).astype(">u2" if depth == 16 else "u1")
            block = encoder.compress(b"\0" + encoded.tobytes())
            if block:
                stream.write(_png_chunk(b"IDAT", block))
        stream.write(_png_chunk(b"IDAT", encoder.flush()) + _png_chunk(b"IEND", b""))


def png_metadata(path):
    # The bounded M1 header parser has already checked offsets and chunk CRCs.
    with path.open("rb") as stream:
        r = v.Reader(stream)
        r.pos = 8
        chunks = []
        while True:
            length, tag = r.unpack(">I4s")
            if tag == b"IDAT":
                return chunks
            data = r.read(length)
            r.read(4)
            if tag == b"IHDR":
                check(data[8] in (8, 16) and data[9] != 3, UNSUPPORTED, "Indexed or low-bit PNG")
            check(tag not in {b"iCCP", b"tRNS", b"cICP"}, PRECISION, "Custom PNG profile or transparency")
            if tag == b"gAMA":
                check(int.from_bytes(data, "big") in (45455, 45454, 100000), PRECISION, "Non-standard PNG gamma")
            if tag in {b"sRGB", b"gAMA", b"cHRM"}:
                chunks.append((tag, data))


def exr_layout(path):
    with path.open("rb") as stream:
        r = v.Reader(stream)
        _, flags = r.unpack("<II")
        check(not flags & 0x1a00, UNSUPPORTED, "Only single-part scanline EXR is supported")
        attrs = {name: payload for name, _, payload in exr_attributes(r)}
    window = struct.unpack("<4i", attrs[b"dataWindow"])
    check(window[:2] == (0, 0) and attrs[b"dataWindow"] == attrs[b"displayWindow"],
          UNSUPPORTED, "Cropped or offset EXR")
    channels = attrs[b"channels"]
    types = {}
    pos = 0
    while channels[pos]:
        end = channels.index(0, pos)
        kind, _, sx, sy = struct.unpack_from("<iB3xii", channels, end + 1)
        check((sx, sy) == (1, 1), UNSUPPORTED, "Subsampled EXR")
        types[channels[pos:end].decode("ascii")] = kind
        pos = end + 17
    check(set(types) in (set("RGB"), set("RGBA")) and len(set(types.values())) == 1,
          UNSUPPORTED, "Non-standard EXR channels")
    return types, attrs.get(b"chromaticities"), attrs[b"compression"]


def _oi_read(path, oiio):
    config = oiio.ImageSpec()
    config.attribute("oiio:UnassociatedAlpha", 1)
    image = oiio.ImageBuf(str(path), 0, 0, config)
    check(image.read(0, 0, True, oiio.FLOAT), PRECISION, image.geterror())
    spec = image.spec()
    check(spec.get_int_attribute("Orientation", 1) == 1, UNSUPPORTED, "Non-default orientation")
    check(not any(attr.name == "ICCProfile" for attr in spec.extra_attribs),
          PRECISION, "Embedded ICC profile")
    channels = tuple(spec.channelnames)
    check(channels in (("Y",), ("Y", "A"), ("R",), ("R", "A"), tuple("RGB"), tuple("RGBA")),
          UNSUPPORTED, "Special color channels")
    if path.suffix.lower() in {".tif", ".tiff"}:
        check(spec.get_int_attribute("tiff:PhotometricInterpretation", 2) in (1, 2),
              UNSUPPORTED, "Special TIFF channels")
    return image.get_pixels(oiio.FLOAT).reshape(spec.height, spec.width, -1), channels


def _bpy_read(path, header):
    import bpy

    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        image.colorspace_settings.name = "Non-Color"
        image.alpha_mode = "CHANNEL_PACKED"
        image.reload()
        w, h = image.size
        check((w, h) == (header.width, header.height), PRECISION, "Unexpected decoded image size")
        check(header.types[0] == "UINT8" or image.is_float, PRECISION, "High bit depth lost at decode")
        values = np.empty(w * h * 4, np.float32)
        image.pixels.foreach_get(values)
        rgba = values.reshape(h, w, 4)[::-1]
        channels = len(header.types)
        return np.ascontiguousarray(rgba[..., ::3] if channels == 2 else rgba[..., :channels])
    finally:
        bpy.data.images.remove(image)


def _bpy_exr(path, values, depth):
    import bpy

    h, w, c = values.shape
    scene = bpy.data.scenes.new("BlendGate EXR encode")
    image = bpy.data.images.new("BlendGate source", width=w, height=h, alpha=c == 4, float_buffer=True)
    try:
        scene.view_settings.view_transform = "Raw"
        fmt = scene.render.image_settings
        fmt.file_format = "OPEN_EXR"
        fmt.color_mode = "RGBA" if c == 4 else "RGB"
        fmt.color_depth = str(depth)
        fmt.exr_codec = "ZIP"
        image.colorspace_settings.name = "Non-Color"
        image.alpha_mode = "CHANNEL_PACKED"
        rgba = np.ones((h, w, 4), np.float32)
        rgba[..., :c] = values[::-1]
        image.pixels.foreach_set(rgba.ravel())
        image.save_render(str(path), scene=scene)
    finally:
        bpy.data.images.remove(image)
        bpy.data.scenes.remove(scene)


def _oi_write(path, values, header, names, chroma, oiio):
    h, w, c = values.shape
    dtype = {"UINT8": oiio.UINT8, "UINT16": oiio.UINT16, "FLOAT16": oiio.HALF, "FLOAT32": oiio.FLOAT}
    spec = oiio.ImageSpec(w, h, c, dtype[header.types[0]])
    spec.channelnames = names
    if header.format == "OPEN_EXR":
        spec.attribute("compression", "zip")
        if chroma is not None:
            spec.attribute("chromaticities", oiio.TypeDesc("float[8]"), struct.unpack("<8f", chroma))
    elif header.format == "JPEG":
        spec.attribute("CompressionQuality", 95)
        spec.attribute("compression", "jpeg:95")
    else:
        spec.attribute("compression", "zip")
        spec.attribute("oiio:UnassociatedAlpha", 1)
    writer = oiio.ImageOutput.create(str(path))
    check(writer and writer.open(str(path), spec), PRECISION, "Cannot initialize encoder")
    try:
        check(writer.write_image(np.ascontiguousarray(values)), PRECISION, writer.geterror())
    finally:
        check(writer.close(), PRECISION, "Cannot finalize image")


def convert_tile(source, dest, size, role, space, alpha, oiio):
    header = v.probe_file(source)
    fmt, types = header.format, header.types
    memory_check((header.width, header.height), size)
    check(not dest.exists() and not dest.is_symlink(), STAGE, "Target already exists")
    check(len(set(types)) == 1 and len(types) <= 4, UNSUPPORTED, "Mixed precision or special channels")
    allowed = {"PNG": ("UINT8", "UINT16"), "JPEG": ("UINT8",), "TIFF": ("UINT8", "UINT16"),
               "OPEN_EXR": ("FLOAT16", "FLOAT32")}
    check(types[0] in allowed.get(fmt, ()) and source.suffix.lower() in v._EXTENSIONS[fmt],
          UNSUPPORTED, "Unsupported container or sample type")
    check(oiio or fmt not in ("TIFF", "JPEG"), UNSUPPORTED, "JPEG/TIFF encoding requires OpenImageIO")
    png = png_metadata(source) if fmt == "PNG" else None
    layout = exr_layout(source) if fmt == "OPEN_EXR" else None
    if oiio:
        data, names = _oi_read(source, oiio)
    else:
        data = _bpy_read(source, header)
    check(data.shape == (header.height, header.width, len(types)), PRECISION, "Decoded channel mismatch")
    out, count = filter_pixels(data, size, role, space, alpha, oiio)
    del data
    depth = int(types[0][-2:]) if types[0] != "UINT8" else 8
    if fmt == "PNG":
        _png_write(dest, out, depth, png)
    elif oiio:
        _oi_write(dest, out, header, names, layout[1] if layout else None, oiio)
    else:
        _bpy_exr(dest, out, depth)
    result = v.probe_file(dest)
    check((result.format, result.types, result.width, result.height) == (fmt, types, *size),
          PRECISION, "Encoded size, channels or precision changed")
    if layout:
        check(exr_layout(dest) == (*layout[:2], b"\x03"), PRECISION, "EXR channel, chromaticity or ZIP mismatch")
    if png is not None:
        check(png_metadata(dest) == png, PRECISION, "PNG color metadata changed")
    back = _oi_read(dest, oiio)[0] if oiio else _bpy_read(dest, result)
    check(back.shape == out.shape and np.isfinite(back).all(), PRECISION, "Invalid encoded samples")
    if fmt != "JPEG":
        if layout:
            expected = out.astype(np.float16).astype(np.float32) if depth == 16 else out
            check(np.allclose(expected, back, rtol=2e-6, atol=1e-7), PRECISION, "EXR linear values changed")
        else:
            check(np.max(np.abs(out - back)) <= .501 / ((1 << depth) - 1) + 1e-6,
                  PRECISION, "Integer channel readback mismatch")
    return count


def plan_group(ref, texture, preset, oiio):
    units, role = texture["tiles"], texture["role"]
    check(role not in (v.HEIGHT, v.ENV), "TEXOPT_PROTECTED_ROLE", "Protected environment or height input")
    check(role != v.KEEP, "TEXOPT_ROLE_UNKNOWN", "Unconfirmed or conflicting consumers")
    check(ref["source"] in ("FILE", "TILED"), UNSUPPORTED, "Only still textures can be optimized")
    filename = Path(ref["raw"].removeprefix("//"))
    suffix = filename.suffix.lower()
    check(suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".exr"}, UNSUPPORTED,
          "Unsupported file format")
    check(oiio or suffix in {".png", ".exr"}, UNSUPPORTED, "JPEG/TIFF requires OpenImageIO")
    if ref["source"] == "TILED":
        template = filename.name
        check(sum(template.count(token) for token in TILE_TOKENS) == 1 and units and not ref["limits"],
              INCOMPLETE, "Missing or ambiguous tile template or UV coverage")
        check(len({u["packed"] for u in units}) == 1 and all(u["size"] for u in units),
              INCOMPLETE, "Mixed packing or unreadable tiles")
        check(len({tuple(u["sourceTypes"]) for u in units}) == 1, INCOMPLETE, "Incompatible tile layouts")
        check(set(ref["tiles_declared"]) == {u["tile"] for u in units}, INCOMPLETE, "Undeclared UDIM tile")
    check(units and all(u["size"] for u in units), PACK if ref["packed"] else UNSUPPORTED,
          "Cannot establish original image precision")
    sizes = [u["size"] for u in units]
    targets = dimensions(sizes, CAPS[preset][role])
    check(targets != sizes, "TEXOPT_NOT_OVERSIZE", "Already within preset cap")
    for src, dst in zip(sizes, targets):
        memory_check(src, dst)
    return targets


def _local_image(name):
    import bpy

    matches = [image for image in bpy.data.images if image.library is None and image.name == name]
    check(len(matches) == 1 and not matches[0].override_library and not matches[0].is_missing, PACK,
          "Cannot safely identify local image or override")
    return matches[0]


def _blocks(image, tiled):
    rows = list(v.packed_blocks(image))
    blocks = {number if tiled else None: block for _, number, block in rows}
    check(len(rows) == len(blocks), PACK, "Duplicate packed tile or view")
    return blocks


def _check_binding(image, raw, space, alpha, expected, packed):
    tiled = image.source == "TILED"
    check(image.filepath.replace("\\", "/") == raw and image.colorspace_settings.name == space and image.alpha_mode == alpha,
          PACK, "Binding, color space or alpha mode changed")
    if tiled:
        check({tile.number for tile in image.tiles} == set(expected), PACK, "Tile IDs changed")
    blocks = _blocks(image, tiled)
    check(set(blocks) == (set(expected) if packed else set()), PACK, "Packed tile set changed")
    for tile, (digest, header) in expected.items():
        if packed:
            block = blocks[tile]
            check(block.size <= v.MAX_PACKED, PACK, "Encoded tile exceeds packed cap")
            with memoryview(block.data) as payload:
                check(hashlib.sha256(payload).hexdigest() == digest, PACK, "Packed digest mismatch")
                check(v.parse_header(v.Reader(payload)) == header, PACK, "Packed header changed")


def _encode_group(root, image, ref, targets, item, oiio, scratch):
    """Prepare every tile without modifying the owner. Discard scratch on any exception."""
    import bpy

    tiled, packed = image.source == "TILED", ref["packed"]
    blocks = _blocks(image, tiled)
    space, alpha = image.colorspace_settings.name, image.alpha_mode
    check(not image.is_dirty and image.source == ref["source"] and image.filepath == ref["raw"],
          PACK, "Dirty or stale image binding")
    check(space == ref["colorspace"], PRECISION, "Color space changed in delivered owner")
    if item["role"] == v.COLOR and os.environ.get("OCIO"):
        standard = Path(bpy.utils.system_resource("DATAFILES")) / "colormanagement" / "config.ocio"
        check(standard.is_file() and Path(os.environ["OCIO"]).resolve() == standard.resolve(),
              PRECISION, "Custom OCIO configuration")
    check(not getattr(image, "use_multiview", False), UNSUPPORTED, "Multi-view images are unsupported")
    check(set(blocks) == ({t["tile"] for t in item["tiles"]} if packed else set()), PACK, "Packing mismatch")
    filename = Path(image.filepath.removeprefix("//"))
    template = next((s for s in TILE_TOKENS if s in filename.name), None)
    suffix = filename.suffix
    name = "tex_" + item["refId"] + ("." + template if tiled else "") + suffix
    inputs = {row.get("tile"): row for row in ref["files"]}
    staged = scratch / "encoded"
    staged.mkdir()
    expected, count = {}, 0
    for tile, target in zip(item["tiles"], targets):
        number = tile["tile"]
        dest = tile_file(staged / name, number) if tiled else staged / name
        if packed:
            block = blocks[number]
            check(0 < block.size <= v.MAX_PACKED, PACK, "Packed tile exceeds budget")
            src = scratch / dest.name
            with memoryview(block.data) as encoded:
                with src.open("xb") as stream:
                    stream.write(encoded)
        else:
            src = Path(inputs[number]["real_path"])
            check(inside(src, root) and not reparse_point(src) and sha256(src) == inputs[number]["sha256"],
                  STAGE, "Unverified or changed input tile")
        count += convert_tile(src, dest, target, item["role"], space, alpha, oiio)
        if packed:
            check(dest.stat().st_size <= v.MAX_PACKED, PACK, "Encoded tile exceeds packed cap")
        with dest.open("rb") as stream:
            expected[number] = (sha256(dest), v.parse_header(v.Reader(stream)))
    return name, space, alpha, expected, count


def _replace_group(root, owner, ref, item, targets, oiio, mapping, obsolete):
    """No changes before all encodes pass. After rebinding, any error rejects the entire private tree."""
    from bg_audit import _header_scene
    from bg_packager import save_copy

    _header_scene(owner)
    image = _local_image(ref["name"])
    packed = ref["packed"]
    with TemporaryDirectory(dir=root.parent, prefix=".encode-") as tmp:
        scratch = Path(tmp)
        try:
            name, space, alpha, expected, count = _encode_group(root, image, ref, targets, item, oiio, scratch)
        except Guard:
            raise
        except (ValueError, RuntimeError, OSError, struct.error, MemoryError) as error:
            code = "TEXOPT_MEMORY_LIMIT" if isinstance(error, MemoryError) else PRECISION
            raise Guard(code, f"Tile conversion failed: {error}") from error
        family = root / "assets" / ("texopt_" + item["refId"])
        check(inside(family, root) and not family.exists(), STAGE, "Invalid texture destination")
        family.parent.mkdir(exist_ok=True)
        (scratch / "encoded").rename(family)
    try:
        raw = blender_relative(family / name, owner)
        image.filepath = raw
        if packed:
            image.unpack(method="REMOVE")
            image.filepath = raw
        image.colorspace_settings.name = space
        image.alpha_mode = alpha
        image.reload()
        if packed:
            check(not image.is_dirty, PACK, "Refusing to pack a dirty buffer")
            image.pack()
        _check_binding(image, raw, space, alpha, expected, packed)
        temp = owner.with_name(f".texopt-{uuid4().hex}.blend")
        save_copy(temp)
        os.replace(temp, owner)
        if packed:
            files = {tile_file(family / name, n) if n is not None else family / name for n in expected}
            check(not reparse_point(family) and inside(family, root) and set(family.iterdir()) == files,
                  STAGE, "Unexpected packed staging entries")
            for path in files:
                check(not reparse_point(path) and path.is_file(), STAGE, "Unexpected packed staging entry")
                path.unlink()
            family.rmdir()
        _header_scene(owner)
        _check_binding(_local_image(ref["name"]), raw, space, alpha, expected, packed)
    except (RuntimeError, ValueError, OSError, KeyError) as error:
        raise Guard(STAGE, f"Cannot reconcile saved owner {owner.name}: {error}") from error
    owner_rel = owner.relative_to(root).as_posix()
    rows = [m for m in mapping["references"] if m.get("package_owner") == owner_rel
            and m["kind"] == "IMAGE" and m["name"] == ref["name"]]
    if packed:
        row = dict(kind="IMAGE", name=ref["name"], owner=owner_rel, package_owner=owner_rel,
                   original=ref["raw"], resolved=ref["raw"], package=owner_rel, files=[])
        mapping["references"].append(row)
    else:
        check(len(rows) == 1, STAGE, "Ambiguous owner mapping")
        row = rows[0]
        row["package"] = (family / name).relative_to(root).as_posix()
    row.update(rewritten=raw, ref_id=item["refId"])
    for tile, target in zip(item["tiles"], targets):
        number = tile["tile"]
        path = tile_file(family / name, number) if number is not None else family / name
        if not packed:
            old_path = tile["packagePath"]
            matches = [f for f in row["files"] if f["package"] == old_path]
            check(len(matches) == 1 and sha256(path) == expected[number][0], STAGE, "Asset mapping mismatch")
            obsolete.add(old_path)
            matches[0]["package"] = tile["packagePath"] = path.relative_to(root).as_posix()
        tile["after"] = target
    item.update(status="RESIZED", backend="OIIO" if oiio else "BPY_NUMPY", degenerateNormals=count)


def _rewrite(root, inventory, mapping, optimization, findings, candidate_ids):
    from bg_audit import identify, issue
    from bg_packager import check_tree

    oiio = backend()
    refs = {ref["ref_id"]: ref for ref in inventory["references"]}
    obsolete = set()
    for texture in inventory["vramProfile"]["textures"]:
        ref = refs[texture["refId"]]
        owner = Path(ref["owner"])
        check(inside(owner, root) and owner.is_file(), STAGE, "Unresolved image owner")
        final_owner = root.parent / "package" / owner.relative_to(root)
        published_id = identify({"owner": str(final_owner), "name": ref["name"], "kind": "IMAGE"})["ref_id"]
        candidate_ids[published_id] = ref["ref_id"]
        paths = {f.get("tile"): Path(f["real_path"]).relative_to(root).as_posix() for f in ref["files"]
                 if f["exists"] and inside(f["real_path"], root)}
        item = dict(refId=published_id, role=texture["role"], status="KEPT", backend=None, code=None,
                    degenerateNormals=0, tiles=[dict(tile=u["tile"], before=u["size"], after=u["size"],
                                                    packagePath=paths.get(u["tile"])) for u in texture["tiles"]])
        optimization["items"].append(item)
        try:
            targets = plan_group(ref, texture, optimization["preset"], oiio)
            check_tree(root)
            event("package", "正在处理交付副本贴图", path=ref["name"])
            _replace_group(root, owner, ref, item, targets, oiio, mapping, obsolete)
        except Guard as error:
            if error.code == STAGE:
                raise
            item["code"] = error.code
            findings.append(issue(error.code, "INFO" if error.code in INFO else "WARN", ref,
                                  detail=str(error), ref_id=published_id))
    return obsolete


def _prune(root, inventory, mapping, obsolete):
    """Only remove known previous image assets after a complete owner inventory."""
    refs = inventory["references"]
    if any(ref["kind"] == "OTHER" or ref.get("limits") for ref in refs):
        return
    # Purging may have removed a local orphan with the same name as a linked ID.
    # Its pre-purge mapping is not a consumer of the shared source file.
    live = _identity(inventory, root)
    mapping["references"] = [
        row for row in mapping["references"] if row["kind"] != "IMAGE"
        or (row["package_owner"], row["kind"], row["name"]) in live
    ]
    used = {Path(f["real_path"]).resolve() for ref in refs for f in ref["files"]}
    used.update((root / f["package"]).resolve() for row in mapping["references"] for f in row.get("files", []))
    for old in obsolete:
        path = root.joinpath(*portable_parts(old))
        check(inside(path, root / "assets") and not reparse_point(path), STAGE, "Invalid previous asset")
        if path.resolve() not in used:
            path.unlink()


def _measure(root, inventory):
    profile = inventory["vramProfile"]
    return dict(vramBytes=profile["knownBytes"], coverage=profile["coverage"],
                diskBytes=sum(p.stat().st_size for p in root.rglob("*") if p.is_file()))


def _comparable(entry):
    import bpy
    from bg_audit import _header_scene, sequence_strips

    scene = _header_scene(entry)
    tree = getattr(scene, "compositing_node_group", None) or getattr(scene, "node_tree", None)
    check(not (scene.render.use_compositing and tree and tree.nodes), UNAVAILABLE,
          "Compositing is disabled in the sampling worker")
    check(not (scene.render.use_sequencer and list(sequence_strips(scene))), UNAVAILABLE,
          "Sequencer output cannot verify material changes")
    check(scene.camera and scene.render.engine in v.EEVEE | {"CYCLES"}, UNAVAILABLE,
          "Missing camera or unsupported render engine")
    for obj in scene.objects:
        if obj.hide_render:
            continue
        for mod in obj.modifiers:
            if mod.show_render and mod.type in {"CLOTH", "SOFT_BODY", "PARTICLE_SYSTEM", "FLUID", "DYNAMIC_PAINT"}:
                raise Guard(UNAVAILABLE, "Dynamic simulation cannot be verified by sparse frames")
    trees = [m.node_tree for m in (*bpy.data.materials, *bpy.data.worlds) if m.node_tree]
    for tree in [*trees, *bpy.data.node_groups]:
        for node in tree.nodes:
            check(node.bl_idname not in ("ShaderNodeShaderToRGB", "GeometryNodeSimulationOutput")
                  and not (node.bl_idname in ("ShaderNodeOutputMaterial", "ShaderNodeOutputWorld")
                           and node.is_active_output and node.target == "EEVEE"),
                  UNAVAILABLE, "Engine-specific shader or dynamic node simulation")


def gate(acceptance, out, options, verification):
    """An unavailable comparison, even one with a good single render, cannot pass."""
    from bg_verify import AB_LIMITS, select_frames

    renders = acceptance["renders"]
    delivery = acceptance["delivery_audit"]
    frames = acceptance["selected_frames"]
    required, _ = select_frames(delivery["geometry"], [], 5, delivery["scene_meta"]["frame_step"])
    check(not acceptance["visual_skipped"] and frames and set(required) <= set(frames), UNAVAILABLE,
          "Missing required first, middle or last sample")
    for role in ("baseline", "delivery"):
        run = renders.get(role, {})
        check(run.get("exit_code") == 0 and not run.get("failure")
              and [r["frame"] for r in run["frames"]] == frames, UNAVAILABLE, f"Incomplete {role} render")
        check(not any(w.get("references") for w in run.get("warnings", [])), UNAVAILABLE,
              f"Missing resource during {role} render")
    failures = []
    for original, row in zip(renders["baseline"]["frames"], renders["delivery"]["frames"]):
        check(original["size"] == row["size"] == list(options["resolution"]) and row.get("baseline") == original["image"],
              UNAVAILABLE, "Unpaired or mismatched frame")
        for file in (original["image"], row["image"], row["heatmap_path"]):
            path = Path(file)
            check(inside(path, out) and path.is_file() and not reparse_point(path) and path.stat().st_size,
                  UNAVAILABLE, "Missing or invalid A/B evidence")
        check("exceeded" in row and all(key in row and 0 <= row[key] <= 100 for key in AB_LIMITS),
              UNAVAILABLE, "Invalid or missing A/B metrics")
        relative = Path(row["heatmap_path"]).relative_to(out).as_posix()
        portable_parts(relative)
        verification["frames"].append(dict(frame=row["frame"], heatmap_path=relative,
                                           **{key: row[key] for key in AB_LIMITS}))
        failed = [key for key, limit in AB_LIMITS.items() if key in row["exceeded"] or row[key] > limit]
        if original["black_percent"] >= 99.5 or row["black_percent"] >= 99.5:
            failed.append("black")
        if failed:
            failures.append(f"F{row['frame']}: {', '.join(failed)}")
    check(not failures, VISUAL, "; ".join(failures))
    check(status_of(acceptance["issues"]) != "FAIL", VISUAL, "Acceptance failed")
    verification["status"] = "PASS"


def _guard_inventory(inventory, label):
    check(status_of(inventory["issues"]) != "FAIL", STAGE, f"{label}: failed dependency audit")
    check(inventory.get("vramProfile", {}).get("coverage") != "UNAVAILABLE", STAGE, f"{label}: unavailable ledger")


def _identity(inventory, root):
    return {(Path(r["owner"]).relative_to(root).as_posix(), r["kind"], r["name"])
            for r in inventory["references"] if r["kind"] in ("IMAGE", "LIBRARY")}


def _same_structure(a, b):
    for field in ("frame_start", "frame_end", "frame_step", "camera_name", "color_management", "render_engine"):
        check(a["scene_meta"][field] == b["scene_meta"][field], STAGE, f"Changed scene setting: {field}")
    check(a["vramProfile"]["frame"] == b["vramProfile"]["frame"], STAGE, "Changed snapshot frame")
    def mesh_inventory(record):
        return Counter((row["key"].rsplit("|", 2)[-1], row["mode"], row["placements"], row["triangles"],
                        row["estimatedBytes"]) for row in record["vramProfile"]["meshes"])
    check(mesh_inventory(a) == mesh_inventory(b), STAGE, "Changed static mesh inventory")


def _result(acceptance, optimization, source, mapping, options):
    issues = acceptance["issues"]
    return dict(textureOptimization=optimization, source_audit=source, audit=acceptance["delivery_audit"],
                acceptance=acceptance, issues=issues, status=status_of(issues), mapping=mapping,
                render_options=options, **package_options(acceptance.get("manifest")))


def _options(options):
    w, h = options["resolution"]
    return {**options, "samples": max(24, options["samples"]), "resolution": (max(w, 640), max(h, 360)),
            "max_frames": max(5, options["max_frames"]), "magenta_threshold": min(.1, options["magenta_threshold"]),
            "pixel_threshold": min(.5, options["pixel_threshold"])}


def optimize(entry, out, args, options):
    from bg_audit import audit, issue
    from bg_packager import MAPPING, build, check_tree, reseal
    from bg_verify import compare_geometry, verify

    base, root, public = out / ".unoptimized", out / ".candidate", out / "package"
    verification = dict(status="NOT_RUN", baseline="unoptimized_package", frames=[])
    opt = dict(schemaVersion=1, preset=args.texture_preset, status="REJECTED",
               before=dict(vramBytes=None, diskBytes=0, coverage="UNAVAILABLE"), after=None,
               items=[], verification=verification)
    source = audit(entry, vram_profile=True)
    findings, mapping, candidate_ids = [], {"references": []}, {}
    acceptance = None
    current = source
    try:
        check(source["vramProfile"]["coverage"] != "UNAVAILABLE", STAGE, "Source could not be opened")
        package = build(source, base, args.ascii, purge_orphans=args.purge_orphans, farm_safe=args.farm_safe)
        findings.extend(package["issues"])
        check_tree(base)
        original = Path(package["entry"])
        checked_manifest(base, selected_entry=original, preverified_manifest=package["manifest"])
        before = current = audit(original, package_root=base, vram_profile=True)
        opt["before"] = _measure(base, before)
        _same_structure(source, before)
        check(not any(i["code"] in {"PATH_ESCAPE", "LIBRARY_MISSING", "VERSION_INCOMPATIBLE"}
                      for i in before["issues"]), STAGE, "Cannot safely open delivery owners")
        shutil.copytree(base, root)
        check_tree(root)
        candidate = root / original.relative_to(base)
        checked_manifest(root, selected_entry=candidate, preverified_manifest=package["manifest"])
        mapping = load_json(root / MAPPING)
        current = audit(candidate, package_root=root, vram_profile=True)
        _same_structure(before, current)
        obsolete = _rewrite(root, current, mapping, opt, findings, candidate_ids)
        _guard_inventory(before, "baseline")
        _guard_inventory(current, "candidate")
        check(status_of(findings) != "FAIL", STAGE, "Packaging failed")
        resized = any(i["status"] == "RESIZED" for i in opt["items"])
        if resized:
            current = audit(candidate, package_root=root, vram_profile=True)
            _guard_inventory(current, "rewritten candidate")
            _same_structure(before, current)
            check(_identity(before, base) == _identity(current, root), STAGE, "Changed owner or reference set")
            _prune(root, current, mapping, obsolete)
            manifest = reseal(root, candidate, mapping, package["manifest"])
            options = _options(options)
        else:
            manifest = package["manifest"]
        check_tree(root)
        checked_manifest(root, selected_entry=candidate, preverified_manifest=manifest)
        opt["after"] = _measure(root, current)
        if resized:
            _comparable(original)
            _comparable(candidate)
        reference = audit(original, package_root=base)
        _guard_inventory(reference, "baseline geometry")
        check(not any(ref.get("cache_may_write") for ref in reference["references"]), UNAVAILABLE,
              "Render could write a simulation cache")
        acceptance = verify(candidate, root, out, options, reference, initial_issues=findings,
                            preverified_manifest=manifest, strict_ab=resized)
        acceptance["delivery_audit"]["vramProfile"] = current["vramProfile"]
        check(not compare_geometry(reference["geometry"], acceptance["delivery_audit"]["geometry"]),
              STAGE, "Changed evaluated geometry")
        if resized:
            gate(acceptance, out, options, verification)
        check(status_of(acceptance["issues"]) != "FAIL", STAGE, "Delivery failed ordinary verification")
        check_tree(base)
        check_tree(root)
        checked_manifest(base, selected_entry=original, preverified_manifest=package["manifest"])
        checked_manifest(root, selected_entry=candidate, preverified_manifest=manifest)
        check(file_signature(entry.stat()) == tuple(source["entry_signature"]), STAGE, "Source changed")
        for ref in source["references"]:
            for row in ref["files"]:
                if row.get("file_signature"):
                    check(file_signature(Path(row["real_path"]).stat()) == tuple(row["file_signature"]),
                          STAGE, "Source dependency changed")
        check(not public.exists() and not public.is_symlink() and not reparse_point(out), STAGE,
              "Unsafe publication path")
        os.rename(root, public)
        try:
            # Reference IDs include the owner path. Refresh them under the published name.
            final_entry = public / candidate.name
            final = audit(final_entry, package_root=public)
            final_header = audit(final_entry, package_root=public, vram_profile=True)
            final["vramProfile"] = final_header["vramProfile"]
            _guard_inventory(final, "published delivery")
            check(_measure(public, final) == opt["after"], STAGE, "Published totals differ")
            check(not compare_geometry(reference["geometry"], final["geometry"]), STAGE, "Published geometry differs")
            by_id = {r["refId"]: r for r in final["vramProfile"]["textures"]}
            for item in opt["items"]:
                row = by_id.get(item["refId"])
                check(row and row["role"] == item["role"] and
                      [(t["tile"], t["size"]) for t in row["tiles"]] ==
                      [(t["tile"], t["after"]) for t in item["tiles"]], STAGE, "Published tile reconciliation failed")
            checked_manifest(public, selected_entry=final_entry, preverified_manifest=manifest)
        except Exception:
            os.rename(public, root)
            raise
        acceptance.update(package_root=str(public), delivery_audit=final)
        for finding in acceptance["issues"]:
            for field in ("path", "owner"):
                if finding.get(field) and inside(finding[field], root):
                    finding[field] = str(public / Path(finding[field]).relative_to(root))
        opt["status"] = "APPLIED" if resized else "SKIPPED"
    except (Guard, RuntimeError, ValueError, OSError, KeyError, TypeError, MemoryError) as error:
        # Nothing was published. Evidence and decisions must point at the private owner IDs.
        for item in opt["items"]:
            item["refId"] = candidate_ids[item["refId"]]
        for row in [*findings, *mapping["references"]]:
            if row.get("ref_id") in candidate_ids:
                row["ref_id"] = candidate_ids[row["ref_id"]]
        code = error.code if isinstance(error, Guard) else STAGE
        if verification["status"] != "PASS" and code in (UNAVAILABLE, VISUAL):
            verification["status"] = "FAIL"
        if acceptance is None:
            acceptance = dict(delivery_audit=current, package_root=str(root), source_geometry=None, manifest=None,
                              issues=[*findings, *current["issues"]], renders={}, selected_frames=[],
                              unselected_missing_frames=[], visual_skipped=True, visual_skip_reason=str(error))
        acceptance["issues"].append(issue(code, "FAIL", detail=str(error)))
    return _result(acceptance, opt, source, mapping["references"], options)
