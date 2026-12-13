# SPDX-License-Identifier: GPL-3.0-or-later
"""Containment, linked geometry, manifest, and visual acceptance gates."""

from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import re
import subprocess
from threading import Timer

import bpy
import numpy as np

from bg_audit import audit, issue, sequence_strips
from bg_common import (MANIFEST, PROGRESS_PREFIX, blender_command, blender_env, checked_manifest, event,
                       generate_diff_heatmap, inside, load_json, open_scene, package_options, path_key, read_rgb,
                       read_rgba, rgb_difference, runtime_directory, write_diff_heatmap, write_json)

WARNING = re.compile(r"Cannot read|not found|Unable to open|\bMissing\b|Error loading|failed to (?:open|load)", re.I)


def manifest_gate(root, *, check_hashes=True, **options):
    try:
        return checked_manifest(root, check_hashes=check_hashes, **options), []
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        detail = str(exc) if type(exc) is ValueError else "无法读取清单，或清单字段和编码不完整。"
        return None, [issue("MANIFEST_INVALID", "FAIL", {"resolved": str(root / MANIFEST)}, detail=detail,
                            suggestion="恢复原始交付文件与对应的 SHA-256 清单。", diagnostic=str(exc))]


def compare_geometry(source, delivery, *, check_library_count=True):
    if source is None:
        return []
    result = []
    for field, label, code in (
        ("visible_mesh_objects", "可见网格数", "OBJECT_DROPPED"), ("total_vertices", "顶点总数", "OBJECT_DROPPED"),
        ("library_count", "外链库数", "LIBRARY_MISSING"), ("camera", "活动相机", "OBJECT_DROPPED"),
        ("frame_start", "起始帧", "OBJECT_DROPPED"), ("frame_end", "结束帧", "OBJECT_DROPPED"),
        ("snapshot_frame", "基线记录帧", "OBJECT_DROPPED"), ("bbox", "世界坐标包围盒", "OBJECT_DROPPED"),
    ):
        if field == "library_count" and not check_library_count:
            continue
        before, after = source[field], delivery[field]
        same = before == after
        if field == "bbox" and before["min"] is not None and after["min"] is not None:
            same = all(math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-6)
                       for edge in ("min", "max") for a, b in zip(before[edge], after[edge]))
        if not same:
            if field == "bbox":
                bounds = lambda value: "无" if value["min"] is None else f"{value['min']} 至 {value['max']}"
                before, after = bounds(before), bounds(after)
            result.append(issue(code, "FAIL", detail=f"{label}与源工程不一致：{before} → {after}。", field=field,
                                suggestion="核对源工程的几何对象、场景设置及外链库。"))
    return result


