# SPDX-License-Identifier: GPL-3.0-or-later
"""Export a verified package and its acceptance reports using Blender's Python."""

from hashlib import sha256
import json
import os
from pathlib import Path
from pathlib import PurePosixPath
import stat
import sys
from tempfile import mkstemp
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo
import zlib

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bg_common import MANIFEST, arguments, checked_manifest, inside, manifest_entries, portable_parts, sha256 as hash_file

MAX_ZIP_MEMBERS = 50_000
MAX_ZIP_BYTES = 8 * 1024 ** 3


def select_zip_entry(folder, files):
    candidates = [(name, folder / name) for name in files if Path(name).suffix.casefold() == ".blend"
                  and "assets" not in {part.casefold() for part in PurePosixPath(name).parts[:-1]}]
    return sorted(candidates, key=lambda row: (len(PurePosixPath(row[0]).parts),
                                               -row[1].stat().st_size, row[0].casefold()))


def inspect_and_extract_zip(zip_path, dest_dir, *, max_members=MAX_ZIP_MEMBERS, max_bytes=MAX_ZIP_BYTES):
    """Validate archive paths and extraction budget before writing, then verify any delivery manifest."""
    zip_path, destination = Path(zip_path).resolve(strict=True), Path(dest_dir).absolute()
    if zip_path.suffix.casefold() != ".zip" or not zip_path.is_file():
        raise ValueError("输入必须是可读取的 ZIP 文件。")
    if destination.is_symlink() or (destination.exists() and any(destination.iterdir())):
        raise ValueError("ZIP 隔离目录必须是空目录。")
    if not inside(destination, destination.parent):
        raise ValueError("ZIP 隔离目录越界。")
    destination = destination.resolve()

    files = set()
    nodes = {}
    explicit = set()
    created = []

    def mkdir(path):
        if not path.exists():
            mkdir(path.parent)
            path.mkdir()
            created.append((path, True))

    try:
        with ZipFile(zip_path) as archive:
            infos = archive.infolist()
            if len(infos) > max_members:
                raise ValueError(f"ZIP 成员数（{len(infos)}）超过安全上限（{max_members}）。")
            declared_bytes = sum(member.file_size for member in infos if not member.is_dir())
            if declared_bytes > max_bytes:
                raise ValueError(f"ZIP 解压总体积（{declared_bytes} 字节）超过安全上限（{max_bytes} 字节）。")
            validated = []
            for member in infos:
                raw = member.orig_filename
                name = raw[:-1] if member.is_dir() else raw
                parts = portable_parts(name)
                mode = stat.S_IFMT(member.external_attr >> 16)
                if mode not in {0, stat.S_IFDIR if member.is_dir() else stat.S_IFREG}:
                    raise ValueError("ZIP 包含符号链接或特殊文件。")
                if name.casefold() in explicit:
                    raise ValueError("ZIP 包含重复成员。")
                explicit.add(name.casefold())
                for index in range(1, len(parts) + 1):
                    prefix = "/".join(parts[:index])
                    directory = index < len(parts) or member.is_dir()
                    key = prefix.casefold()
                    previous = nodes.setdefault(key, (prefix, directory))
                    if previous != (prefix, directory):
                        raise ValueError("ZIP 成员存在目录、文件名或大小写冲突。")
                target = destination.joinpath(*parts)
                if not inside(target, destination):
                    raise ValueError("ZIP 成员路径越界。")
                validated.append((member, name, target))

            mkdir(destination)
            damaged = []
            written_bytes = 0
            for member, name, target in validated:
                if member.is_dir():
                    mkdir(target)
                    continue
                mkdir(target.parent)
                try:
                    with archive.open(member) as source, target.open("xb") as output:
                        created.append((target, False))
                        while True:
                            chunk = source.read(1024 * 1024)
                            if not chunk:
                                break
                            written_bytes += len(chunk)
                            if written_bytes > max_bytes:
                                raise ValueError("ZIP 解压总体积超过安全上限，已中止解压。")
                            output.write(chunk)
                except (BadZipFile, RuntimeError, NotImplementedError, EOFError, zlib.error):
                    target.unlink(missing_ok=True)
                    damaged.append(name)
                else:
                    files.add(name)
    except Exception:
        for item, directory in reversed(created):
            try:
                if directory:
                    item.rmdir()
                else:
                    item.unlink(missing_ok=True)
            except OSError:
                continue
        raise

    candidates = select_zip_entry(destination, files)
    min_depth = len(PurePosixPath(candidates[0][0]).parts) if candidates else 0
    top_level = [str(path) for name, path in candidates if len(PurePosixPath(name).parts) == min_depth]
    manifests = [name for name in files if PurePosixPath(name).name == MANIFEST]
    manifests.sort(key=lambda name: (name not in {MANIFEST, f"package/{MANIFEST}"},
                                     len(PurePosixPath(name).parts), name))
    result = {"integrity_status": "UNVERIFIED_THIRD_PARTY", "verified_files": [],
              "missing_files": [], "tampered_files": [], "extra_files": [],
              "entry_blend": top_level[0] if len(top_level) == 1 else None,
              "blend_candidates": [str(path) for _, path in candidates],
              "top_level_candidates": top_level,
              "package_root": str(destination), "damaged_members": damaged}
    if not manifests:
        if damaged:
            result["integrity_status"] = "TAMPERED"
        return result

    manifest_name = manifests[0]
    manifest_path = destination / manifest_name
    package_root = manifest_path.parent
    prefix = manifest_name[:-len(MANIFEST)]
    result.update(manifest_path=str(manifest_path), package_root=str(package_root),
                  integrity_status="TAMPERED")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        expected, entry = manifest_entries(manifest)
        package_files = {name[len(prefix):] for name in files if name.startswith(prefix)} - {MANIFEST}
        result["extra_files"] = sorted(package_files - expected.keys())
        if prefix:
            outer = files - {name for name in files if name.startswith(prefix)}
            outer -= {"acceptance_report.html", "acceptance_report.pdf"}
            result["extra_files"].extend(sorted(outer))
        for name, row in expected.items():
            if name not in package_files:
                result["missing_files"].append(name)
                continue
            file_hash = hash_file(package_root / name)
            size = (package_root / name).stat().st_size
            if size != row["bytes"] or file_hash != row["sha256"]:
                result["tampered_files"].append({"path": name, "expected_sha256": row["sha256"],
                                                 "actual_sha256": file_hash, "expected_bytes": row["bytes"],
                                                 "actual_bytes": size})
            else:
                result["verified_files"].append(name)
        result["entry_blend"] = str(package_root / entry) if entry in package_files else None
        result["manifest_sha256"] = hash_file(manifest_path)
        if not (result["missing_files"] or result["tampered_files"] or damaged):
            result["integrity_status"] = "VERIFIED"
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        result["manifest_error"] = str(exc)
    result["verified_count"] = len(result["verified_files"])
    return result


