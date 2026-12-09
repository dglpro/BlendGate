"""Copy dependencies and rewrite paths in a new delivery tree."""

from collections import defaultdict
import hashlib
from pathlib import Path, PurePosixPath
import os
import shutil
import time
from uuid import uuid4
from zipfile import ZipFile

import bpy

from bg_audit import USD_ASSET, USD_SUFFIXES, datablocks, identify, issue, special_bindings
from bg_common import (MANIFEST, FileDigest, blender_relative, event, file_signature, inside, map_file_checks,
                       open_scene, path_digest, path_key, portable_parts, safe_name, sha256, snapshot_digest,
                       utc_now, walk_files, write_json)

MAPPING = "path_mapping.json"


def manifest_contents(folder, entry, known_hashes=None, *, digests=None):
    files = [file for file in walk_files(folder) if file.is_file() and file != folder / MANIFEST]
    hashes, generated = {}, []
    for file in files:
        copied = (known_hashes or {}).get(str(file).casefold())
        if copied and str(copied[0]) == str(file):
            info = file.stat()
            if file_signature(info) != copied[1].signature:
                raise OSError(f"交付文件在打包过程中发生变化：{file}")
            hashes[file] = copied[1]
        else:
            generated.append(file)
    hashes.update(zip(generated, map_file_checks(snapshot_digest, generated)))
    if digests is not None:
        digests.update((file.relative_to(folder), hashes[file]) for file in files)
    return {"schema_version": 1, "algorithm": "SHA-256", "generated_at": utc_now(),
            "entry": entry.relative_to(folder).as_posix(),
            "files": [{"path": file.relative_to(folder).as_posix(),
                       "bytes": hashes[file].signature[0], "sha256": hashes[file].sha256}
                      for file in files]}


def copy_asset(source, destination, copied, expected=None):
    key = str(destination).casefold()
    if key in copied:
        previous, fingerprint = copied[key]
        digest = sha256(source) if expected is None else expected
        if str(previous) != str(destination) or fingerprint.sha256 != digest:
            raise ValueError(f"交付路径存在同名冲突：{destination.name}")
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    before = source.stat()
    checksum = hashlib.sha256()
    count = 0
    with source.open("rb") as input_file, destination.open("xb") as output_file:
        while block := input_file.read(1024 * 1024):
            checksum.update(block)
            if output_file.write(block) != len(block):
                raise OSError(f"无法完整写入交付资源：{destination}")
            count += len(block)
    after = source.stat()
    digest = checksum.hexdigest()
    info = destination.stat()
    if (count != before.st_size or after.st_size != before.st_size or info.st_size != count
            or expected is not None and digest != expected
            or file_signature(before) != file_signature(after) and snapshot_digest(source, after).sha256 != digest):
        raise OSError(f"复制时资源发生变化：{source}")
    copied[key] = (destination, FileDigest(digest, file_signature(info)))


def rewrite_usd_layer(document, destination, paths):
    if not any(old != new for old, new in paths.items()):
        if document != destination:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(document, destination)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    with document.open("rb") as stream:
        header = stream.read(32)
    if header.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"#usda"):
        text = document.read_text(encoding="utf-8-sig")

        def replace(match):
            value = match[1] or match[2]
            replacement = paths.get(value)
            if replacement is None:
                return match[0]
            token = "@@@" if "@" in replacement else "@"
            return token + replacement + token

        destination.write_text(USD_ASSET.sub(replace, text), encoding="utf-8")
        return
    from pxr import Sdf, UsdUtils

    layer = Sdf.Layer.OpenAsAnonymous(document.as_posix())
    if layer is None:
        raise ValueError(f"无法打开 USD 层：{document.name}")
    UsdUtils.ModifyAssetPaths(layer, lambda path: paths.get(path, path))
    if not layer.Export(destination.as_posix()):
        raise OSError(f"无法保存 USD 层：{destination.name}")


