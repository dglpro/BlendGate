# SPDX-License-Identifier: GPL-3.0-or-later
"""Static GPU-equivalent ledger. Never request evaluated geometry or an image buffer."""

from collections import defaultdict
from dataclasses import dataclass, replace
import os
from pathlib import Path
import re
import struct
import zlib

from bg_common import TILE_TOKENS, exr_attributes, tile_file

MAX_METADATA = 4 * 1024 * 1024
MAX_PACKED = 64 * 1024 * 1024
MAX_DIRECTORIES = 32
MAX_DIM = 65536
MAX_SAFE = (1 << 53) - 1
MAX_PLACEMENTS = 100_000
MAX_EDGES = 10_000
UNKNOWN = "VRAM_HEADER_UNKNOWN"
LIMIT = "VRAM_METADATA_LIMIT"
PARTIAL = "VRAM_GEOMETRY_PARTIAL"
EEVEE = {"BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "EEVEE"}


class ProbeError(ValueError):
    code = UNKNOWN


class MetadataLimit(ProbeError):
    code = LIMIT


def require(valid, message):
    if not valid:
        raise ProbeError(message)


@dataclass(frozen=True)
class Header:
    format: str
    width: int
    height: int
    types: tuple
    probe: str = "HEADER"
    sampling: tuple = ()

    def __post_init__(self):
        require(self.width > 0 and self.height > 0 and self.types, "Empty image or channel list")
        if max(self.width, self.height) > MAX_DIM:
            raise MetadataLimit("Image dimensions exceed 65536")


class Reader:
    """Random access to either a regular file or a borrowed encoded buffer."""

    def __init__(self, source):
        self.source = source
        self.size = len(source) if isinstance(source, memoryview) else os.fstat(source.fileno()).st_size
        self.pos = 0
        self.remaining = MAX_METADATA

    def check(self, offset, length):
        require(0 <= offset <= self.size and 0 <= length <= self.size - offset,
                "Metadata offset or length outside file")

    def read(self, length, offset=None):
        start = self.pos if offset is None else offset
        if length > self.remaining:
            raise MetadataLimit("Metadata exceeds 4 MiB")
        self.check(start, length)
        self.remaining -= length
        self.pos = start + length
        if isinstance(self.source, memoryview):
            return bytes(self.source[start:self.pos])
        self.source.seek(start)
        data = self.source.read(length)
        require(len(data) == length, "Truncated metadata")
        return data

    def unpack(self, fmt, offset=None):
        return struct.unpack(fmt, self.read(struct.calcsize(fmt), offset))


def _png(r):
    depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
    w = palette = 0
    transparent = False
    while True:
        length, tag = r.unpack(">I4s")
        r.check(r.pos, length + 4)
        require(w or tag == b"IHDR", "Missing PNG IHDR")
        if tag == b"IDAT":
            require(color != 3 or palette, "Missing PNG palette")
            channels = {0: 1, 2: 3, 3: 3, 4: 2, 6: 4}[color] + transparent
            return Header("PNG", w, h, ("UINT16" if depth == 16 else "UINT8",) * channels)
        data = r.read(length)
        require(r.unpack(">I")[0] == zlib.crc32(data, zlib.crc32(tag)), "Invalid PNG metadata CRC")
        if tag == b"IHDR":
            require(not w and length == 13, "Invalid PNG IHDR")
            w, h, depth, color, comp, filtering, interlace = struct.unpack(">IIBBBBB", data)
            require(w and h and depth in depths.get(color, ()) and not comp and not filtering and interlace < 2,
                    "Invalid PNG dimensions, depth or color type")
        elif tag == b"PLTE":
            require(not palette and color not in (0, 4) and 0 < length <= 768 and not length % 3,
                    "Invalid PNG palette")
            palette = length // 3
            require(color != 3 or palette <= 1 << depth, "Oversized PNG palette")
        elif tag == b"tRNS":
            require(not transparent and ((color == 3 and 0 < length <= palette)
                                         or length == {0: 2, 2: 6}.get(color)), "Invalid PNG transparency")
            transparent = True
        elif tag == b"acTL" or not tag[0] & 32:
            raise ProbeError("Animated PNG or unknown critical chunk")


def _jpeg(r):
    r.pos = 2
    while True:
        require(r.read(1) == b"\xff", "Invalid JPEG marker")
        marker = 255
        while marker == 255:
            marker = r.read(1)[0]
        require(marker not in (0, 0xd8, 0xd9, 0xda), "JPEG missing SOF")
        if marker == 1 or 0xd0 <= marker <= 0xd7:
            continue
        length, = r.unpack(">H")
        data = r.read(length - 2)
        if 0xc0 <= marker <= 0xcf and marker not in (0xc4, 0xc8, 0xcc):
            require(len(data) >= 6, "Short JPEG SOF")
            depth, h, w, channels = struct.unpack_from(">BHHB", data)
            require(depth == 8 and channels and len(data) == 6 + channels * 3, "Unsupported JPEG SOF")
            return Header("JPEG", w, h, ("UINT8",) * channels)


def _hdr(r):
    def line():
        data = bytearray()
        while (ch := r.read(1)) != b"\n":
            data.extend(ch)
        return data.rstrip(b"\r")

    r.pos = 0
    require(line() in (b"#?RADIANCE", b"#?RGBE"), "Invalid HDR signature")
    formats = []
    while (field := line()):
        if field.startswith(b"FORMAT="):
            formats.append(field)
    require(formats == [b"FORMAT=32-bit_rle_rgbe"], "Unknown Radiance format")
    match = re.fullmatch(rb"[+-]([XY])\s+(\d{1,10})\s+[+-]([XY])\s+(\d{1,10})", line())
    require(match and match[1] != match[3], "Invalid HDR resolution")
    axes = {match[1]: int(match[2]), match[3]: int(match[4])}
    return Header("HDR", axes[b"X"], axes[b"Y"], ("FLOAT32",) * 3)


def _tiff(r, order):
    def number(fmt, offset=None):
        return r.unpack(order + fmt, offset)[0]

    magic = number("H", 2)
    require(magic in (42, 43), "Invalid TIFF signature")
    big = magic == 43
    if big:
        require(r.unpack(order + "HH") == (8, 0), "Invalid BigTIFF offsets")
    count_fmt, ptr, inline = ("Q", "Q", 8) if big else ("H", "I", 4)
    directory = number(ptr)
    widths = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8,
              11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}
    seen = set()
    while directory:
        if len(seen) >= MAX_DIRECTORIES:
            raise MetadataLimit("More than 32 TIFF directories")
        require(directory >= (16 if big else 8) and directory not in seen, "Invalid TIFF directory")
        seen.add(directory)
        count = number(count_fmt, directory)
        r.check(r.pos, count * (4 + 2 * inline) + inline)
        tags = {}
        for _ in range(count):
            tag, kind, n = r.unpack(order + "HH" + ptr)
            value = r.read(inline)
            require(kind in widths and n and (big or kind < 16), "Invalid TIFF field")
            size = widths[kind] * n
            if size > inline:
                offset, = struct.unpack(order + ptr, value)
                r.check(offset, size)
                resume = r.pos
                value = r.read(size, offset)
                r.pos = resume
            if tag in (330, 34665, 34853, 40965):
                raise ProbeError("Unsupported nested TIFF directory")
            if tag not in (256, 257, 258, 262, 273, 277, 279, 324, 325, 338, 339):
                continue
            fmt = {1: "B", 3: "H", 4: "I", 16: "Q"}.get(kind)
            require(fmt and tag not in tags, "Invalid TIFF tag type or duplicate")
            if n > MAX_DIM and tag not in (273, 279, 324, 325):
                raise MetadataLimit("Too many TIFF samples")
            tags[tag] = struct.unpack_from(order + str(n) + fmt, value)
        directory = number(ptr)
        for offsets, sizes in ((273, 279), (324, 325)):
            if offsets in tags or sizes in tags:
                require(offsets in tags and sizes in tags and len(tags[offsets]) == len(tags[sizes]),
                        "Incomplete TIFF strip/tile index")
                for offset, size in zip(tags[offsets], tags[sizes]):
                    r.check(offset, size)
    require(len(seen) == 1, "Missing or multi-page TIFF directory")

    def scalar(tag, default=None):
        values = tags.get(tag, (default,))
        require(len(values) == 1 and values[0] is not None, "Invalid TIFF scalar")
        return values[0]

    channels = scalar(277, 1)
    require(channels > 0 and scalar(262, 1) in (0, 1, 2), "Unsupported TIFF layout")
    if channels > MAX_DIM:
        raise MetadataLimit("Too many TIFF samples")
    extra = tags.get(338, ())
    require(len(extra) < channels and all(x in (0, 1, 2) for x in extra), "Invalid TIFF ExtraSamples")
    bits = tags.get(258, (1,))
    formats = tags.get(339, (1,))
    require(len(bits) in (1, channels) and len(formats) in (1, channels), "Inconsistent TIFF sample counts")
    types = {(1, 8): "UINT8", (1, 16): "UINT16", (3, 16): "FLOAT16", (3, 32): "FLOAT32"}
    samples = tuple(types.get((formats[i % len(formats)], bits[i % len(bits)])) for i in range(channels))
    require(all(samples), "Unsupported TIFF sample type")
    return Header("TIFF", scalar(256), scalar(257), samples)


