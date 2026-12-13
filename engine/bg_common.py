# SPDX-License-Identifier: GPL-3.0-or-later
"""BlendGate engine primitives. Original MIT-licensed code retained under its MIT terms."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import struct
import sys
import tempfile
from threading import Lock
from typing import NamedTuple
import zlib

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".exr", ".hdr", ".tif", ".tiff", ".tga",
                    ".webp", ".bmp", ".psd", ".dds"}
VOLUME_EXTENSIONS = {".vdb"}
CACHE_EXTENSIONS = {".abc", ".usd", ".usda", ".usdc", ".usdz", ".mdd", ".pc2",
                    ".bphys", ".uni", ".vdb"}

PROGRESS_PREFIX = "@@BG_EVENT@@ "
MANIFEST = "manifest.sha256.json"
PACKAGE_METADATA = "manifest.json"
PACKAGE_OPTION_FIELDS = {
    "bloatCleanup": ("beforeBytes", "afterBytes", "savedBytes", "orphansRemoved"),
    "farmNormalization": ("normalizedOutputScenes", "renamedAssetCount"),
}
TILE_TOKENS = ("<UDIM>", "<UVTILE>")
FRAME_NUMBER = re.compile(r"\d+(?!.*\d)", re.ASCII)
INVALID_NAME = re.compile(r'[<>:"\\|?*\x00-\x1f]')
FARM_UNSAFE = re.compile(r'[\s#%&?;!@$()\[\],\'"<>|*:\x00-\x1f\x7f]')
FARM_CHAR = re.compile(r"[A-Za-z0-9._-]")
FARM_RELATIVE = re.compile(r"[A-Za-z0-9._/-]+")
WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")
RESERVED_NAME = re.compile(r"^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)
LEGACY_BLEND = re.compile(rb"BLENDER[_-][vV]([0-9])([0-9]{2})")
EXTENDED_BLEND = re.compile(rb"BLENDER17-01[vV]([0-9]{2})([0-9]{2})")
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
GZIP_MAGIC = b"\x1f\x8b"
_event_lock = Lock()


class BlendHeader(NamedTuple):
    version: tuple[int, int] | None
    compression: str | None
    extended: bool


def blend_header(path):
    """Read only the leading Blender header, including from a compressed file."""
    with Path(path).open("rb") as stream:
        prefix = stream.read(17)
        compression = None
        if prefix.startswith(ZSTD_MAGIC):
            import zstandard

            compression = "zstd"
            stream.seek(0)
            try:
                with zstandard.ZstdDecompressor().stream_reader(stream, read_size=4096) as reader:
                    prefix = reader.read(17)
            except zstandard.ZstdError:
                prefix = b""
        elif prefix.startswith(GZIP_MAGIC):
            compression = "gzip"
            stream.seek(0)
            try:
                with gzip.GzipFile(fileobj=stream) as reader:
                    prefix = reader.read(17)
            except (EOFError, gzip.BadGzipFile, zlib.error):
                prefix = b""
    extended = EXTENDED_BLEND.fullmatch(prefix)
    match = extended or LEGACY_BLEND.fullmatch(prefix[:12])
    return BlendHeader(tuple(map(int, match.groups())) if match else None, compression, bool(extended))


def usd_zip_writer(path):
    # OpenUSD moved the ZIP API from Usd to Sdf.
    from pxr import Sdf, Usd

    writer = getattr(Sdf, "ZipFileWriter", None) or Usd.ZipFileWriter
    return writer.CreateNew(Path(path).as_posix())


class BlendVersionIncompatible(RuntimeError):
    def __init__(self, header, current, path=None):
        self.saved = ".".join(map(str, header.version))
        self.active = ".".join(map(str, current[:2]))
        self.path = Path(path) if path else None
        super().__init__(f"该工程由 Blender {self.saved} 保存，当前选用版本为 {self.active}。请在顶部切换至更高版本 Blender。")


def check_blend_version(header, current):
    # Blender 4.5 introduced reading for the extended header used by Blender 5.
    if header.extended and current[:2] < (4, 5):
        raise BlendVersionIncompatible(header, current)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def event(stage, message, **fields):
    line = PROGRESS_PREFIX + json.dumps(
        {"stage": stage, "message": message, **fields}, ensure_ascii=True, allow_nan=False
    )
    with _event_lock:
        print(line, flush=True)


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f".{path.name}.", delete=False, mode="w", encoding="utf-8"
    ) as stream:
        temp = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.close()
            temp.replace(path)
        finally:
            stream.close()
            temp.unlink(missing_ok=True)


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class FileDigest(NamedTuple):
    sha256: str
    signature: tuple[int, ...]


def file_signature(info):
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_dev, info.st_ino


def snapshot_digest(path, before=None):
    signature = file_signature(path.stat() if before is None else before)
    digest = sha256(path)
    if file_signature(path.stat()) != signature:
        raise OSError(f"读取指纹时文件发生变化：{path}")
    return FileDigest(digest, signature)


def map_file_checks(check, files):
    if len(files) <= 4:
        return list(map(check, files))
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as pool:
        return list(pool.map(check, files))


def path_key(path):
    # resolve() uses the filesystem spelling on Windows and preserves distinct
    # filenames in directories with NTFS case sensitivity enabled.
    return str(Path(path).resolve())


def inside(path, root):
    try:
        target = Path(path).resolve().parts
        base = Path(root).resolve().parts
        return target[:len(base)] == base
    except (OSError, RuntimeError, ValueError):
        return False


def absolute_path(raw):
    return not raw.startswith("//") and bool(
        Path(raw).is_absolute() or PureWindowsPath(raw).drive or PureWindowsPath(raw).root
    )


def unc_path(raw):
    return raw.startswith("\\\\") and not raw.startswith(("\\\\?\\", "\\\\.\\"))


def resolve_path(raw, owner, *, real=True):
    """Resolve a Blender path using the file containing the datablock."""
    if raw.startswith("//"):
        path = owner.parent / raw[2:].replace("\\", "/")
    elif absolute_path(raw):
        path = Path(raw)
    else:
        path = owner.parent / raw.replace("\\", "/")
    if unc_path(raw):
        return path
    return path.resolve() if real else Path(os.path.abspath(path))


def blender_relative(target, owner):
    return "//" + Path(os.path.relpath(target, owner.parent)).as_posix()


def unsafe_name(name):
    for token in TILE_TOKENS:
        name = name.replace(token, "1001")
    return bool(INVALID_NAME.search(name) or RESERVED_NAME.match(name) or name.endswith((".", " ")))


def unsafe_farm_path(path):
    for token in TILE_TOKENS:
        path = path.replace(token, "1001")
    return bool(FARM_UNSAFE.search(WINDOWS_DRIVE.sub("", path, count=1)))


def windows_farm_path(path):
    if path.startswith("//"):
        # Blender's loader uses native separators even for portable relative paths.
        return path[2:3] in {"/", "\\"} or WINDOWS_DRIVE.match(path[2:]) is not None
    return "\\" in path or WINDOWS_DRIVE.match(path) is not None


def absolute_render_path(path):
    return windows_farm_path(path) or absolute_path(path)


def unsafe_render_path(path):
    if path in {"", "//"}:
        return False
    relative = path[2:].replace("\\", "/")
    return (not path.startswith("//") or absolute_render_path(path)
            or FARM_RELATIVE.fullmatch(relative) is None or ".." in relative.split("/"))


def safe_name(name, ascii_only, *, farm_safe=False, template=True):
    letters = str.maketrans("0123456789abcdef", "abcdefghijklmnop")
    tokens = re.split(r"(<UDIM>|<UVTILE>)", name) if template else (name,)

    def escaped(char):
        if farm_safe and FARM_UNSAFE.fullmatch(char):
            return "_"
        if INVALID_NAME.fullmatch(char) or (ascii_only or farm_safe) and FARM_CHAR.fullmatch(char) is None:
            return f"_u{format(ord(char), 'x').translate(letters)}_"
        return char

    result = "".join(
        piece if template and piece in TILE_TOKENS else "".join(map(escaped, piece)) for piece in tokens
    ).rstrip(". ")
    if not result or RESERVED_NAME.match(result) or result.startswith("."):
        result = "asset_" + result
    return result


def reparse_point(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def walk_files(root, skip=()):
    """Walk regular files, pruning directory links and Windows junctions."""
    root = Path(root)
    for current, dirs, files in os.walk(root, followlinks=False):
        base = Path(current)
        for name in dirs[:]:
            try:
                if name.casefold() in skip or reparse_point(base / name):
                    dirs.remove(name)
            except OSError:
                dirs.remove(name)
        dirs.sort()
        for name in sorted(files):
            yield base / name


def portable_parts(name):
    parts = name.split("/")
    if (not name or "\\" in name or PureWindowsPath(name).anchor
            or any(part in {"", ".", ".."} or INVALID_NAME.search(part) or unsafe_name(part) for part in parts)):
        raise ValueError(f"文件清单路径无效：{name}")
    return parts


def manifest_entries(manifest):
    if manifest["schema_version"] != 1 or manifest["algorithm"] != "SHA-256":
        raise ValueError("清单版本或指纹算法不受支持。")
    records = {}
    names = set()
    for row in manifest["files"]:
        name = row["path"]
        portable_parts(name)
        key = name.casefold()
        if (key in names or key == MANIFEST or type(row["bytes"]) is not int or row["bytes"] < 0
                or not re.fullmatch("[0-9a-f]{64}", row["sha256"])):
            raise ValueError("清单包含重复、不合法或缺少指纹的文件记录。")
        names.add(key)
        records[name] = row
    entry = manifest.get("entry_blend", manifest.get("entry"))
    if entry not in records or Path(entry).suffix.casefold() != ".blend":
        raise ValueError("清单指定的入口工程未列入文件列表。")
    return records, entry


def package_options(manifest):
    options = {}
    for key, counters in PACKAGE_OPTION_FIELDS.items():
        value = (manifest or {}).get(key)
        if (isinstance(value, dict) and type(value.get("enabled")) is bool
                and all(type(value.get(field)) is int and value[field] >= 0 for field in counters)):
            options[key] = value
    return options


def checked_manifest(root, *, check_hashes=True, preverified_manifest=None, known_hashes=None,
                     manifest_sha256=None, allowed_extra=(), verified_hashes=None, selected_entry=None):
    """Validate a directory manifest; only an in-process build may supply digests to reuse."""
    path = root / MANIFEST
    if not path.exists() and not path.is_symlink() and preverified_manifest is None and manifest_sha256 is None:
        return None
    if not inside(path, root):
        raise ValueError("清单解析到交付根目录之外。")
    if manifest_sha256 is None:
        manifest = load_json(path)
    else:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != manifest_sha256:
            raise ValueError("解压后交付清单发生变化。")
        manifest = json.loads(data.decode("utf-8"))
    expected, declared_entry = manifest_entries(manifest)
    if selected_entry is not None and (root / declared_entry).resolve() != selected_entry.resolve():
        raise ValueError("所选工程与指纹清单声明的入口工程不一致。")
    if preverified_manifest is not None and manifest != preverified_manifest:
        raise ValueError("打包后交付清单发生变化。")

    def check(item):
        name, row = item
        file = root / name
        if not inside(file, root):
            return None, None
        try:
            info = file.stat()
        except (FileNotFoundError, NotADirectoryError):
            return None, None
        if not stat.S_ISREG(info.st_mode) or info.st_size != row["bytes"]:
            return None, None
        digest = None
        if check_hashes:
            cached = (known_hashes or {}).get(str(file)) if preverified_manifest is not None else None
            digest = (cached if cached and cached.signature == file_signature(info) else snapshot_digest(file, info))
            if digest.sha256 != row["sha256"]:
                return None, None
        return file, digest

    checks = map_file_checks(check, expected.items()) if check_hashes else map(check, expected.items())
    for name, (file, digest) in zip(expected, checks):
        if file is None:
            raise ValueError(f"交付文件缺失或内容与清单不符：{name}")
        if verified_hashes is not None and digest is not None:
            verified_hashes[str(file)] = digest
    actual = {item.relative_to(root).as_posix() for item in walk_files(root) if item.is_file()}
    listed = expected.keys() | {MANIFEST}
    if not listed <= actual or not actual - listed <= set(allowed_extra):
        raise ValueError("交付目录的实际文件列表与清单不符。")
    return manifest


def path_digest(path):
    return hashlib.sha256(path_key(path).encode("utf-8")).hexdigest()[:24]


def footprint(polygon, x, y):
    """Clip against one tile. A UV edge touching a tile has zero covered area."""
    for axis, boundary, side in ((0, x, 1), (0, x + 1, -1), (1, y, 1), (1, y + 1, -1)):
        if not polygon:
            return False
        clipped = []
        for a, b in zip(polygon, polygon[1:] + polygon[:1]):
            first = side * (a[axis] - boundary) >= 0
            second = side * (b[axis] - boundary) >= 0
            if first:
                clipped.append(a)
            if first != second:
                fraction = (boundary - a[axis]) / (b[axis] - a[axis])
                clipped.append(tuple(a[i] + (b[i] - a[i]) * fraction for i in (0, 1)))
        polygon = clipped
    return abs(sum(a[0] * b[1] - b[0] * a[1]
                   for a, b in zip(polygon, polygon[1:] + polygon[:1]))) > 1e-8


def uv_tiles(polygon):
    if not polygon or not all(math.isfinite(value) for pair in polygon for value in pair):
        return
    xs, ys = zip(*polygon)
    for y in range(max(0, math.floor(min(ys))), min(100, math.ceil(max(ys)))):
        for x in range(max(0, math.floor(min(xs))), min(10, math.ceil(max(xs)))):
            number = 1001 + x + y * 10
            if number <= 1999 and footprint(polygon, x, y):
                yield number


def tile_file(path, number):
    index = number - 1001
    return path.with_name(path.name.replace("<UDIM>", str(number)).replace(
        "<UVTILE>", f"u{index % 10 + 1}_v{index // 10 + 1}"))


def sequence_name(path, number, match=None):
    match = match or FRAME_NUMBER.search(path.stem)
    return path.stem[:match.start()] + str(number).zfill(len(match.group())) + path.stem[match.end():] + path.suffix


def sequence_files(path, usages, *, first_number=None):
    match = FRAME_NUMBER.search(path.stem)
    if not match:
        return []
    first = int(match.group()) if first_number is None else first_number
    files = defaultdict(set)
    for usage in usages:
        if len(usage) == 5:
            frame_range, start, duration, offset, cyclic = usage
            step = 1
        else:
            frame_range, start, duration, offset, cyclic, step = usage
        mode = "REPEAT" if cyclic is True else "EXTEND" if cyclic is False else cyclic
        duration = max(1, duration)
        step = max(1, int(step or 1))
        for frame in frame_range:
            index = frame - start
            if mode == "CLIP" and not 0 <= index < duration:
                continue
            if mode == "PING_PONG" and duration > 1:
                period = 2 * (duration - 1)
                index %= period
                local = min(index, period - index)
            elif mode == "REPEAT":
                local = index % duration
            else:
                local = min(max(index, 0), duration - 1)
            files[first + local * step + offset].add(frame)
    return [{"path": str(path.with_name(sequence_name(path, n, match))), "number": n,
             "frames": sorted(frames)} for n, frames in sorted(files.items())]


def sequence_siblings(path):
    match = FRAME_NUMBER.search(path.stem)
    if not match or not path.parent.is_dir():
        return []
    prefix = re.escape(path.stem[:match.start()])
    suffix = re.escape(path.stem[match.end():] + path.suffix)
    pattern = re.compile(rf"{prefix}(-?[0-9]+){suffix}")
    siblings = []
    for file in path.parent.iterdir():
        numbered = pattern.fullmatch(file.name)
        if numbered and sequence_name(path, int(numbered[1]), match) == file.name and file.is_file():
            siblings.append((int(numbered[1]), file))
    return sorted(siblings)


def image_metadata(image):
    """Return stable display metadata without forcing a potentially large image load."""
    size = getattr(image, "size", None)
    dimensions = list(size) if size and len(size) >= 2 and size[0] and size[1] else None
    colorspace = None
    try:
        colorspace = image.colorspace_settings.name
    except (AttributeError, ReferenceError):
        pass
    suffix = Path(getattr(image, "filepath", "")).suffix.casefold()
    file_format = getattr(image, "file_format", None)
    if suffix in IMAGE_EXTENSIONS:
        file_format = {".exr": "OPEN_EXR_MULTILAYER" if getattr(image, "type", "") == "MULTILAYER" else "OPEN_EXR",
                       ".jpg": "JPEG", ".tif": "TIFF"}.get(suffix, suffix.lstrip(".").upper())
    return {"colorspace": colorspace, "format": file_format, "dimensions": dimensions}


def exr_attributes(stream):
    """Iterate the first OpenEXR header after the magic/version (also used by the bounded probe)."""
    def field():
        value = bytearray()
        for _ in range(256):
            char = stream.read(1)
            if char == b"\0":
                return bytes(value)
            if not char:
                break
            value.extend(char)
        raise ValueError("OpenEXR 字段名无效。")

    for _ in range(512):
        name = field()
        if not name:
            return
        kind = field()
        length, = struct.unpack("<I", stream.read(4))
        if length > 16 * 1024 * 1024:
            raise ValueError("OpenEXR 属性过大。")
        data = stream.read(length)
        if len(data) != length:
            raise ValueError("OpenEXR 属性不完整。")
        yield name, kind, data
    raise ValueError("OpenEXR 属性过多。")


def exr_metadata(path):
    """Read the display window and layer flags even when Blender cannot expose one pixel buffer."""
    with Path(path).open("rb") as stream:
        header = stream.read(8)
        if len(header) != 8 or header[:4] != b"\x76\x2f\x31\x01":
            return None
        version, = struct.unpack("<I", header[4:])
        if version & 0xff not in (1, 2):
            return None

        windows = {}
        channels = []
        for name, kind, data in exr_attributes(stream):
            if name in (b"displayWindow", b"dataWindow") and kind == b"box2i" and len(data) == 16:
                windows[name] = struct.unpack("<4i", data)
            elif name == b"channels" and kind == b"chlist":
                at = 0
                while at < len(data) and data[at] != 0:
                    end = data.index(0, at)
                    channels.append(data[at:end])
                    at = end + 17
        window = windows.get(b"displayWindow") or windows.get(b"dataWindow")
        if not (window and channels and stream.read(1)):
            return None
    left, bottom, right, top = window
    if right < left or top < bottom:
        return None
    multilayer = bool(version & 0x1000) or any(channel.count(b".") >= 2 for channel in channels)
    return {"format": "OPEN_EXR_MULTILAYER" if multilayer else "OPEN_EXR",
            "dimensions": [right - left + 1, top - bottom + 1]}


def _png_chunk(kind, data):
    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xffffffff)


def read_rgb(path):
    return read_rgba(path)[:, :, :3]


def read_rgba(path, *, raw=False):
    import bpy
    import numpy as np

    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        if raw:
            image.colorspace_settings.name = "Non-Color"
            image.alpha_mode = "CHANNEL_PACKED"
            image.reload()
        width, height = image.size
        if not width or not height:
            raise ValueError(f"无法读取画面尺寸：{path}")
        pixels = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(pixels)
        return pixels.reshape(height, width, 4)
    finally:
        bpy.data.images.remove(image)


def rgb_difference(first, second):
    import numpy as np

    delta = np.subtract(first, second)
    np.abs(delta, out=delta)
    return delta, delta.max(axis=2)


def write_diff_heatmap(first, delta, strength, out_png_path):
    """Write the original RGBA heatmap from a decoded image and its measured difference."""
    import numpy as np

    height, width = strength.shape
    rgb = np.empty((height, width, 3), dtype=np.uint8)
    quiet = strength < 0.02
    gray = np.clip((first.mean(axis=2) * 0.65 * 255).round(), 0, 255).astype(np.uint8)
    rgb[quiet] = gray[quiet, None]

    def ramp(mask, lower, upper, low_color, high_color):
        if not np.any(mask):
            return
        amount = np.clip((strength[mask] - lower) / max(upper - lower, 1e-8), 0, 1)[:, None]
        lo = np.asarray(low_color, dtype=np.float32)
        hi = np.asarray(high_color, dtype=np.float32)
        rgb[mask] = np.clip(lo + (hi - lo) * amount, 0, 255).astype(np.uint8)

    ramp((strength >= .02) & (strength < .10), .02, .10, (255, 170, 0), (255, 245, 30))
    ramp((strength >= .10) & (strength <= .35), .10, .35, (255, 135, 0), (225, 25, 20))
    ramp(strength > .35, .35, 1.0, (235, 0, 170), (255, 255, 255))
    rgba = np.concatenate((rgb, np.full((height, width, 1), 255, dtype=np.uint8)), axis=2)
    scanlines = b"".join(b"\x00" + rgba[row].tobytes() for row in range(height - 1, -1, -1))
    output = Path(out_png_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = (b"\x89PNG\r\n\x1a\n" +
               _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) +
               _png_chunk(b"IDAT", zlib.compress(scanlines, 6)) + _png_chunk(b"IEND", b""))
    output.write_bytes(payload)
    return {"mad_pct": round(float(delta.mean()) * 100, 4),
            "changed_pixel_pct": round(float((strength > .02).mean()) * 100, 4),
            "max_diff_pct": round(float(strength.max(initial=0)) * 100, 4)}


def generate_diff_heatmap(img_a_path, img_b_path, out_png_path):
    import numpy as np

    first = np.clip(read_rgb(img_a_path), 0.0, 1.0)
    second = first if img_a_path == img_b_path else np.clip(read_rgb(img_b_path), 0.0, 1.0)
    if first.shape != second.shape:
        raise ValueError(f"画面对比尺寸不一致：{Path(img_a_path).name} / {Path(img_b_path).name}")
    return write_diff_heatmap(first, *rgb_difference(first, second), out_png_path)


def blender_env(runtime):
    """Keep Blender and child process caches under the caller's output root."""
    env = os.environ.copy()
    for name in ("TEMP", "TMP", "TMPDIR", "APPDATA", "LOCALAPPDATA", "XDG_CACHE_HOME",
                 "BLENDER_USER_RESOURCES", "BLENDER_USER_CONFIG", "BLENDER_USER_SCRIPTS",
                 "BLENDER_USER_DATAFILES", "BLENDER_USER_EXTENSIONS", "CYCLES_CACHE_PATH"):
        folder = runtime / name.lower()
        folder.mkdir(parents=True, exist_ok=True)
        env[name] = str(folder)
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    env.pop("BLENDER_CUSTOM_SPLASH", None)
    return env


