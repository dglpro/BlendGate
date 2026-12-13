# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare version inventories and matching sampled frames."""

from collections import defaultdict
from hashlib import sha256
import json
from math import gcd, lcm
from pathlib import Path
from zipfile import BadZipFile

from bg_common import generate_diff_heatmap, inside, load_json, sha256 as file_hash, status_of, utc_now, write_json


def history_file(path):
    if path.is_file() and path.suffix.casefold() == ".json":
        return path
    if path.is_dir():
        for name in ("result.json", "audit.json"):
            candidate = path / name
            if candidate.is_file():
                record = load_json(candidate)
                if any(key in record for key in ("references", "audit", "acceptance")):
                    return candidate
    return None


def owner_labels(audit):
    entry = Path(audit.get("entry", "."))
    labels = {str(entry): ()}
    libraries = [ref for ref in audit.get("references", []) if ref["kind"] == "LIBRARY"]
    for _ in range(len(libraries) + 1):
        changed = False
        for ref in libraries:
            parent = labels.get(ref["owner"])
            if parent is not None and ref["resolved"] not in labels:
                labels[ref["resolved"]] = (*parent, ref["name"])
                changed = True
        if not changed:
            break
    return labels


def dependency_rows(audit):
    owners = owner_labels(audit)
    records = defaultdict(list)
    for ref in audit.get("references", []):
        owner = owners.get(ref.get("owner"), (Path(ref.get("owner") or "").name,))
        kind = ref.get("kind") or "OTHER"
        base = tuple(ref.get("locator") or (kind, ref.get("name") or ""))
        base = json.dumps(base, ensure_ascii=False)
        rows = [(row, False) for row in ref.get("files", [])] + [(row, True) for row in ref.get("packed_files", [])]
        for row, packed in rows:
            path = row.get("path") or row.get("real_path") or row.get("raw") or ref.get("raw")
            exists = packed or row.get("exists", False)
            fingerprint = row.get("sha256")
            unit = row.get("tile")
            if unit is None:
                unit = row.get("number")
            if unit is None:
                unit = row.get("relative")
            key = (owner, kind, base, str(unit), packed)
            records[key].append({"kind": kind, "name": ref.get("name"), "path": path,
                                 "bytes": row.get("bytes", 0), "colorspace": ref.get("colorspace"),
                                 "sha256": fingerprint, "format": ref.get("format"), "exists": exists})
    for rows in records.values():
        rows.sort(key=lambda row: (row["path"] or "", row["sha256"] or ""))
    return records


def inventory(record, history=None):
    acceptance = record.get("acceptance") or {}
    audit = acceptance.get("delivery_audit") or record.get("audit") or record
    if not isinstance(audit, dict) or "references" not in audit:
        raise ValueError("对比输入没有依赖审计记录。")
    issues = record.get("issues", audit.get("issues", []))
    manifest = acceptance.get("manifest") or {}
    size = audit.get("size", {})
    if manifest:
        total = sum(row["bytes"] for row in manifest["files"])
    else:
        library_bytes = sum(row["bytes"] for row in size.get("categories", []) if row["category"] == "LIBRARY")
        entry_bytes = audit.get("entry_bytes")
        if entry_bytes is None and audit.get("entry") and Path(audit["entry"]).is_file():
            entry_bytes = Path(audit["entry"]).stat().st_size
        total = size.get("external_bytes", 0) + (entry_bytes if entry_bytes is not None else
                                                max(0, size.get("blend_disk_bytes", 0) - library_bytes))
    renders = {}
    for frame in acceptance.get("renders", {}).get("delivery", {}).get("frames", []):
        if not frame.get("image"):
            continue
        path = Path(frame["image"])
        if history and not path.is_file():
            path = history.parent / "renders" / path.name
        if path.is_file():
            renders[frame["frame"]] = str(path)
    return {"audit": audit, "issues": issues, "status": record.get("status") or status_of(issues),
            "total_bytes": total, "renders": renders, "dependencies": dependency_rows(audit),
            "zip_integrity": record.get("zip_integrity")}


def changed_values(left, right):
    changes = {}
    for field in ("bytes", "sha256", "path", "colorspace", "format", "exists"):
        if field == "sha256" and (left[field] is None or right[field] is None):
            continue
        if left[field] != right[field]:
            changes[field] = {"left": left[field], "right": right[field]}
    return changes