def select_frames(geometry, issues, limit, frame_step=1):
    first, last = geometry["frame_start"], geometry["frame_end"]
    timeline = range(first, last + 1, frame_step)
    last = timeline[-1]
    mid = timeline[(len(timeline) - 1) // 2]
    missing = sorted({f for i in issues if i["code"] == "MISSING_FRAME" for f in i["frames"] if first <= f <= last})
    if limit == 1:
        picked = min(missing, key=lambda f: abs(f - mid)) if missing else mid
        return [picked], sorted(set(missing) - {picked})
    chosen = list(dict.fromkeys([first, last, mid, *missing]))
    selected = sorted(chosen[:limit])
    return selected, sorted(set(missing) - set(selected))


def percent(mask):
    return round(float(mask.mean()) * 100, 4)


def pixel_metrics(rgb, delta=None, strength=None):
    red, green, blue = np.moveaxis(rgb, -1, 0)
    result = {"size": [rgb.shape[1], rgb.shape[0]],
              "magenta_percent": percent((red >= .8) & (green <= .2) & (blue >= .8)),
              "black_percent": percent((rgb == 0).all(axis=2)),
              "near_black_percent": percent(rgb.max(axis=2) <= .03)}
    if delta is not None:
        result.update(changed_percent=percent(strength > 8 / 255),
                      exact_changed_percent=percent(strength != 0),
                      mean_channel_error_percent=round(float(delta.mean()) * 100, 4))
    return result


def analyze_frame(row, rgb, baseline=None, reference=None, *, external_baseline=False):
    image = Path(row["image"])
    heatmap = image.with_name(f"diff_heatmap_F{row['frame']:04}.png")
    if reference is None:
        reference = rgb
    if rgb.shape != reference.shape:
        raise ValueError(f"画面对比尺寸不一致：{baseline.name} / {image.name}")
    delta, strength = rgb_difference(reference, rgb)
    metrics = pixel_metrics(rgb, delta, strength) if baseline else pixel_metrics(rgb)
    # Generated frames are 8 bit PNGs. Preserve the old clipping behavior for
    # external baselines that Blender decodes with channels outside [0, 1].
    if external_baseline and (np.any(reference < 0) or np.any(reference > 1)):
        reference = np.clip(reference, 0.0, 1.0)
        delta, strength = rgb_difference(reference, rgb)
    diff = write_diff_heatmap(reference, delta, strength, heatmap)
    return {**row, "baseline": str(baseline) if baseline else None, "heatmap_path": str(heatmap),
            "matches_baseline": baseline is not None and not np.any(strength), **diff, **metrics}


def render_worker(request):
    """Executed by a fresh Blender so native C/C++ diagnostics are capturable."""
    scene = open_scene(bpy, Path(request["entry"]))
    out = Path(request["out"])
    has_strips = bool(list(sequence_strips(scene)))
    use_sequencer = has_strips and scene.render.use_sequencer
    if scene.camera is None and not use_sequencer:
        write_json(out / "render_metrics.json", [])
        write_json(out / "render_failure.json", {"code": "CAMERA_MISSING"})
        return
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = request["samples"]
    scene.cycles.seed = 0
    scene.cycles.use_animated_seed = False
    if hasattr(scene.cycles, "use_denoising"):
        scene.cycles.use_denoising = False
    scene.render.threads_mode = "FIXED"
    scene.render.threads = request.get("threads") or max(4, min(os.cpu_count() or 4, 16))
    scene.render.resolution_x, scene.render.resolution_y = request["resolution"]
    scene.render.resolution_percentage = 100
    scene.render.use_border = False
    scene.render.use_multiview = False
    scene.render.use_sequencer = use_sequencer
    # File Output compositor nodes can write paths stored in the opened .blend.
    scene.render.use_compositing = False
    scene.render.use_stamp = False
    scene.render.dither_intensity = 0.0
    # Blender 5.2 can create a blender_tx folder beside each source texture.
    # Verification must leave both the source and every manifested byte untouched.
    for item in bpy.data.scenes:
        item.render.use_render_cache = False
        if request.get("strict_ab"):
            item.render.use_persistent_data = False
        if hasattr(item.render, "use_texture_cache"):
            item.render.use_texture_cache = False
            item.render.use_auto_generate_texture_cache = False
    if hasattr(scene.render.image_settings, "media_type"):
        scene.render.image_settings.media_type = "IMAGE"
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.color_depth = "8"
    observations = []
    for index, frame in enumerate(request["frames"], 1):
        event("render_frame", "正在渲染抽检帧", frame=frame, current=index, total=len(request["frames"]),
              role=request["role"])
        image = out / f"frame_{frame:04}.png"
        scene.frame_set(frame)
        scene.render.filepath = str(image)
        status = bpy.ops.render.render(write_still=True)
        if status != {"FINISHED"} or not image.is_file():
            raise RuntimeError(f"Frame {frame} failed to render: {status}")
        row = {"frame": frame, "image": str(image)}
        if not request.get("defer_analysis"):
            baseline = Path(request["baseline"]) / image.name if request.get("baseline") else None
            if baseline and not baseline.is_file():
                raise FileNotFoundError(f"Missing baseline frame: {baseline}")
            rgb = read_rgb(image)
            reference = (rgb if baseline == image else read_rgb(baseline)) if baseline else None
            row = analyze_frame(row, rgb, baseline, reference, external_baseline=baseline is not None)
        observations.append(row)
        write_json(out / "render_metrics.json", observations)


def warning_context(line, frame, refs):
    hits = []
    missing_images = {}
    text = line.replace("\\", "/").casefold()
    for ref in refs:
        for file in ref["files"]:
            if file.get("frames") and frame is not None and frame not in file["frames"]:
                continue
            path = file["path"].replace("\\", "/")
            context = {"name": ref["name"], "path": file["path"], "objects": ref["objects"],
                       "materials": ref["materials"], "tile": file.get("tile")}
            if path.casefold() in text or Path(path).name.casefold() in text:
                hits.append({**context, "attribution": "filename"})
            if ref["kind"] == "IMAGE" and not file["exists"]:
                missing_images.setdefault(path, []).append({**context, "attribution": "matching_frame_gap"})
    aggregate = re.search(r"failed to load (\d+) image files?\b", text)
    if not hits and aggregate and int(aggregate[1]) == len(missing_images):
        hits = [match for candidates in missing_images.values() for match in candidates]
    return {"frame": frame, "message": line, "references": hits}


def render(entry, out, frames, options, refs, role, baseline=None, *, executable=None, threads=None, defer_analysis=False):
    out.mkdir(parents=True)
    write_json(out / "request.json", {"entry": str(entry), "out": str(out), "frames": frames,
                                    "role": role, "baseline": str(baseline) if baseline else None, **options,
                                    **({"threads": threads} if threads else {}),
                                    **({"defer_analysis": True} if defer_analysis else {})})
    log = out / "blender.log"
    command = blender_command(Path(__file__).with_name("bg_cli.py"), ["_render", out / "request.json"], executable)
    if threads:
        command[1:1] = ["--threads", str(threads)]
    warnings = []
    frame = None
    with subprocess.Popen(command, cwd=out, env=blender_env(runtime_directory(out, ".runtime")), stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace") as proc:
        timeout = Timer(options["timeout"], proc.kill)
        timeout.daemon = True
        timeout.start()
        try:
            with log.open("w", encoding="utf-8") as stream:
                for line in proc.stdout:
                    stream.write(line)
                    if line.startswith(PROGRESS_PREFIX):
                        fields = json.loads(line[len(PROGRESS_PREFIX):])
                        frame = fields.get("frame")
                        event(**fields)
                    elif WARNING.search(line):
                        warnings.append(warning_context(line.strip(), frame, refs))
            code = proc.wait()
        finally:
            timeout.cancel()
            if proc.poll() is None:
                proc.kill()
    metrics = out / "render_metrics.json"
    failure = out / "render_failure.json"
    return {"exit_code": code, "log": str(log), "frames": load_json(metrics) if metrics.exists() else [],
            "warnings": warnings, **({"failure": load_json(failure)["code"]} if failure.exists() else {})}


AB_LIMITS = {"mad_pct": .10, "changed_pixel_pct": .50, "max_diff_pct": 12., "alpha_changed_pct": .50}


def ab_metrics(before, after):
    """Return unrounded percentages. Rendered RGBA is measured in encoded PNG space."""
    if (before.shape != after.shape or before.ndim != 3 or before.shape[2] != 4 or not before.size
            or not np.isfinite(before).all() or not np.isfinite(after).all()):
        raise ValueError("Invalid or mismatched RGBA frames")
    delta, strength = rgb_difference(before[..., :3], after[..., :3])
    alpha = np.abs(before[..., 3] * 255 - after[..., 3] * 255)
    return {"mad_pct": float(delta.mean(dtype=np.float64)) * 100,
            "changed_pixel_pct": float((strength > .02).mean()) * 100,
            "max_diff_pct": float(strength.max()) * 100,
            "alpha_changed_pct": float((alpha > 2).mean()) * 100}


def _ab_frame(path):
    # Recover exact 8-bit samples before subtraction (two alpha steps are allowed).
    rgba = read_rgba(path, raw=True)
    if not np.isfinite(rgba).all():
        raise ValueError("Non-finite PNG frame")
    return np.rint(rgba * 255).astype(np.float64) / 255


def analyze_render_pair(baseline, delivery, *, strict=False):
    """Decode each generated PNG once, keeping at most one pair in memory."""
    before = {row["frame"]: row for row in baseline["frames"]}
    after = {row["frame"]: row for row in delivery["frames"]}
    if strict and (len(before) != len(baseline["frames"]) or len(after) != len(delivery["frames"])):
        delivery["failure"] = "DUPLICATE_SAMPLE"
    baseline_ready = baseline["exit_code"] == 0 and not baseline.get("failure")
    baseline_rows, delivery_rows = [], []
    baseline_error = delivery_error = None
    for frame in sorted(before.keys() | after.keys()):
        path = rgb = None
        if frame in before and baseline_error is None:
            try:
                path = Path(before[frame]["image"])
                if strict:
                    reference = _ab_frame(path)
                    rgb = reference[..., :3]
                else:
                    rgb = read_rgb(path)
                baseline_rows.append(analyze_frame(before[frame], rgb))
            except (OSError, RuntimeError, ValueError) as error:
                baseline_error = error
        if frame in after and delivery_error is None:
            try:
                compare = baseline_ready and baseline_error is None
                if compare and path is None:
                    raise FileNotFoundError(f"Missing baseline frame: {frame}")
                row = after[frame]
                if strict:
                    if not compare:
                        raise ValueError("Unusable A/B baseline")
                    candidate = _ab_frame(row["image"])
                    raw = ab_metrics(reference, candidate)
                    measured = analyze_frame(row, candidate[..., :3], path, rgb)
                    measured.update({key: round(value, 4) for key, value in raw.items()})
                    measured["exceeded"] = [key for key, limit in AB_LIMITS.items() if raw[key] > limit]
                    delivery_rows.append(measured)
                else:
                    delivery_rows.append(analyze_frame(row, read_rgb(row["image"]), path if compare else None,
                                                       rgb if compare else None))
            except (OSError, RuntimeError, ValueError) as error:
                delivery_error = error

    if not strict and baseline_ready and baseline_error is not None:
        # A failed baseline must not influence any delivery metric or its gate.
        delivery_rows, delivery_error = [], None
        try:
            for row in after.values():
                delivery_rows.append(analyze_frame(row, read_rgb(row["image"])))
        except (OSError, RuntimeError, ValueError) as error:
            delivery_error = error

    for result, rows, error in ((baseline, baseline_rows, baseline_error), (delivery, delivery_rows, delivery_error)):
        log = Path(result["log"])
        if error is not None:
            result["exit_code"] = result["exit_code"] or 2
            with log.open("a", encoding="utf-8") as stream:
                stream.write(f"Frame analysis failed: {error}\n")
        if result["frames"]:
            write_json(log.with_name("render_metrics.json"), rows)
        result["frames"] = rows


def compare_repaired_frames(source, acceptance, out, options):
    frames = acceptance["renders"].get("delivery", {}).get("frames", [])
    if (not frames or any(ref.get("cache_may_write") for ref in source["references"]) or
            any(row["code"] in {"USD_READ_FAILED", "PATH_ESCAPE"} for row in source["issues"])):
        return
    baseline = render(Path(source["entry"]), out / "baseline", [row["frame"] for row in frames], options,
                      source["references"], "before_relink")
    acceptance["renders"]["baseline"] = baseline
    images = {row["frame"]: Path(row["image"]) for row in baseline["frames"]}
    for row in frames:
        if row["frame"] not in images:
            continue
        before = images[row["frame"]]
        row.update(generate_diff_heatmap(before, Path(row["image"]), Path(row["heatmap_path"])))
        row.update(baseline=str(before), comparison="before_relink")


def available_memory_bytes():
    if os.name == "nt":
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX(dwLength=ctypes.sizeof(MEMORYSTATUSEX))
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return int(stat.ullAvailPhys)
        except Exception:
            return None
    try:
        pages = os.sysconf("SC_AVPHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and page_size > 0:
            return int(pages * page_size)
    except (AttributeError, OSError, ValueError):
        return None
    return None


def should_render_sequential(source_audit, delivery):
    """Avoid spawning two concurrent Cycles workers when scene weight or free RAM risks OOM."""
    source_size = (source_audit or {}).get("size") or {}
    delivery_size = (delivery or {}).get("size") or {}
    blend_bytes = max(
        int(source_size.get("blend_disk_bytes", 0)),
        int(delivery_size.get("blend_disk_bytes", 0)),
        int((source_audit or {}).get("entry_bytes", 0)),
        int((delivery or {}).get("entry_bytes", 0)),
    )
    packed_bytes = max(int(source_size.get("packed_bytes", 0)), int(delivery_size.get("packed_bytes", 0)))
    vertices = max(
        int(((source_audit or {}).get("geometry") or {}).get("total_vertices", 0)),
        int(((delivery or {}).get("geometry") or {}).get("total_vertices", 0)),
    )
    if blend_bytes >= 64 * 1024 * 1024 or packed_bytes >= 64 * 1024 * 1024 or vertices >= 400_000:
        return True
    avail = available_memory_bytes()
    return avail is not None and avail < 6 * 1024 * 1024 * 1024


def verify(entry, root, out, options, source_audit=None, baseline_frames=None, initial_issues=(), zip_integrity=None,
           *, preverified_manifest=None, known_hashes=None, strict_ab=False):
    event("verify", "正在核对交付路径与工程完整性", path=str(entry))
    integrity = dict(zip_integrity) if zip_integrity is not None else None
    zip_fields = {"zip_integrity": integrity} if integrity is not None else {}
    verified_hashes = {}
    manifest, manifest_issues = manifest_gate(root, check_hashes=True, preverified_manifest=preverified_manifest,
                                              known_hashes=known_hashes,
                                              manifest_sha256=(integrity or {}).get("manifest_sha256"),
                                              allowed_extra=(integrity or {}).get("extra_files", ()),
                                              verified_hashes=verified_hashes, selected_entry=entry)
    if manifest_issues and integrity is not None and integrity["integrity_status"] == "VERIFIED":
        integrity["integrity_status"] = "TAMPERED"
    manifest_verified_keys = {path_key(p) for p in verified_hashes} if manifest is not None else set()
    delivery = audit(entry, package_root=root, hash_cache=dict(verified_hashes) if manifest else None)
    metadata = package_options(manifest)
    issues = [*initial_issues, *manifest_issues, *delivery["issues"]]
    if manifest is not None and manifest_verified_keys:
        unlisted_used = set()
        package_root = root.resolve()
        for ref in delivery.get("references", []):
            if ref.get("packed") or ref.get("bundled_system_asset"):
                continue
            for row in ref.get("files", []):
                if not row.get("exists"):
                    continue
                cpath = Path(row["real_path"])
                if inside(cpath, package_root) and path_key(cpath) not in manifest_verified_keys:
                    unlisted_used.add(cpath.resolve().relative_to(package_root).as_posix())
        if unlisted_used:
            unlisted_used = sorted(unlisted_used)
            if integrity is not None:
                integrity.update(integrity_status="TAMPERED", unlisted_used_files=unlisted_used)
            issues.append(issue(
                "ZIP_TAMPERED" if integrity is not None else "MANIFEST_INVALID", "FAIL",
                {"resolved": str(Path(root) / MANIFEST)},
                detail=f"交付工程引用了 {len(unlisted_used)} 个未登记在 SHA-256 指纹清单中的文件（如 {unlisted_used[0]}），已阻断验收。",
                suggestion="请重新打包以生成完整覆盖所有依赖的 SHA-256 指纹清单。"))
    source_geometry = source_audit.get("geometry") if source_audit else None
    if any(row["code"] == "VERSION_INCOMPATIBLE" for row in issues):
        return {"delivery_audit": delivery, "package_root": str(root), "source_geometry": source_geometry,
                "render_options": options, "issues": issues, "manifest": manifest, "renders": {},
                "selected_frames": [], "unselected_missing_frames": [], "visual_skipped": True,
                "visual_skip_reason": "工程版本门禁未通过。", **metadata, **zip_fields}
    bundled_refs = [ref for ref in (source_audit or {}).get("references", []) if ref.get("bundled_replacement")]
    bundled_missing = any(not ref.get("bundled_system_asset") for ref in bundled_refs)
    has_bundled = bool(bundled_refs) or any(ref.get("bundled_system_asset") for ref in delivery.get("references", []))
    issues.extend(compare_geometry(source_geometry, delivery["geometry"], check_library_count=not has_bundled))
    frames, unsampled = select_frames(delivery["geometry"], issues, options["max_frames"],
                                      delivery["scene_meta"]["frame_step"])
    renders = {}
    skip_reason = ""
    if any(i["code"] in {"PATH_ESCAPE", "USD_READ_FAILED", "MANIFEST_INVALID", "ZIP_TAMPERED"} for i in issues):
        skip_reason = "路径门禁拦截，未启动交付渲染。"
    if strict_ab and (any(i["severity"] == "FAIL" for i in issues) or bundled_missing):
        skip_reason = "双路验收前置检查未通过。"
    caches = [ref for inventory in (source_audit, delivery) if inventory
              for ref in inventory.get("references", []) if ref.get("cache_may_write")]
    if not skip_reason and caches:
        skip_reason = "模拟缓存可能在抽帧时写入工程目录，未启动渲染。"
        for ref in caches:
            issues.append(issue("VISUAL_VERIFY", "FAIL", ref,
                                detail="抽帧可能写入此模拟缓存目录。",
                                suggestion="先烘焙模拟为只读缓存，再重新验收。"))
    if not skip_reason:
        if source_audit and source_audit.get("entry") and not bundled_missing:
            heavy = should_render_sequential(source_audit, delivery)
            if strict_ab:
                options = {**options, "strict_ab": True}
            if heavy:
                # Release the parent Blender's loaded scene memory before spawning heavy Cycles children.
                bpy.ops.wm.read_factory_settings(use_empty=True)
                renders["baseline"] = render(Path(source_audit["entry"]), out / "baseline", frames, options,
                                             source_audit["references"], "baseline",
                                             executable=bpy.app.binary_path, defer_analysis=True)
                renders["delivery"] = render(entry, out / "renders", frames, options,
                                             delivery["references"], "delivery",
                                             executable=bpy.app.binary_path, defer_analysis=True)
            else:
                worker = {"executable": bpy.app.binary_path, "threads": max(2, (os.cpu_count() or 4) // 2),
                          "defer_analysis": True}
                with ThreadPoolExecutor(max_workers=2) as pool:
                    baseline = pool.submit(render, Path(source_audit["entry"]), out / "baseline", frames, options,
                                           source_audit["references"], "baseline", **worker)
                    delivery_render = pool.submit(render, entry, out / "renders", frames, options,
                                                  delivery["references"], "delivery", **worker)
                    renders.update(baseline=baseline.result(), delivery=delivery_render.result())
                # Retry sequentially if parallel execution hit transient memory pressure / crash.
                if (renders["baseline"]["exit_code"] and not renders["baseline"].get("failure")) or (
                    renders["delivery"]["exit_code"] and not renders["delivery"].get("failure")
                ):
                    bpy.ops.wm.read_factory_settings(use_empty=True)
                    for role, target_entry, target_dir, target_refs in (
                        ("baseline", Path(source_audit["entry"]), out / "baseline_retry", source_audit["references"]),
                        ("delivery", entry, out / "renders_retry", delivery["references"]),
                    ):
                        if strict_ab or (renders[role]["exit_code"] and not renders[role].get("failure")):
                            renders[role] = render(target_entry, target_dir, frames, options, target_refs, role,
                                                   executable=bpy.app.binary_path, defer_analysis=True)
            analyze_render_pair(renders["baseline"], renders["delivery"], strict=strict_ab)
            baseline_failure = renders["baseline"].get("failure")
            delivery_failure = renders["delivery"].get("failure")
            if renders["baseline"]["exit_code"] or (baseline_failure and baseline_failure != delivery_failure):
                issues.append(issue("VISUAL_VERIFY", "FAIL", detail="源工程的基线渲染失败。",
                                    suggestion="查看基线渲染日志并修复报错后重试。"))
        else:
            if should_render_sequential(source_audit, delivery):
                bpy.ops.wm.read_factory_settings(use_empty=True)
            renders["delivery"] = render(entry, out / "renders", frames, options, delivery["references"],
                                         "delivery", baseline_frames)
        metrics = renders["delivery"]
        if metrics.get("failure") == "CAMERA_MISSING":
            issues.append(issue("CAMERA_MISSING", "FAIL", detail="活动场景没有可用于抽帧的相机。",
                                suggestion="指定活动相机，或启用包含画面的序列器轨道。"))
        elif metrics["exit_code"] or [row["frame"] for row in metrics["frames"]] != frames:
            issues.append(issue("VISUAL_VERIFY", "FAIL", detail=f"交付抽帧未全部完成，退出码 {metrics['exit_code']}。",
                                suggestion="查看交付渲染日志并修复报错后重试。"))
        pixel_limit = options.get("pixel_threshold", .5)
        magenta_limit = options.get("magenta_threshold", .1)
        for row in metrics["frames"]:
            matches_baseline = row.get("matches_baseline", False)
            findings = []
            warnings_found = []
            measures = {}
            if row["magenta_percent"] > magenta_limit:
                measures["magenta"] = row["magenta_percent"]
                if strict_ab:
                    warnings_found.append(f"洋红像素占 {measures['magenta']:.2f}%")
                elif matches_baseline:
                    warnings_found.append(f"基线与交付画面均含相同洋红像素（{measures['magenta']:.2f}%），疑似刻意配色")
                else:
                    findings.append(f"洋红像素占 {measures['magenta']:.2f}%")
            if row["black_percent"] >= 99.5:
                measures["black"] = row["black_percent"]
                if matches_baseline and not strict_ab:
                    warnings_found.append(f"基线与交付画面均为纯黑帧（{measures['black']:.2f}%），疑似刻意黑场")
                else:
                    findings.append(f"纯黑像素占 {measures['black']:.2f}%")
            if row.get("changed_percent", 0) > pixel_limit:
                measures["changed"] = row["changed_percent"]
                findings.append(f"与基线有差异的像素占 {measures['changed']:.2f}%")
            if findings:
                issues.append(issue("VISUAL_VERIFY", "FAIL", detail="，".join(findings) + "。", frames=[row["frame"]],
                                    metrics=measures, suggestion="检查此帧的渲染画面、材质与引用文件。"))
            elif warnings_found:
                issues.append(issue("VISUAL_VERIFY", "WARN", detail="，".join(warnings_found) + "。", frames=[row["frame"]],
                                    metrics=measures, suggestion="请人工确认该帧的洋红或纯黑画面属于原工程预期效果。"))
        for warning in metrics["warnings"]:
            detail = "Blender 渲染时无法读取部分引用资源。"
            if warning["references"]:
                detail += " 已定位关联资源。"
            issues.append(issue("VISUAL_VERIFY", "WARN", detail=detail, log_message=warning["message"],
                                frames=[] if warning["frame"] is None else [warning["frame"]],
                                references=warning["references"],
                                suggestion="打开定位日志，核对受影响的文件与材质。"))
    return {"package_root": str(root), "delivery_audit": delivery, "source_geometry": source_geometry,
            "manifest": manifest, "issues": issues, "selected_frames": frames, "unselected_missing_frames": unsampled,
            "renders": renders, "visual_skipped": bool(skip_reason), "visual_skip_reason": skip_reason, **metadata, **zip_fields}