def package_usd(source, output, children, replacements, ascii_only, folder, copied, mappings, recovered):
    # Each root owns its relocated USD graph so independent roots never share rewrite state.
    seen = set()
    family = output.parent

    def export(document, target, asset_root):
        if target in seen:
            return
        seen.add(target)
        refs = children.get(path_key(document), ())
        if not refs:
            copy_asset(document, target, copied)
            return
        if document.suffix.casefold() != ".usdz":
            paths = relocate(refs, target, asset_root)
            rewrite_usd_layer(document, target, paths)
            return

        from bg_common import usd_zip_writer

        work = folder / f".usd-{uuid4().hex}"
        work.mkdir()
        try:
            by_member = defaultdict(list)
            for ref in refs:
                by_member[ref.get("usd_archive_member", "")].append(ref)
            with ZipFile(document) as archive:
                member_names = []
                for entry in archive.infolist():
                    if entry.is_dir():
                        continue
                    name = entry.orig_filename
                    member = work.joinpath(*portable_parts(name))
                    member.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(entry) as stream, member.open("xb") as output_file:
                        shutil.copyfileobj(stream, output_file)
                    member_names.append(name)
                    if name in by_member:
                        paths = relocate(by_member[name], member, work / "blendgate_assets", archive_target=target)
                        rewrite_usd_layer(member, member, paths)
            target.parent.mkdir(parents=True, exist_ok=True)
            writer = usd_zip_writer(target)
            for name in member_names:
                if not writer.AddFile((work / name).as_posix(), name):
                    raise OSError(f"无法写入 USDZ 成员：{name}")
            for file in walk_files(work / "blendgate_assets"):
                name = file.relative_to(work).as_posix()
                if not writer.AddFile(file.as_posix(), name):
                    raise OSError(f"无法写入 USDZ 资源：{name}")
            if not writer.Save():
                raise OSError(f"无法保存 USDZ 交付副本：{target.name}")
        finally:
            shutil.rmtree(work)

    def relocate(refs, current, asset_root, archive_target=None):
        paths = {}
        for ref in refs:
            original = Path(ref["lexical"])
            root = asset_root / path_digest(original)
            template = root / safe_name(original.name, ascii_only)
            for row in ref["files"]:
                selection = replacements.get((ref.get("ref_id"), row["path"]))
                if not selection and not row["exists"]:
                    continue
                actual = Path(selection or row["real_path"])
                destination = root / safe_name(Path(row["path"]).name, ascii_only)
                if actual.suffix.casefold() in USD_SUFFIXES:
                    export(actual, destination, asset_root)
                else:
                    copy_asset(actual, destination, copied, None if selection else row.get("sha256"))
                if selection:
                    recovered.append({"ref_id": ref["ref_id"], "missing_path": row["path"],
                                      "source": str(actual),
                                      "package": (archive_target or destination).relative_to(folder).as_posix()})
            literal = ref["usd_literal"]
            suffix = "[" + literal.split("[", 1)[1] if "[" in literal else ""
            new = Path(os.path.relpath(template, current.parent)).as_posix() + suffix
            paths[literal] = new
            if archive_target is None and inside(template, folder):
                mappings.append({"owner": ref["owner"], "package_owner": current.relative_to(folder).as_posix(),
                                 "kind": ref["kind"], "name": ref["name"], "original": literal,
                                 "resolved": ref["resolved"], "rewritten": new,
                                 "package": template.relative_to(folder).as_posix(), "files": []})
        return paths

    export(source, output, family / "usd_assets")