def dependency_changes(before, after):
    changes = {"added": [], "removed": [], "modified": [], "unchanged_count": 0}
    for key in sorted(before.keys() | after.keys()):
        left, right = list(before.get(key, ())), list(after.get(key, ()))
        for row in left[:]:
            if row in right:
                right.remove(row)
                left.remove(row)
                changes["unchanged_count"] += 1
        for lrow, rrow in zip(left, right):
            fields = changed_values(lrow, rrow)
            if fields:
                changes["modified"].append({"left": lrow, "right": rrow, "changes": fields})
            else:
                changes["unchanged_count"] += 1
        changes["removed"].extend(left[len(right):])
        changes["added"].extend(right[len(left):])
    return changes


def blockers(side):
    labels = owner_labels(side["audit"])
    return {(row["code"], labels.get(row.get("owner"), ()), row.get("kind") or "", row.get("name") or "",
             Path(row.get("path") or "").name.casefold(), row.get("tile"), row.get("number"),
             tuple(row.get("frames", []))): row
            for row in side["issues"] if row["severity"] == "FAIL"}


def compare(left, right, left_label, right_label):
    lblocks, rblocks = blockers(left), blockers(right)
    lmeta = left["audit"].get("scene_meta", {})
    rmeta = right["audit"].get("scene_meta", {})
    if not lmeta:
        lmeta = left["audit"].get("geometry", {})
    if not rmeta:
        rmeta = right["audit"].get("geometry", {})
    delta = right["total_bytes"] - left["total_bytes"]
    meta = []
    for field in sorted(lmeta.keys() | rmeta.keys()):
        before, after = lmeta.get(field), rmeta.get(field)
        if field == "color_management":
            for sub in ("view_transform", "look"):
                old, new = (before or {}).get(sub), (after or {}).get(sub)
                if old != new:
                    meta.append({"field": sub, "left": old, "right": new})
        elif before != after:
            meta.append({"field": field, "left": before, "right": after})
    return {
        "schema_version": 1, "generated_at": utc_now(),
        "summary": {"left_label": left_label, "right_label": right_label,
                    "status_transition": f"{left['status']} -> {right['status']}",
                    "blockers_left": len(lblocks), "blockers_right": len(rblocks),
                    "blocker_delta": len(rblocks) - len(lblocks),
                    "warning_delta": (sum(row["severity"] == "WARN" for row in right["issues"]) -
                                      sum(row["severity"] == "WARN" for row in left["issues"])),
                    "dependency_count_delta": (sum(map(len, right["dependencies"].values())) -
                                               sum(map(len, left["dependencies"].values()))),
                    "total_bytes_left": left["total_bytes"], "total_bytes_right": right["total_bytes"],
                    "total_bytes_delta": delta,
                    "total_bytes_delta_pct": round(100 * delta / left["total_bytes"], 4) if left["total_bytes"] else
                    (0.0 if not delta else None)},
        "scene_meta_changes": meta,
        "dependency_changes": dependency_changes(left["dependencies"], right["dependencies"]),
        "blocker_changes": {"resolved": [lblocks[k] for k in sorted(lblocks.keys() - rblocks.keys(), key=str)],
                            "introduced": [rblocks[k] for k in sorted(rblocks.keys() - lblocks.keys(), key=str)],
                            "persisting": [rblocks[k] for k in sorted(lblocks.keys() & rblocks.keys(), key=str)]},
        "frame_diffs": [],
    }


def audit_side(path, out, unpack):
    history = history_file(path)
    if history:
        return {"kind": "history", "inventory": inventory(load_json(history), history)}
    from bg_audit import audit, issue
    from bg_cli import zip_fault

    integrity = None
    try:
        root, entry, integrity = unpack(path, None, out)
        fault = zip_fault(integrity, path)
    except (BadZipFile, ValueError) as error:
        if not path.is_file() or path.suffix.casefold() != ".zip":
            raise
        fault = issue("ZIP_UNSAFE", "FAIL", {"name": path.name, "resolved": str(path)},
                      detail="压缩包无法安全解压。", diagnostic=str(error))
    if fault:
        return {"kind": "fault", "inventory": inventory({"audit": {"entry": str(path), "references": [], "issues": [fault]},
                                                         "zip_integrity": integrity})}
    if entry is None:
        raise ValueError(f"交付包内无入口工程：{path.name}")
    enforce = path.is_dir() or integrity is not None
    if enforce and inside(out, root):
        raise ValueError("对比产物必须写入交付目录之外。")
    record = audit(entry, package_root=root if enforce else None)
    return {"kind": "live", "entry": entry, "out": out, "record": record, "integrity": integrity}