def _union(a, b):
    for x, y, right, top in (a, b):
        require(right >= x and top >= y, "Invalid image window")
    return tuple(max(a[i + 2], b[i + 2]) - min(a[i], b[i]) + 1 for i in (0, 1))


def _exr(r):
    version, = r.unpack("<I", 4)
    require(version & 255 in (1, 2) and not version & ~0x6ff, "Deep, multipart or unknown EXR version")
    attrs = {}
    for name, kind, data in exr_attributes(r):
        require(name not in attrs, "Duplicate EXR attribute")
        attrs[name] = (kind, data)

    def attr(name, kind):
        require(name in attrs and attrs[name][0] == kind, "Missing or invalid EXR " + name.decode())
        return attrs[name][1]

    if b"type" in attrs:
        require(attr(b"type", b"string") in (b"scanlineimage", b"tiledimage"), "Unsupported EXR part")
    if version & 0x200:
        tiles = attr(b"tiles", b"tiledesc")
        require(len(tiles) == 9 and not tiles[8] & 15 and all(struct.unpack_from("<II", tiles)),
                "Unsupported EXR tile layout")
    data = struct.unpack("<4i", attr(b"dataWindow", b"box2i"))
    display = struct.unpack("<4i", attr(b"displayWindow", b"box2i"))
    channels = attr(b"channels", b"chlist")
    names, types, sampling = set(), [], []
    pos = 0
    while pos < len(channels) and channels[pos]:
        end = channels.find(b"\0", pos, pos + 256)
        require(end > pos and end + 17 <= len(channels), "Truncated EXR channel")
        name = channels[pos:end]
        require(name not in names and b"." not in name, "Layered or duplicate EXR channel")
        names.add(name)
        kind, linear, sx, sy = struct.unpack_from("<iB3xii", channels, end + 1)
        require(kind in (1, 2) and linear <= 1 and sx >= 1 and sy >= 1, "Unsupported EXR channel")
        types.append("FLOAT16" if kind == 1 else "FLOAT32")
        sampling.append((sx, sy))
        pos = end + 17
    require(channels[pos:] == b"\0", "Invalid EXR channel terminator")
    header = Header("OPEN_EXR", *_union(data, display), tuple(types), sampling=tuple(sampling))
    # The index is metadata. Validate its pointed-to chunk headers and encoded spans
    # without consuming the first byte of any scanline/tile payload.
    compression, = struct.unpack("B", attr(b"compression", b"compression"))
    lines = (1, 1, 1, 16, 32, 16, 32, 32, 32, 256, 256, 32)
    require(compression < len(lines), "Unknown EXR compression")
    w, h = data[2] - data[0] + 1, data[3] - data[1] + 1
    if version & 0x200:
        tw, th = struct.unpack_from("<II", tiles)
        count = ((w + tw - 1) // tw) * ((h + th - 1) // th)
        prefix = 16
    else:
        count = (h + lines[compression] - 1) // lines[compression]
        prefix = 4
    index = r.read(count * 8)
    lower = r.pos
    for offset, in struct.iter_unpack("<Q", index):
        require(offset >= lower, "EXR chunk overlaps header or index")
        length, = r.unpack("<I", offset + prefix)
        r.check(r.pos, length)
    return header


def parse_header(r):
    signature = r.read(8)
    try:
        if signature == b"\x89PNG\r\n\x1a\n":
            return _png(r)
        if signature.startswith(b"\xff\xd8"):
            return _jpeg(r)
        if signature[:2] in (b"II", b"MM"):
            return _tiff(r, "<" if signature[:2] == b"II" else ">")
        if signature.startswith(b"\x76\x2f\x31\x01"):
            return _exr(r)
        if signature.startswith(b"#?"):
            return _hdr(r)
    except struct.error as error:
        raise ProbeError("Invalid metadata length") from error
    except ValueError as error:
        if isinstance(error, ProbeError):
            raise
        raise ProbeError(str(error)) from error
    raise ProbeError("Unsupported image signature")


def packed_header(packed):
    if not 0 <= packed.size <= MAX_PACKED:
        raise MetadataLimit("Packed payload exceeds 64 MiB")
    with memoryview(packed.data) as payload:
        require(payload.nbytes == packed.size, "Truncated packed payload")
        return parse_header(Reader(payload))


# Only use recognized metadata readers; never ask OIIO to autodetect an arbitrary file.
_EXTENSIONS = {"PNG": {".png"}, "JPEG": {".jpg", ".jpeg"}, "TIFF": {".tif", ".tiff"},
               "OPEN_EXR": {".exr"}, "HDR": {".hdr"}}
_OIIO_TYPES = {"uint8": "UINT8", "uint16": "UINT16", "half": "FLOAT16", "float": "FLOAT32"}


def probe_file(path):
    path = Path(path)
    with path.open("rb") as stream:
        header = parse_header(Reader(stream))
    if (os.environ.get("BG_DISABLE_OIIO") == "1" or path.suffix.casefold() not in _EXTENSIONS[header.format]
            or any(s != (1, 1) for s in header.sampling)):
        return header
    try:
        import OpenImageIO as oiio
    except (ImportError, OSError):
        return header
    handle = oiio.ImageInput.open(str(path))
    if not handle:
        raise ProbeError("OIIO could not open the image header")
    try:
        spec = handle.spec()
        require(not spec.deep and spec.depth == 1 and spec.nchannels == len(header.types),
                "Unexpected OIIO channel layout")
        data = (spec.x, spec.y, spec.x + spec.width - 1, spec.y + spec.height - 1)
        full = (spec.full_x, spec.full_y, spec.full_x + spec.full_width - 1, spec.full_y + spec.full_height - 1)
        types = tuple(_OIIO_TYPES.get(str(t)) for t in (spec.channelformats or (spec.format,) * spec.nchannels))
        require(all(types) and sorted(header.types) == sorted(types)
                and _union(data, full) == (header.width, header.height), "OIIO metadata disagrees with header")
        return replace(header, probe="OIIO")
    finally:
        handle.close()


def texture_cost(header, half, engine):
    """Model full decoded channels, including subsampled channels, before vector padding."""
    storage, bpc = (("UNORM8", 1) if all(t == "UINT8" for t in header.types)
                    else ("FLOAT16", 2) if half is True else ("FLOAT32", 4))
    w, h = header.width, header.height
    levels = max(w, h).bit_length() if engine in EEVEE else 1
    pixels = sum(max(1, w >> i) * max(1, h >> i) for i in range(levels))
    cost = pixels * ((len(header.types) + 3) // 4) * 4 * bpc
    if cost > MAX_SAFE:
        raise MetadataLimit("Texture exceeds JSON safe integer range")
    return storage, cost


def packed_blocks(image):
    if getattr(image, "is_missing", False):
        return
    files = getattr(image, "packed_files", ())
    found = False
    for entry in files:
        if entry.packed_file:
            found = True
            yield entry.filepath, entry.tile_number, entry.packed_file
    if not found and getattr(image, "source", None) != "TILED":
        block = getattr(image, "packed_file", None)
        if block:
            yield image.filepath, None, block


def texture_row(image, ref, role, engine, gap):
    tiled = image.source == "TILED"
    blocks = defaultdict(list)
    for _, number, block in packed_blocks(image):
        blocks[number if tiled else None].append(block)
    ids = (sorted(set(ref["tiles_declared"]) | set(ref["tiles_by_uv"]) | set(blocks)) if tiled else [None])
    files = {file.get("tile"): file for file in ref["files"]}
    path = Path(ref["lexical"])
    units = []
    if not ids or (tiled and ref["limits"]):
        gap(UNKNOWN, ref["ref_id"], "Incomplete UDIM coverage: " + "; ".join(ref["limits"]))
    for number in ids:
        unit = dict(tile=number, packed=number in blocks, size=None, channels=None, sourceTypes=[],
                    storage=None, probe="NONE", estimatedBytes=None)
        units.append(unit)
        try:
            single = image.source in ("FILE", "TILED") or (image.source == "GENERATED" and number in blocks)
            require(single and image.type not in ("MULTILAYER", "RENDER_RESULT"),
                    "Unsupported image source or layout: " + image.source)
            if number in blocks:
                require(len(blocks[number]) == 1, "Ambiguous packed image views")
                header = packed_header(blocks[number][0])
            else:
                require(not tiled or any(token in path.name for token in TILE_TOKENS), "Missing UDIM template")
                source = tile_file(path, number) if tiled else path
                require(source.is_file(), "Image file missing")
                header = probe_file(source)
            storage, cost = texture_cost(header, getattr(image, "use_half_precision", False), engine)
            unit.update(size=[header.width, header.height], channels=len(header.types), sourceTypes=list(header.types),
                        storage=storage, probe=header.probe, estimatedBytes=cost)
            if not ref.get("dimensions"):
                ref.update(dimensions=unit["size"], format=header.format)
            if number in files:
                files[number].update(dimensions=unit["size"], format=header.format)
        except (OSError, ValueError, RuntimeError) as error:
            gap(getattr(error, "code", UNKNOWN), ref["ref_id"], f"{image.name} [{number}]: {error}")
    if role == "NORMAL" and (not units or any(u["channels"] not in (3, 4) for u in units)):
        role = "UNKNOWN_CONSERVATIVE"
    return dict(refId=ref["ref_id"], role=role, tiles=units)


KEEP = "UNKNOWN_CONSERVATIVE"
HEIGHT = "DISPLACEMENT_HEIGHT"
ENV = "HDRI_ENV"
COLOR = "HERO_COLOR"
SCALAR = "DATA_SCALAR"
NORMAL = "NORMAL"
_SHADER = "SHADER"
_COLORS = {"Base Color", "Emission Color", "Coat Tint", "Specular Tint", "Sheen Tint"}
_SCALARS = {"Metallic", "Roughness", "Diffuse Roughness", "Coat Roughness", "Specular IOR Level",
            "Coat Weight", "Subsurface Weight", "Transmission Weight", "Sheen Weight", "Anisotropic"}
_COLOR_SPACES = {"sRGB", "Linear", "Linear Rec.709", "Linear Rec.2020", "ACEScg", "ACES2065-1",
                 "Display P3", "Linear DCI-P3 D65", "Linear FilmLight E-Gamut"}


def combine_roles(roles):
    for priority in (HEIGHT, ENV):
        if priority in roles:
            return priority
    return next(iter(roles)) if len(roles) == 1 else KEEP


def _consumer(node, socket, downstream):
    kind = node.bl_idname
    if kind in ("ShaderNodeDisplacement", "ShaderNodeVectorDisplacement") or (
            kind == "ShaderNodeBump" and socket == "Height"):
        return HEIGHT
    if downstream in (HEIGHT, ENV, KEEP):
        return downstream
    if kind == "ShaderNodeBsdfPrincipled":
        if socket in _COLORS:
            return COLOR
        if socket in _SCALARS:
            return SCALAR
        if socket in ("Normal", "Coat Normal"):
            return _SHADER
    if kind in ("ShaderNodeBsdfDiffuse", "ShaderNodeBsdfGlossy", "ShaderNodeEmission", "ShaderNodeBackground"):
        return {"Color": COLOR, "Roughness": SCALAR, "Normal": _SHADER}.get(socket, KEEP)
    if kind in ("ShaderNodeMixShader", "ShaderNodeAddShader"):
        return _SHADER if socket in ("Shader", "Shader_001") else SCALAR if socket == "Fac" else KEEP
    if kind == "ShaderNodeNormalMap" and socket == "Color" and node.space == "TANGENT":
        return NORMAL
    if kind == "ShaderNodeBump" and socket == "Normal":
        return _SHADER
    return KEEP


def _image_role(node, output, purpose, world):
    if node.bl_idname == "ShaderNodeTexEnvironment" or world:
        return ENV
    if purpose == HEIGHT:
        return HEIGHT
    if node.bl_idname != "ShaderNodeTexImage" or output != "Color":
        return KEEP
    space = node.image.colorspace_settings.name
    if purpose == COLOR and space in _COLOR_SPACES:
        return COLOR
    if purpose in (NORMAL, SCALAR) and space == "Non-Color":
        return purpose
    return KEEP


def tree_images(tree):
    """Conservative candidates for procedural graphs and interrupted traces."""
    stack, seen = [tree], set()
    while stack:
        tree = stack.pop()
        if not tree or tree in seen:
            continue
        seen.add(tree)
        for node in tree.nodes:
            image = getattr(node, "image", None)
            if image:
                yield image
            for socket in node.inputs:
                if socket.type == "IMAGE" and getattr(socket, "default_value", None):
                    yield socket.default_value
            if getattr(node, "node_tree", None):
                stack.append(node.node_tree)


def trace_roles(tree, *, world=False, engine="CYCLES", gap=None):
    """Follow linked inputs backwards. A group instance stack is part of every visit key."""
    roles = defaultdict(set)
    if tree is None:
        return roles
    output = "ShaderNodeOutputWorld" if world else "ShaderNodeOutputMaterial"
    target = "CYCLES" if engine == "CYCLES" else "EEVEE" if engine in EEVEE else "ALL"
    roots = [n for n in tree.nodes if n.bl_idname == output and n.is_active_output]
    roots = [n for n in roots if n.target == target] or [n for n in roots if n.target == "ALL"]
    pending, seen = [], set()

    def enqueue(inputs, context, purpose, identifier=None):
        for socket in inputs:
            if (identifier is None or socket.identifier == identifier) and socket.is_linked and socket.enabled:
                pending.append((socket, context, purpose))

    for root in roots:
        for socket in root.inputs:
            purpose = HEIGHT if socket.identifier == "Displacement" else _SHADER
            enqueue((socket,), (), purpose)
    edges = 0
    while pending:
        socket, context, purpose = pending.pop()
        key = (socket, context, purpose)
        if key in seen:
            continue
        seen.add(key)
        for link in socket.links:
            if not link.is_valid or link.is_muted or not link.from_socket.enabled:
                continue
            edges += 1
            if edges > MAX_EDGES:
                for image in tree_images(tree):
                    roles[image].add(KEEP)
                if gap:
                    gap(LIMIT, None, f"{tree.name}: shader trace exceeds 10000 edges")
                return roles
            node = link.from_node
            kind, identifier = node.bl_idname, link.from_socket.identifier
            if node.mute:
                for bypass in node.internal_links:
                    if bypass.to_socket == link.from_socket:
                        enqueue((bypass.from_socket,), context, purpose)
            elif kind == "NodeReroute":
                enqueue(node.inputs, context, purpose)
            elif kind == "NodeGroupInput" and context:
                enqueue(context[-1].inputs, context[:-1], purpose, identifier)
            elif kind == "ShaderNodeGroup" and node.node_tree:
                if node in context:
                    for image in tree_images(tree):
                        roles[image].add(KEEP)
                    if gap:
                        gap(UNKNOWN, None, f"{tree.name}: recursive shader group")
                    return roles
                for out in node.node_tree.nodes:
                    if out.bl_idname == "NodeGroupOutput" and out.is_active_output:
                        enqueue(out.inputs, context + (node,), purpose, identifier)
            elif kind in ("ShaderNodeSeparateRGB", "ShaderNodeSeparateColor"):
                rgb = getattr(node, "mode", "RGB") == "RGB" and identifier in ("R", "G", "B", "Red", "Green", "Blue")
                enqueue(node.inputs, context, purpose if purpose == HEIGHT or (rgb and purpose == SCALAR) else KEEP)
            else:
                if getattr(node, "image", None):
                    roles[node.image].add(_image_role(node, identifier, purpose, world))
                for incoming in node.inputs:
                    enqueue((incoming,), context, _consumer(node, incoming.identifier, purpose))
    return roles


def placements(layer, gap):
    """Walk direct layer membership once, then independently expand each collection instance."""
    pending = [(layer.layer_collection, True, frozenset(), set())]
    count = 0
    while pending:
        branch, direct, ancestors, seen = pending.pop()
        if direct and branch.exclude:
            continue
        collection = branch.collection if direct else branch
        if collection.hide_render:
            continue
        if collection in ancestors:
            gap(PARTIAL, None, f"{collection.name}: collection instance cycle")
            continue
        trail = ancestors | {collection}
        pending.extend((child, direct, trail, seen) for child in branch.children)
        for obj in collection.objects:
            if obj.hide_render or obj in seen:
                continue
            seen.add(obj)
            if obj.type in ("CAMERA", "SPEAKER", "LIGHT_PROBE", "ARMATURE", "LATTICE"):
                continue
            if obj.type == "EMPTY" and obj.instance_type != "COLLECTION":
                continue
            count += 1
            if count > MAX_PLACEMENTS:
                gap(PARTIAL, None, "Scene exceeds 100000 placements")
                return
            if obj.instance_type == "COLLECTION" and obj.instance_collection:
                pending.append((obj.instance_collection, False, trail, set()))
            if obj.type != "EMPTY" and (obj.instance_type == "NONE" or getattr(obj, "show_instancer_for_render", True)):
                yield obj


def mesh_cost(mesh, levels, cycles):
    v, e, f, loops = len(mesh.vertices), len(mesh.edges), len(mesh.polygons), len(mesh.loops)
    u, k = len(mesh.uv_layers), len(mesh.color_attributes)
    if levels:
        for _ in range(levels):
            v, e, f, loops = v + e + f, 2 * e + loops, loops, 4 * loops
            if max(v, e, f, loops) > MAX_SAFE:
                raise MetadataLimit("Subdivision exceeds JSON safe integer range")
        triangles = 2 * f
    else:
        triangles = sum(max(0, p.loop_total - 2) for p in mesh.polygons)
    cost = 24 * v + (8 + 8 * u + 16 * k) * loops + 8 * f + (44 if cycles else 12) * triangles
    if cost > MAX_SAFE:
        raise MetadataLimit("Mesh exceeds JSON safe integer range")
    return triangles, cost


# The rest may generate, delete or change topology. An unknown modifier is never assumed static.
_DEFORM = {"ARMATURE", "CAST", "CORRECTIVE_SMOOTH", "CURVE", "HOOK", "LAPLACIANDEFORM",
           "LAPLACIANSMOOTH", "LATTICE", "MESH_DEFORM", "SHRINKWRAP", "SIMPLE_DEFORM", "SMOOTH",
           "SURFACE_DEFORM", "WARP", "WAVE", "WEIGHTED_NORMAL", "NORMAL_EDIT", "UV_WARP", "UV_PROJECT"}


def geometry_mode(obj, modifiers, render):
    if obj.type != "MESH" or obj.data is None or getattr(obj.data, "is_missing", False):
        return "BASE_ONLY", 0, obj.type
    subs = [mod for mod in modifiers if mod.type == "SUBSURF"]
    other = [mod.type for mod in modifiers if mod.type not in _DEFORM and mod.type != "SUBSURF"]
    if other or len(subs) > 1 or obj.instance_type in {"VERTS", "FACES"} or getattr(obj, "particle_systems", ()):
        return "BASE_ONLY", 0, ", ".join(other) or "procedural instances or stacked subdivision"
    for slot in obj.material_slots:
        material = slot.material
        method = getattr(material, "displacement_method", getattr(getattr(material, "cycles", None),
                                                                  "displacement_method", "BUMP"))
        if method in ("DISPLACEMENT", "BOTH"):
            return "BASE_ONLY", 0, "material displacement"
    if not subs:
        return "STATIC", 0, None
    if (getattr(subs[0], "use_adaptive_subdivision", False)
            or getattr(getattr(obj, "cycles", None), "use_adaptive_subdivision", False)):
        return "BASE_ONLY", 0, "adaptive subdivision"
    levels = subs[0].render_levels
    if render.use_simplify:
        levels = min(levels, render.simplify_subdivision_render)
    return "SUBSURF", levels, None


def _mesh_row(obj, key, modifiers, render, gap):
    mode, levels, reason = geometry_mode(obj, modifiers, render)
    if reason:
        gap(PARTIAL, None, f"{key}: {reason}")
    triangles = cost = None
    if obj.type == "MESH" and obj.data and not getattr(obj.data, "is_missing", False):
        try:
            triangles, cost = mesh_cost(obj.data, levels, render.engine == "CYCLES")
        except MetadataLimit as error:
            gap(LIMIT, None, f"{key}: {error}")
    return dict(key=key, mode=mode, placements=0, triangles=triangles, estimatedBytes=cost)


def unavailable():
    return dict(schemaVersion=1, model="bg-vram-1", scene="", viewLayer="", frame=0, engine="",
                coverage="UNAVAILABLE", textureBytes=None, meshBytes=None, instanceBytes=None,
                knownBytes=None, textures=[], meshes=[], gaps=[])


def subtotal(values, label, gap):
    total = 0
    applicable = known = False
    for value in values:
        applicable = True
        if value is not None:
            known = True
            total += value
            if total > MAX_SAFE:
                gap(LIMIT, None, label + " exceeds JSON safe integer range")
                return None
    return total if known or not applicable else None


def profile(scene, layer, owner_of, reference_for):
    """Finish RNA work before the dependency audit opens another owner file."""
    result = unavailable()
    render = scene.render
    result.update(scene=scene.name, viewLayer=layer.name, frame=scene.frame_current, engine=render.engine)
    roles, meshes = defaultdict(set), {}
    visited, materials, gaps = set(), set(), set()
    by_object = {}

    def gap(code, ref_id, detail):
        if (code, ref_id, detail) not in gaps:
            gaps.add((code, ref_id, detail))
            result["gaps"].append(dict(code=code, refId=ref_id, detail=detail))

    def shader(block, world=False):
        if block and block.node_tree and block not in materials:
            materials.add(block)
            uses = trace_roles(block.node_tree, world=world, engine=render.engine, gap=gap)
            for image, consumers in uses.items():
                roles[image].update(consumers)

    def procedural(tree):
        for image in tree_images(tree):
            roles[image].add(KEEP)

    if render.engine not in EEVEE | {"CYCLES"}:
        gap(PARTIAL, None, f"{render.engine}: unmodeled engine; using base estimates")
    shader(scene.world, world=True)
    shader(getattr(layer, "material_override", None))
    for obj in placements(layer, gap):
        if obj in visited:
            if obj in by_object:
                by_object[obj]["placements"] += 1
            continue
        visited.add(obj)
        if obj.type == "LIGHT":
            procedural(getattr(obj.data, "node_tree", None))
            continue
        mods = [mod for mod in obj.modifiers if mod.show_render]
        for slot in obj.material_slots:
            shader(slot.material)
        for mod in mods:
            for name in ("texture", "mask_texture"):
                image = getattr(getattr(mod, name, None), "image", None)
                if image:
                    roles[image].add(HEIGHT if mod.type == "DISPLACE" and name == "texture" else KEEP)
            if getattr(mod, "image", None):
                roles[mod.image].add(KEEP)
            if mod.type == "NODES":
                procedural(mod.node_group)
                for value in mod.values():
                    if getattr(getattr(value, "bl_rna", None), "identifier", "") == "Image":
                        roles[value].add(KEEP)
        separate = (obj.type != "MESH" or not obj.data or mods or obj.instance_type != "NONE"
                    or any(slot.link == "OBJECT" for slot in obj.material_slots)
                    or getattr(obj, "override_library", None) or getattr(obj.data, "override_library", None))
        block = obj if separate else obj.data
        key = f"{owner_of(block)}|{'Object' if separate else 'Mesh'}|{block.name}"
        if key not in meshes:
            meshes[key] = _mesh_row(obj, key, mods, render, gap)
        by_object[obj] = meshes[key]
        meshes[key]["placements"] += 1

    for image, consumers in roles.items():
        ref = reference_for(image)
        result["textures"].append(texture_row(image, ref, combine_roles(consumers), render.engine, gap))
    result["textures"].sort(key=lambda row: row["refId"])
    result["meshes"] = sorted(meshes.values(), key=lambda row: row["key"])
    costs = [unit["estimatedBytes"] for row in result["textures"] for unit in row["tiles"]]
    result["textureBytes"] = subtotal(costs or ([None] if roles else []), "Textures", gap)
    result["meshBytes"] = subtotal((row["estimatedBytes"] for row in meshes.values()), "Meshes", gap)
    count = sum(row["placements"] for row in meshes.values())
    result["instanceBytes"] = count * (192 if render.engine == "CYCLES" else 128)
    applicable = []
    if roles:
        applicable.append(result["textureBytes"])
    if meshes:
        applicable.extend((result["meshBytes"], result["instanceBytes"]))
    result["knownBytes"] = subtotal(applicable, "Known subtotal", gap)
    result["coverage"] = "PARTIAL" if gaps else "COMPLETE_FOR_MODEL"
    return result