def add_verified(archive, path, name, record):
    checksum = sha256()
    count = 0
    info = ZipInfo.from_file(path, arcname=name)
    info.compress_type = ZIP_DEFLATED
    if hasattr(info, "compress_level"):
        info.compress_level = 3
    else:
        info._compresslevel = 3  # Python before 3.13 (Blender 4.2)
    with path.open("rb") as source, archive.open(info, "w", force_zip64=True) as output:
        while block := source.read(1024 * 1024):
            output.write(block)
            checksum.update(block)
            count += len(block)
    if count != record["bytes"] or checksum.hexdigest() != record["sha256"]:
        raise ValueError(f"交付文件内容与清单不符：{record['path']}")


def export(package, report_dir, destination, report_digest):
    package, report_dir = package.resolve(strict=True), report_dir.resolve(strict=True)
    result_path = report_dir / "result.json"
    if result_path.is_file():
        result = json.loads(result_path.read_text(encoding="utf-8"))
        if (result.get("textureOptimization") or {}).get("status") == "REJECTED":
            raise ValueError("Rejected texture optimization cannot be exported.")
    destination = destination.parent.resolve(strict=True) / destination.name
    if destination.suffix.casefold() != ".zip" or destination.is_symlink() or inside(destination, package):
        raise ValueError("请选择交付包目录外的普通 .zip 路径。")
    manifest_path = package / MANIFEST
    try:
        manifest = checked_manifest(package, check_hashes=False)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        detail = str(exc) if type(exc) is ValueError else "无法读取清单，或清单字段和编码不完整。"
        raise ValueError(detail) from exc
    if manifest is None:
        raise ValueError("交付包缺少 SHA-256 清单。")
    manifest_bytes = manifest_path.read_bytes()
    if json.loads(manifest_bytes) != manifest or sha256(manifest_bytes).hexdigest() != report_digest:
        raise ValueError("交付清单已变化，请重新验收后导出。")

    descriptor, temporary = mkstemp(prefix=".blendgate-zip-", suffix=".tmp", dir=destination.parent)
    os.close(descriptor)
    temporary = Path(temporary)
    try:
        with ZipFile(temporary, "w", ZIP_DEFLATED, compresslevel=3, allowZip64=True) as archive:
            for record in manifest["files"]:
                source = (package / record["path"]).resolve(strict=True)
                if not inside(source, package):
                    raise ValueError(f"交付文件解析到包目录之外：{record['path']}")
                add_verified(archive, source, "package/" + record["path"], record)
            archive.writestr(f"package/{MANIFEST}", manifest_bytes)
            for name in ("acceptance_report.html", "acceptance_report.pdf"):
                report = report_dir / name
                if report.is_symlink() or not report.is_file() or not report.stat().st_size:
                    raise ValueError(f"验收报告缺失或无效：{name}")
                archive.write(report, name)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        package, reports, output, digest = arguments()
        export(Path(package), Path(reports), Path(output), digest)
    except (OSError, ValueError) as exc:
        print(f"@@BG_ZIP_ERROR@@ {exc}", flush=True)
        raise SystemExit(1)
