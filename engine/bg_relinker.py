# SPDX-License-Identifier: GPL-3.0-or-later
"""Find missing resources and repair an isolated delivery copy."""

from collections import defaultdict
import hashlib
import os
from pathlib import Path
import re
import stat
import unicodedata

from bg_common import FRAME_NUMBER, IMAGE_EXTENSIONS, event, inside, load_json, utc_now, write_json

MISSING_CODES = {"MISSING_FILE", "MISSING_TILE", "MISSING_FRAME", "MISSING_LIB", "LIBRARY_MISSING",
                 "MISSING_CACHE", "USD_INTERNAL_MISSING"}
SKIP_DIRS = {".git", "node_modules", "$recycle.bin", "system volume information", "__pycache__"}
DECORATIONS = re.compile(r"^(?:贴图|纹理|材质|资源)[._ -]+|(?:[._ -]*(?:最终版|最终|修改版|修改|原图|备份|副本|final|edited|copy))+$", re.I)
VERSION = re.compile(r"[._ -]*(?:v|ver|version|版本)[._ -]*\d+(?:[._-]\d+)*$", re.I)
UV_TILE = re.compile(r"u(\d+)_v(\d+)$", re.I)


def normalized_stem(value):
    stem = unicodedata.normalize("NFKC", Path(value).stem).casefold()
    previous = None
    while previous != stem:
        previous = stem
        stem = VERSION.sub("", DECORATIONS.sub("", stem)).strip(" ._-")
    return "".join(char for char in stem if char.isalnum())


def build_index(search_dirs):
    index = {key: defaultdict(list) for key in ("name", "casefold", "stem", "extension")}
    seen = set()
    stats = []
    total = 0

    def add(path, info, priority, directory=False):
        if path in seen:
            return
        seen.add(path)
        name = os.path.basename(path)
        row = {"path": path, "name": name, "size_bytes": 0 if directory else info.st_size,
               "mtime": info.st_mtime, "extension": "" if directory else Path(name).suffix.casefold(),
               "stem": normalized_stem(name), "directory": directory, "priority": priority}
        for index_key, lookup in (("name", row["name"]), ("casefold", row["name"].casefold()),
                                  ("stem", row["stem"]), ("extension", row["extension"])):
            index[index_key][lookup].append(row)

    for priority, root in enumerate(search_dirs):
        root = Path(root).resolve(strict=True)
        root_info = root.stat()
        if not stat.S_ISDIR(root_info.st_mode):
            raise ValueError(f"搜索目录不可读：{root}")
        add(str(root), root_info, priority, directory=True)
        pending = [(str(root), root_info)]
        count = 0
        while pending:
            parent, parent_info = pending.pop()
            try:
                with os.scandir(parent) as entries:
                    children = sorted(entries, key=lambda entry: entry.name)
            except OSError:
                continue
            directories = []
            for entry in children:
                try:
                    if entry.is_symlink():
                        continue
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if entry.name.casefold() not in SKIP_DIRS:
                        directories.append((entry.path, info))
                elif stat.S_ISREG(info.st_mode):
                    add(parent, parent_info, priority, directory=True)
                    add(entry.path, info, priority)
                    count += 1
                    total += 1
                    if total % 2048 == 0:
                        event("relink_index", "正在索引搜索目录", files=total, current=priority, total=len(search_dirs))
            pending.extend(reversed(directories))
        stats.append({"path": str(root), "files": count, "scanned_at": utc_now()})
        event("relink_index", "已索引搜索目录", files=total, current=priority + 1, total=len(search_dirs))
    return index, stats


def numbering(stem, tiled):
    if tiled:
        uv = UV_TILE.search(stem)
        if uv:
            return stem[:uv.start()], 1001 + int(uv[1]) - 1 + (int(uv[2]) - 1) * 10
    match = FRAME_NUMBER.search(stem)
    if match:
        return stem[:match.start()] + stem[match.end():], int(match[0])
    return stem, None


CACHE_FILE_EXTENSIONS = {".abc", ".usd", ".usdc", ".usda", ".usdz", ".vdb", ".bphys", ".mdd", ".pc2", ".obj", ".ply"}


def directory_candidate(row, target):
    return row.get("target_is_directory", row["code"] == "MISSING_CACHE" and target.suffix.casefold() not in CACHE_FILE_EXTENSIONS)