def runtime_directory(out, name):
    """Leave process caches inside the current run or the portable workspace."""
    out = Path(out).resolve()
    configured_run = os.environ.get("BLENDGATE_RUN_DIR")
    if configured_run:
        run = Path(configured_run)
        if run.is_absolute() and inside(out, run):
            if name == "zip_inbox" and out == run.resolve() / "result":
                return run / name
            return out / name
    root = Path(__file__).resolve().parents[1]
    for base in (root / ".cache", root / "01_working"):
        if inside(out, base):
            return out / name
    inherited = os.environ.get("BLENDER_USER_RESOURCES")
    if inherited:
        portable = Path(inherited)
        if not (os.name == "nt" and portable.drive.casefold() == "c:"):
            return portable.parent / f"{name}-{path_digest(out)}"
    return root / ".cache" / f"{name}-{path_digest(out)}"


def blender_command(script, args, executable=None):
    if executable is None:
        import bpy
        executable = bpy.app.binary_path
    return [str(executable), "--background", "--factory-startup", "--disable-autoexec", "--offline-mode",
            "--python-exit-code", "2", "--python", str(script), "--", *map(str, args)]


def open_scene(bpy, path, *, header=None):
    header = header if header is not None else blend_header(path)
    current = bpy.app.version
    check_blend_version(header, current)
    newer_version = header.version is not None and header.version > current[:2]
    try:
        status = bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False, use_scripts=False)
        if status != {"FINISHED"} or path_key(bpy.data.filepath) != path_key(path):
            raise RuntimeError(f"Blender could not open {path}: {status}")
    except RuntimeError as error:
        linked = re.search(r"Failed to read blend file ['\"](.+?)['\"], not a blend file",
                           str(error), re.IGNORECASE)
        if linked:
            linked_path = Path(linked.group(1))
            try:
                linked_header = blend_header(linked_path)
            except (OSError, ValueError):
                pass
            else:
                if linked_header.version and linked_header.version > current[:2]:
                    raise BlendVersionIncompatible(linked_header, current, linked_path) from None
        if newer_version:
            raise BlendVersionIncompatible(header, current) from None
        raise
    prefs = bpy.context.preferences.filepaths
    prefs.save_version = 0
    prefs.file_preview_type = "NONE"
    prefs.use_auto_save_temporary_files = False
    if hasattr(prefs, "save_modified_images"):
        prefs.save_modified_images = "NEVER_SAVE"
    prefs.recent_files = 0
    if os.environ.get("TEMP"):
        prefs.temporary_directory = os.environ["TEMP"]
    return bpy.context.scene


def status_of(issues):
    if any(item["severity"] == "FAIL" for item in issues):
        return "FAIL"
    return "WARN" if any(item["severity"] == "WARN" for item in issues) else "PASS"


def arguments():
    return sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