def build(audit, target, ascii_only=False, replacements=None):
    replacements = replacements or {}
    target = Path(target).resolve()
    if target.exists():
        raise FileExistsError(f"交付目标已存在：{target}")
    source = Path(audit["entry"])
    owners = {path_key(path): Path(path) for path in audit["owners"]}
    for owner in owners.values():
        if inside(target, owner.parent):
            raise ValueError(f"交付目标位于源工程目录内：{owner.parent}")
    for ref in audit["references"]:
        if ref.get("directory") and inside(target, ref["resolved"]):
            raise ValueError(f"交付目标位于源资源目录内：{ref['resolved']}")

    mappings, problems, recovered = [], [], []
    folder = target.parent / f".blendgate-pack-{uuid4().hex}"
    folder.mkdir()
    try:
        outputs = {key: folder / "libraries" / path_digest(path) / safe_name(path.name, ascii_only)
                   for key, path in owners.items()}
        entry = folder / safe_name(source.name, ascii_only)
        outputs[path_key(source)] = entry
        rewrites, copied = {}, {}
        usd_children, usd_written = defaultdict(list), set()
        for ref in audit["references"]:
            if ref.get("usd_literal"):
                usd_children[path_key(ref["usd_document"])].append(ref)

        for ref in audit["references"]:
            if ref["packed"] or ref["kind"] == "USD_ASSET":
                continue
            original = Path(ref["lexical"])
            owner = path_key(ref["owner"])
            if owner not in outputs:
                continue
            kind = ref["kind"]
            if kind == "OTHER":
                problems.append(issue("COVERAGE_LIMIT", "FAIL", ref,
                                      detail="此引用没有可安全改写的 Blender 路径属性。"))
                continue
            files = []
            if kind == "LIBRARY":
                selection = replacements.get((ref["ref_id"], ref["files"][0]["path"]))
                library = Path(selection or ref.get("bundled_replacement") or original)
                destination = outputs.get(path_key(library), folder / "libraries" / path_digest(library)
                                          / safe_name(library.name, ascii_only))
                if selection and path_key(library) in outputs:
                    recovered.append({"ref_id": ref["ref_id"], "missing_path": ref["files"][0]["path"],
                                      "source": str(library), "package": destination.relative_to(folder).as_posix()})
            else:
                family = folder / "assets" / path_digest(original)
                name = safe_name(original.name, ascii_only)
                destination = family / name
                if ref.get("implicit_cache"):
                    destination = outputs[owner].parent / f"blendcache_{outputs[owner].stem}"
                elif ref.get("strip_images"):
                    destination = family
                for row in ref["files"] or ([{"path": ref["resolved"], "exists": False}]
                                             if ref.get("directory") else []):
                    selected = replacements.get((ref["ref_id"], row["path"]))
                    if not selected and not row["exists"]:
                        continue
                    asset = Path(selected or row["real_path"])
                    assets = [(asset, row.get("relative"), row)]
                    if selected and asset.is_dir():
                        assets = [(file, file.relative_to(asset).as_posix(), {})
                                  for file in walk_files(asset) if file.is_file()]
                    for actual, relative, record in assets:
                        if ref.get("directory"):
                            relative = relative or actual.name
                            parts = PurePosixPath(relative).parts
                            if not parts or PurePosixPath(relative).is_absolute() or ".." in parts:
                                raise ValueError(f"缓存中的路径无效：{relative}")
                            if ref.get("strip_images"):
                                parts = tuple(safe_name(part, ascii_only) for part in parts)
                            else:
                                portable_parts(relative)
                            output = destination.joinpath(*parts)
                        else:
                            output = family / safe_name(Path(row["path"]).name, ascii_only)
                        if not inside(output, folder):
                            raise ValueError(f"文件目标越出交付目录：{output.name}")
                        if actual.suffix.casefold() in USD_SUFFIXES:
                            if output not in usd_written:
                                package_usd(actual, output, usd_children, replacements, ascii_only,
                                            folder, copied, mappings, recovered)
                                usd_written.add(output)
                        else:
                            copy_asset(actual, output, copied, None if selected else record.get("sha256"))
                        files.append({"source": str(actual), "package": output.relative_to(folder).as_posix()})
                    if selected and assets:
                        recovered.append({"ref_id": ref["ref_id"], "missing_path": row["path"], "source": str(asset),
                                          "package": output.relative_to(folder).as_posix()})
            raw = blender_relative(destination, outputs[owner])
            rewrites[ref["ref_id"]] = (ref, raw)
            mappings.append({"owner": ref["owner"], "package_owner": outputs[owner].relative_to(folder).as_posix(),
                             "kind": kind, "name": ref["name"], "original": ref["raw"],
                             "resolved": ref["resolved"], "rewritten": raw,
                             "package": destination.relative_to(folder).as_posix(), "files": files})

        for index, (key, owner) in enumerate(reversed(list(owners.items())), 1):
            destination = outputs[key]
            event("package", "正在写入交付副本", path=str(owner), current=index, total=len(owners))
            open_scene(bpy, owner)
            for kind, item, _, property_name in datablocks(local=True):
                ref_id = identify({"owner": key, "kind": kind, "name": item.name})["ref_id"]
                if ref_id in rewrites:
                    setattr(item, property_name, rewrites[ref_id][1])
            for binding, item, property_name in special_bindings(owner, inventory=False):
                binding["owner"] = key
                ref_id = identify(binding)["ref_id"]
                if ref_id not in rewrites:
                    continue
                ref, raw = rewrites[ref_id]
                if ref.get("implicit_cache"):
                    continue
                if ref["kind"] == "GEONODES_BAKE":
                    item.use_custom_path = True
                if ref.get("strip_images"):
                    for element in item.elements:
                        element.filename = safe_name(element.filename, ascii_only)
                setattr(item, property_name, raw + "/" if ref.get("directory") else raw)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if bpy.ops.wm.save_as_mainfile(filepath=str(destination), relative_remap=False, copy=True,
                                          compress=False) != {"FINISHED"} or not destination.is_file():
                raise OSError(f"无法保存交付工程：{destination}")

        write_json(folder / MAPPING, {"schema_version": 1, "ascii": ascii_only, "references": mappings})
        digests = {}
        manifest = manifest_contents(folder, entry, known_hashes=copied, digests=digests)
        write_json(folder / MANIFEST, manifest)
        for attempt in range(15):
            try:
                os.rename(folder, target)
                break
            except PermissionError:
                if attempt == 14:
                    raise
                time.sleep(0.15 * (attempt + 1))
    finally:
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)
    return {"entry": str(target / entry.name), "root": str(target), "mapping": mappings,
            "manifest": manifest, "file_digests": {str(target / file): digest for file, digest in digests.items()},
            "issues": problems, "recovered": recovered}