def search_one(row, index):
    target = Path(row.get("path") or row.get("raw") or "")
    tiled = row.get("tile") is not None
    numbered = tiled or row.get("number") is not None or row.get("code") == "MISSING_FRAME"
    target_base, wanted = numbering(target.stem, tiled)
    wanted = row["tile"] if tiled else row.get("number") if row.get("number") is not None else wanted
    normalized = normalized_stem(target.name)
    is_directory = directory_candidate(row, target)
    suffix = "" if is_directory else target.suffix.casefold()
    candidates = {}
    for collection in (index["name"][target.name], index["casefold"][target.name.casefold()],
                       index["stem"][normalized], index["extension"][suffix] if numbered else ()):
        for entry in collection:
            candidates[entry["path"]] = entry
    scored = []
    for candidate in candidates.values():
        if candidate["directory"] != is_directory or not (candidate["size_bytes"] or is_directory):
            continue
        name = candidate["name"]
        same_ext = suffix == candidate["extension"]
        if numbered:
            base, number = numbering(Path(name).stem, tiled)
            if number != wanted or not same_ext:
                continue
        if name == target.name:
            confidence, strategy, reason = 100, "EXACT_NAME_AND_TYPE", "文件名和格式完全一致。"
        elif name.casefold() == target.name.casefold():
            confidence, strategy, reason = 90, "CASE_INSENSITIVE_NAME", "忽略大小写后文件名完全一致。"
        elif numbered and wanted is not None and normalized_stem(base) == normalized_stem(target_base):
            confidence, strategy = 93, "UDIM_OR_SEQ_PATTERN"
            reason = f"文件模板和{'瓦片' if tiled else '序列帧'}编号 {wanted} 一致。"
        elif normalized and normalized == candidate["stem"] and (
                same_ext or candidate["extension"] in IMAGE_EXTENSIONS and suffix in IMAGE_EXTENSIONS):
            confidence, strategy, reason = 83 if same_ext else 72, "NORMALIZED_STEM", "去除版本与描述后主干名一致。"
        else:
            continue
        target_parts = {part.casefold() for part in target.parent.parts[1:]}
        proximity = len(target_parts & {part.casefold() for part in Path(candidate["path"]).parent.parts[1:]})
        scored.append((candidate, confidence, strategy, reason, proximity))

    scored.sort(key=lambda item: (-item[1], -item[4], item[0]["priority"], -item[0]["mtime"],
                                  item[0]["path"].casefold(), item[0]["path"]))
    output = []
    for index, (candidate, confidence, strategy, reason, proximity) in enumerate(scored[:5]):
        ambiguous = (len(scored) > 1 and (confidence, proximity, candidate["priority"]) ==
                     (scored[1][1], scored[1][4], scored[1][0]["priority"]))
        output.append({"candidate_path": candidate["path"], "size_bytes": candidate["size_bytes"],
                       "confidence": confidence, "match_strategy": strategy, "reason_zh": reason,
                       "modified_at": candidate["mtime"],
                       "default_selected": index == 0 and confidence >= 93 and not ambiguous})
    return output


def missing_items(audit):
    items = {}
    references = {ref.get("ref_id"): ref for ref in audit.get("references", []) if ref.get("ref_id")}
    for row in audit.get("issues", []):
        if row.get("code") not in MISSING_CODES:
            continue
        path = row.get("path") or row.get("raw")
        if not path:
            continue
        ref = references.get(row.get("ref_id"))
        if ref and row["code"] == "MISSING_CACHE":
            row = {**row, "target_is_directory": bool(ref.get("directory")) and path in (ref.get("resolved"), ref.get("lexical"))}
        identity = (row.get("ref_id") or (row.get("owner"), row.get("kind"), row.get("name")), path)
        key = hashlib.sha256(repr(identity).encode("utf-8")).hexdigest()[:20]
        items.setdefault(key, {"id": key, "code": row["code"], "original_missing_path": path,
                              "datablock_type": row.get("kind"), "datablock_name": row.get("name"),
                              "owner": row.get("owner"), "raw": row.get("raw"), "tile": row.get("tile"),
                              "frames": row.get("frames", []), "number": row.get("number"), "issue": row})
    return items