def common_diff_frames(left_stage, right_stage, options):
    if not options or any(stage["kind"] == "fault" for stage in (left_stage, right_stage)):
        return []
    limit = options["max_frames"]
    left_hist = left_stage["inventory"]["renders"] if left_stage["kind"] == "history" else None
    right_hist = right_stage["inventory"]["renders"] if right_stage["kind"] == "history" else None
    if left_hist is not None and right_hist is not None:
        return sorted(left_hist.keys() & right_hist.keys())[:limit]

    def live_bounds(stage):
        geom = stage["record"].get("geometry") or {}
        meta = stage["record"].get("scene_meta") or {}
        return geom.get("frame_start"), geom.get("frame_end"), max(1, int(meta.get("frame_step") or 1))

    if left_stage["kind"] == "live" and right_stage["kind"] == "live":
        ls, le, lstep = live_bounds(left_stage)
        rs, re, rstep = live_bounds(right_stage)
        if None in (ls, le, rs, re):
            return []
        start, end = max(ls, rs), min(le, re)
        stride = gcd(lstep, rstep)
        if start > end or (rs - ls) % stride:
            return []
        # Solve for the first overlapping frame on both scenes' frame-step grids.
        offset = (rs - ls) // stride * pow(lstep // stride, -1, rstep // stride)
        step = lcm(lstep, rstep)
        first = start + (ls + lstep * offset - start) % step
        timeline = range(first, end + 1, step)
        if not timeline:
            return []
        last = timeline[-1]
        mid = timeline[(len(timeline) - 1) // 2]
        merged_issues = [*left_stage["record"].get("issues", []), *right_stage["record"].get("issues", [])]
        missing = sorted({f for i in merged_issues if i.get("code") == "MISSING_FRAME"
                          for f in i.get("frames", []) if f in timeline})
        if limit == 1:
            return [min(missing, key=lambda f: abs(f - mid)) if missing else mid]
        chosen = list(dict.fromkeys([first, last, mid, *missing]))
        return sorted(chosen[:limit])

    live = left_stage if left_stage["kind"] == "live" else right_stage
    hist = right_hist if left_stage["kind"] == "live" else left_hist
    if not hist:
        return []
    ls, le, _ = live_bounds(live)
    if ls is None or le is None:
        return sorted(hist.keys())[:limit]
    overlap = sorted(f for f in hist.keys() if ls <= f <= le)
    return overlap[:limit]


def finalize_side(stage, options, shared_frames):
    if stage["kind"] != "live":
        return stage["inventory"]
    record = stage["record"]
    render_record = {}
    if options and shared_frames and not any(
            row["code"] in {"PATH_ESCAPE", "USD_READ_FAILED", "VERSION_INCOMPATIBLE"} for row in record["issues"]):
        from bg_audit import issue
        from bg_verify import render

        if not any(ref.get("cache_may_write") for ref in record["references"]):
            render_record = render(stage["entry"], stage["out"] / "renders", shared_frames,
                                   options, record["references"], "version")
            if render_record["exit_code"] or len(render_record["frames"]) != len(shared_frames):
                record["issues"].append(issue("VISUAL_VERIFY", "FAIL", detail="版本抽帧未全部完成。"))
    return inventory({"audit": record, "acceptance": {"delivery_audit": record,
                      "renders": {"delivery": render_record}}, "zip_integrity": stage["integrity"]})


def frame_diffs(left, right, out, frames):
    results = []
    available = left.keys() & right.keys()
    for frame in (number for number in frames if number in available):
        first, second = left[frame], right[frame]
        path = out / f"diff_heatmap_F{frame:04}.png"
        try:
            metrics = generate_diff_heatmap(first, second, path)
        except ValueError:
            results.append({"frame": frame, "left_image": first, "right_image": second,
                            "heatmap_image": None, "mad_pct": None, "max_diff_pct": None,
                            "changed_pixel_pct": None, "detail": "画面尺寸不同，无法进行逐像素比较。"})
        else:
            results.append({"frame": frame, "left_image": first, "right_image": second,
                            "heatmap_image": str(path), **metrics})
    return results


def render_diff_html(path, result, lang="zh-CN"):
    from bg_report import (FIELD_LABELS, STATUS_LABELS, category, display_path, document, facts, frame_card,
                           frame_sheets, h, header, issue_row, section, table, value_label)
    from bg_report_copy import copy_for

    tr = copy_for(lang)
    summary = result["summary"]
    date = result["generated_at"][:10]
    digest = sha256(json.dumps(result, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    number = f"BG-{date.replace('-', '')}-{int(digest[:8], 16) % 10000:04}"
    transition = " → ".join(tr(STATUS_LABELS.get(value, "状态未记录")) for value in summary["status_transition"].split(" -> "))
    pct = summary["total_bytes_delta_pct"]
    fields = [("左侧版本", h(summary["left_label"])), ("右侧版本", h(summary["right_label"])),
              ("验收变化", h(transition)), ("阻断 / 警告变化", f"{summary['blocker_delta']:+} / {summary['warning_delta']:+}"),
              ("依赖数量变化", f"{summary['dependency_count_delta']:+}"),
              ("体积变化", f"{summary['total_bytes_left']:,} → {summary['total_bytes_right']:,} {tr('字节')}"),
              ("增减比例", f"{pct:+.2f}%" if pct is not None else tr("左侧未记录体积"))]
    title = tr("版本交付变更对照单")
    content = header("BlendGate", title, title, number, date, tr)
    content += section(tr("版本概要"), facts(fields, tr))
    meta = [(h(tr(FIELD_LABELS.get(row["field"], "场景设置"))), h(value_label(row["left"], lang)), h(value_label(row["right"], lang)))
            for row in result["scene_meta_changes"]]
    content += section(tr("场景规格变化"), table(("项目", "左侧版本", "右侧版本"), meta, tr))
    changes = result["dependency_changes"]
    for key, title in (("added", "新增依赖"), ("removed", "移除依赖")):
        rows = [(h(category(row["kind"], tr)), h(row["name"]), display_path(row["path"]), f"{row['bytes']:,}")
                for row in changes[key]]
        content += section(tr(title), table(("类别", "名称", "文件路径", "字节"), rows, tr))
    rows = [(h(row["left"]["name"]), display_path(row["left"]["path"]), display_path(row["right"]["path"]),
             h((", " if lang == "en-US" else "、").join(tr(FIELD_LABELS.get(field, "场景设置")) for field in row["changes"])))
            for row in changes["modified"]]
    content += section(tr("变更依赖"), table(("名称", "左侧文件", "右侧文件", "变更"), rows, tr))
    for key, title in (("resolved", "已解决阻断"), ("introduced", "新增阻断"), ("persisting", "仍存在的阻断")):
        rows = [issue_row(row, index, lang) for index, row in enumerate(result["blocker_changes"][key], 1)]
        content += section(tr(title), table(("序号", "问题类别", "涉及对象", "处理结果"), rows, tr, "faults"))
    cards = []
    for row in result["frame_diffs"]:
        delta = row["mad_pct"]
        caption = tr("第 {frame} 帧", frame=row["frame"]) + " · " + (
            tr("画面尺寸不同，无法进行逐像素比较。") if delta is None else tr("平均差异 {delta}%", delta=f"{delta:.2f}"))
        cards.append(frame_card(row["left_image"], row["right_image"], row["heatmap_image"], caption,
                                ("左侧版本渲染", "右侧版本渲染"), tr))
    content += frame_sheets(cards, tr("没有可以共同对照的抽帧。"), tr)
    document(path, title, content, digest, lang)


def run_diff(left_path, right_path, out, unpack, options, lang="zh-CN", labels=(None, None)):
    stages = [audit_side(path, out / name, unpack) for name, path in
              (("left", left_path), ("right", right_path))]
    shared_frames = common_diff_frames(stages[0], stages[1], options)
    sides = [finalize_side(stage, options, shared_frames) for stage in stages]
    left, right = sides
    result = compare(left, right, labels[0] or left_path.name, labels[1] or right_path.name)
    input_issues = [row for stage in stages if stage["kind"] == "fault" for row in stage["inventory"]["issues"]]
    if input_issues:
        result["input_issues"] = input_issues
    if options and left["renders"] and right["renders"]:
        result["frame_diffs"] = frame_diffs(left["renders"], right["renders"], out, shared_frames)
    result["zip_integrity"] = {key: side["zip_integrity"] for key, side in zip(("left", "right"), sides)
                               if side["zip_integrity"]}
    write_json(out / "diff_report.json", result)
    render_diff_html(out / "diff_report.html", result, lang)
    return result