def plan_relink(audit, search_dirs):
    index, stats = build_index(search_dirs)
    items, matched = [], 0
    for item in missing_items(audit).values():
        ranked = search_one(item["issue"], index)
        best = ranked[0] if ranked else {"candidate_path": None, "size_bytes": None, "confidence": 0,
                                        "match_strategy": "UNMATCHED", "reason_zh": "搜索目录中未找到对应资源。",
                                        "default_selected": False}
        matched += bool(ranked)
        items.append({**item, **best, "candidates": ranked})
    return {"schema_version": 1, "total_missing": len(items), "matched_count": matched, "directory_stats": stats,
            "unmatched_count": len(items) - matched, "items": items}


def load_inventory(path):
    loaded = load_json(path)
    inventory = loaded.get("audit") or loaded.get("acceptance", {}).get("delivery_audit") or loaded
    if not isinstance(inventory.get("references"), list) or not isinstance(inventory.get("issues"), list):
        raise ValueError("所选文件没有包含工程审计记录。")
    return inventory


def relink_scan(blend, search_dirs, out, audit_path=None, *, inventory=None):
    if inventory is None:
        if audit_path:
            inventory = load_inventory(audit_path)
        else:
            from bg_audit import audit

            inventory = audit(blend)
            write_json(out / "audit.json", inventory)
    plan = plan_relink(inventory, search_dirs)
    plan.update(blend=str(blend), search_dirs=[row["path"] for row in plan["directory_stats"]])
    destination = out / "relink_plan.json"
    write_json(destination, plan)
    return plan, destination


def read_selections(path, blend, audit):
    data = load_json(path)
    if isinstance(data, list):
        data = {"selections": data}
    if data.get("blend") and Path(data["blend"]).resolve() != blend:
        raise ValueError("寻回方案对应另一个源工程。")
    search_dirs = [Path(item).resolve(strict=True) for item in data.get("search_dirs", [])]
    items = {item["id"]: item for item in data.get("items", [])}
    rows = data.get("selections", list(items.values()))
    missing = missing_items(audit)
    replacements, rejected = {}, []
    for row in rows:
        selection = {**items.get(row.get("id"), {}), **row}
        candidate = selection.get("selected_candidate") or selection.get("candidate_path")
        if not selection.get("selected", selection.get("default_selected", "selections" in data)) or not candidate:
            continue
        live = missing.get(selection.get("id"))
        if live is None:
            live = next((item for item in missing.values()
                         if all(item[key] == selection.get(key) for key in
                                ("original_missing_path", "datablock_type", "datablock_name", "owner"))), None)
        if live is None or not live["issue"].get("ref_id"):
            rejected.append({"id": selection.get("id"), "reason": "源工程的缺失引用已变化，无法定位。"})
            continue
        candidate = Path(candidate).resolve(strict=True)
        if search_dirs and not any(inside(candidate, root) for root in search_dirs):
            raise ValueError(f"选中的资源位于搜索目录之外：{candidate}")
        if not candidate.is_dir() and (not candidate.is_file() or not candidate.stat().st_size):
            raise ValueError(f"选中的资源无法读取或为空文件：{candidate}")
        missing_path = live["original_missing_path"]
        suffix = Path(missing_path).suffix.casefold()
        expects_directory = directory_candidate(live["issue"], Path(missing_path))
        if expects_directory:
            if not candidate.is_dir():
                raise ValueError(f"选中的缓存目标必须是目录：{candidate.name}")
        elif not candidate.is_file() or (suffix and candidate.suffix.casefold() != suffix
                                         and not {suffix, candidate.suffix.casefold()} <= IMAGE_EXTENSIONS):
            raise ValueError(f"选中的资源格式与缺失引用不匹配：{candidate.name}")
        tiled = live["tile"] is not None
        number = live["tile"] if tiled else live["number"]
        if number is not None and numbering(candidate.stem, tiled)[1] != number:
            raise ValueError(f"选中的瓦片或序列帧编号不匹配：{candidate.name}")
        key = live["issue"]["ref_id"], missing_path
        if key in replacements and replacements[key] != str(candidate):
            raise ValueError(f"同一缺失引用选择了多个资源：{missing_path}")
        replacements[key] = str(candidate)
    return replacements, rejected, search_dirs

