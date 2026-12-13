# SPDX-License-Identifier: GPL-3.0-or-later
"""Unified BlendGate entry point for Blender background mode."""

import argparse
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import traceback

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bg_common import (MANIFEST, BlendVersionIncompatible, arguments, blend_header, check_blend_version, event,
                       file_signature, inside, load_json, package_options, reparse_point, runtime_directory, status_of,
                       unc_path, utc_now, walk_files, write_json)


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Use a positive integer.")
    return number


def resolution(value):
    if not re.fullmatch(r"[1-9]\d{0,3}x[1-9]\d{0,3}", value):
        raise argparse.ArgumentTypeError("Resolution must look like 320x180.")
    width, height = map(int, value.split("x"))
    if not (8 <= width <= 4096 and 8 <= height <= 4096):
        raise argparse.ArgumentTypeError("Each resolution dimension must be between 8 and 4096.")
    return width, height


def percentage(value):
    number = float(value)
    if not 0 <= number <= 100:
        raise argparse.ArgumentTypeError("Use a percentage between 0 and 100.")
    return number


def blender_version(value):
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?(?: LTS)?", value):
        raise argparse.ArgumentTypeError("Use a Blender version such as 5.2.5 or 5.2.5 LTS.")
    return value


def version_tuple(value):
    match = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?", value or "")
    return tuple(int(part or 0) for part in match.groups()) if match else None


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    audit = commands.add_parser("audit")
    audit.add_argument("--vram-profile", action="store_true",
                       help="Estimate static GPU residency from a .blend without decoding textures.")
    pack = commands.add_parser("pack-and-verify", aliases=["run"])
    verify = commands.add_parser("verify-existing", aliases=["verify"])
    detect = commands.add_parser("detect-blender")
    worker = commands.add_parser("_render", help=argparse.SUPPRESS)
    worker.add_argument("request", type=Path)
    if argv and argv[0] == "_batch-render":
        batch = commands.add_parser("_batch-render", allow_abbrev=False)
        batch.add_argument("--request", type=Path, required=True)
    for command in (audit, pack, verify):
        command.add_argument("--blend", type=Path)
        command.add_argument("--input", type=Path)
        command.add_argument("--out", type=Path, required=True)
        command.add_argument("--blender", type=Path)
    for command in (pack, verify):
        command.add_argument("--studio", default="BlendGate")
        command.add_argument("--project")
        command.add_argument("--project-label")
        command.add_argument("--samples", type=positive, default=6)
        command.add_argument("--res", type=resolution, default=(320, 180))
        command.add_argument("--max-frames", type=positive, default=5)
        command.add_argument("--timeout", type=positive, default=1800)
    pack.add_argument("--ascii", action="store_true")
    pack.add_argument("--texture-preset", choices=("off", "conservative", "balanced", "aggressive"), default="off")
    verify.add_argument("--package", type=Path)
    verify.add_argument("--baseline", type=Path, help="Audit result JSON or geometry snapshot JSON.")
    verify.add_argument("--baseline-frames", type=Path, help="Directory with frame_NNNN.png baseline images.")
    detect.add_argument("--out", type=Path, default=Path.cwd())
    relink_scan = commands.add_parser("relink-scan")
    relink_scan.add_argument("--blend", type=Path, required=True)
    relink_scan.add_argument("--search-dirs", required=True, help="Directories separated by semicolons.")
    relink_scan.add_argument("--out", type=Path, required=True)
    relink_scan.add_argument("--audit", type=Path)
    relink_scan.add_argument("--blender", type=Path)
    relink_apply = commands.add_parser("relink-apply")
    relink_apply.add_argument("--blend", type=Path, required=True)
    relink_apply.add_argument("--plan", type=Path, required=True)
    relink_apply.add_argument("--out", type=Path, required=True)
    relink_apply.add_argument("--blender", type=Path)
    relink_apply.add_argument("--verify", action="store_true")
    relink_apply.add_argument("--compare-source", action="store_true", help="Keep a visual comparison of the damaged source.")
    relink_apply.add_argument("--preset", choices=("quick", "standard", "fine"), default="standard")
    relink_apply.add_argument("--max-frames", type=positive)
    relink_apply.add_argument("--ascii", action="store_true")
    relink_apply.add_argument("--studio-name", default="BlendGate")
    relink_apply.add_argument("--project-code")
    for command in (pack, relink_apply):
        command.add_argument("--purge-orphans", action="store_true")
        command.add_argument("--farm-safe", action="store_true")
    diff = commands.add_parser("diff")
    diff.add_argument("--left", type=Path, required=True)
    diff.add_argument("--right", type=Path, required=True)
    diff.add_argument("--left-label")
    diff.add_argument("--right-label")
    diff.add_argument("--out", type=Path, required=True)
    diff.add_argument("--blender", type=Path)
    diff.add_argument("--preset", choices=("quick", "standard", "fine"), default="standard")
    diff.add_argument("--max-frames", type=positive)
    diff.add_argument("--render-frames", action="store_true")
    for command in (relink_scan, diff):
        command.add_argument("--blender-version", type=blender_version)
    for command in (audit, pack, verify, relink_apply, diff):
        command.add_argument("--lang", choices=("zh-CN", "en-US"), default="zh-CN")
    for command in (pack, verify, relink_apply, diff):
        command.add_argument("--magenta-threshold", type=percentage, default=.1)
        command.add_argument("--pixel-threshold", type=percentage, default=.5)
    args = parser.parse_args(argv)
    if args.action == "_batch-render" and (len(argv) != 3 or argv[1] != "--request"
                                           or not args.request.is_absolute()):
        parser.error("Expected --request ABS_REQUEST_JSON")
    if isolated_input(args):
        source = args.blend or args.input
        if (not source or (args.blend and args.input) or source.suffix.casefold() != ".blend"
                or source.is_dir() or source.resolve().suffix.casefold() != ".blend"):
            parser.error("This option requires exactly one .blend via --blend or --input")
        check_profile_output(args.out, source)
    return args


def isolated_input(args):
    return getattr(args, "vram_profile", False) or getattr(args, "texture_preset", "off") != "off"


def check_profile_output(path, source):
    # This is also called before a standalone Python launcher creates a child runtime.
    if inside(path, source.resolve().parent):
        raise ValueError("Output must be outside the read-only source tree.")
    if os.name == "nt":
        target = path.absolute()
        if any(p.drive.upper() == "C:" or not re.fullmatch("[A-Z]:", p.drive.upper())
               for p in (target, target.resolve())):
            raise ValueError("Output requires a local non-C drive.")
        for part in (*reversed(target.parents), target):
            try:
                if reparse_point(part):
                    raise ValueError(f"Output traverses a reparse point: {part}")
            except FileNotFoundError:
                break


def discover_blender():
    if sys.platform == "darwin":
        candidates = []
        for folder in (Path("/Applications"), Path.home() / "Applications"):
            candidates.extend(sorted(folder.glob("Blender*.app/Contents/MacOS/Blender"), reverse=True))
        candidates.extend((Path("/opt/homebrew/bin/blender"), Path("/usr/local/bin/blender")))
        found = shutil.which("blender")
        if found:
            candidates.append(Path(found))
        return candidates
    candidates = [Path(found) for found in (shutil.which("blender.exe"), shutil.which("blender")) if found]
    candidates.extend(sorted(Path(__file__).resolve().parents[2].glob("blender-*/blender.exe"), reverse=True))
    for setting in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if os.environ.get(setting):
            folder = Path(os.environ[setting])
            candidates.extend(sorted(folder.glob("Blender Foundation/Blender */blender.exe"), reverse=True))
            candidates.extend(sorted(folder.glob("Programs/Blender Foundation/Blender */blender.exe"), reverse=True))
    return candidates


def detect_blender(out):
    from bg_common import blender_env, path_key

    candidates = discover_blender()
    try:
        import bpy
        candidates.insert(0, Path(bpy.app.binary_path))
    except ImportError:
        pass
    env = blender_env(runtime_directory(out, ".runtime"))
    found = []
    checked = set()
    for path in candidates:
        key = path_key(path)
        if key in checked or not path.is_file():
            continue
        checked.add(key)
        try:
            run = subprocess.run([str(path), "--version"], cwd=out, env=env, stdin=subprocess.DEVNULL,
                                 timeout=15, capture_output=True, text=True, encoding="utf-8", errors="replace")
        except (OSError, subprocess.TimeoutExpired):
            continue
        version = re.search(r"^Blender\s+(\d+\.\d+(?:\.\d+)?[^\r\n]*)", run.stdout, re.M)
        if run.returncode == 0 and version:
            found.append({"path": str(path.resolve()), "version": version[1].strip()})
    return found


def select_entry(package, supplied):
    if package.is_file():
        if supplied:
            raise ValueError("Use --blend only with a directory package.")
        return package.parent, package
    if not package.is_dir():
        raise FileNotFoundError(package)
    if supplied:
        if supplied.is_absolute():
            return package, supplied
        return package, package / supplied
    manifest = package / MANIFEST
    if manifest.is_file() and inside(manifest, package):
        try:
            data = load_json(manifest)
            candidate = package / (data.get("entry_blend") or data["entry"])
            if inside(candidate, package) and candidate.is_file():
                return package, candidate
        except (OSError, ValueError, KeyError, TypeError):
            pass
    files = sorted(path for path in package.iterdir() if path.is_file() and path.suffix.lower() == ".blend")
    if not files:
        files = sorted(path for path in walk_files(package) if path.is_file() and path.suffix.lower() == ".blend"
                       and "assets" not in {part.casefold() for part in path.relative_to(package).parts[:-1]})
    if len(files) != 1:
        raise ValueError(f"Found {len(files)} possible entry files. Specify --blend.")
    return package, files[0]


def blend_input(path):
    if path.suffix.lower() != ".blend" or not path.is_file():
        raise FileNotFoundError(f"Expected a readable .blend: {path}")
    return path.resolve()


def new_output(out, protected=()):
    for root in protected:
        if inside(out, root):
            raise ValueError(f"输出目录位于只读输入目录内：{root}")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise FileExistsError(f"输出目录必须为空：{out}")
    out.mkdir(parents=True, exist_ok=True)


def packaged_input(path, supplied, out):
    if path.is_file() and path.suffix.casefold() == ".zip":
        from bg_delivery_zip import inspect_and_extract_zip

        inbox = runtime_directory(out, "zip_inbox")
        integrity = inspect_and_extract_zip(path, inbox)
        entry = Path(integrity["entry_blend"]) if integrity["entry_blend"] else None
        return Path(integrity["package_root"]), entry, integrity
    root, candidate = select_entry(path, supplied)
    if not inside(candidate, root):
        raise ValueError(f"入口工程越出交付目录：{candidate}")
    return root, blend_input(candidate), None


def render_options(args):
    thresholds = {"magenta_threshold": args.magenta_threshold, "pixel_threshold": args.pixel_threshold}
    if hasattr(args, "preset"):
        samples, size, frames = {"quick": (2, (160, 90), 3), "standard": (6, (320, 180), 5),
                                 "fine": (24, (640, 360), 9)}[args.preset]
        return {"samples": samples, "resolution": size, "max_frames": args.max_frames or frames, "timeout": 1800, **thresholds}
    return {"samples": args.samples, "resolution": args.res, "max_frames": args.max_frames, "timeout": args.timeout, **thresholds}


def complete(out, result, message="BlendGate 任务已完成"):
    write_json(out / "result.json", result)
    event("complete", message, status=result["status"], result=str(out / "result.json"))
    return 1 if result["status"] == "FAIL" else 0


def audit_without_render(inventory, root, issues, reason, manifest=None):
    return {"delivery_audit": inventory, "package_root": str(root), "source_geometry": None,
            "render_options": {}, "issues": issues, "manifest": manifest, "renders": {}, "selected_frames": [],
            "unselected_missing_frames": [], "visual_skipped": True, "visual_skip_reason": reason}


def zip_fault(integrity, archive):
    from bg_audit import issue

    if not integrity:
        return None
    if integrity["integrity_status"] == "TAMPERED":
        return issue("ZIP_TAMPERED", "FAIL", {"name": archive.name, "resolved": str(archive)},
                     detail="交付 ZIP 与指纹清单不一致，已阻断验收。",
                     suggestion="请重新取得原始交付 ZIP 并复核文件指纹。")
    if not integrity["entry_blend"]:
        count = len(integrity.get("top_level_candidates", ()))
        return issue("ENTRY_MISSING", "FAIL", {"name": archive.name, "resolved": str(archive)},
                     detail=(f"第三方压缩包顶层包含 {count} 个 .blend 工程，无法自动确定唯一入口。"
                             if count > 1 else "压缩包中未找到可用的 Blender 入口工程。"),
                     suggestion="请先解压压缩包，并明确选择需要验收的 .blend 工程文件。")
    return None


def acceptance_report(out, result, studio, project, project_code=None, lang="zh-CN"):
    from bg_report import render_report

    report = out / "acceptance_report.html"
    render_report(report, result, studio, project, project_code, lang)
    result["report"] = str(report)
    result["report_language"] = lang


def loaded_blender():
    try:
        import bpy
    except ImportError:
        return None
    return bpy


def needs_blender(args):
    if args.action == "detect-blender":
        return False
    if args.action == "relink-scan":
        return args.inventory is None
    if args.action == "diff":
        from bg_diff import history_file
        return args.render_frames or not (history_file(args.left) and history_file(args.right))
    return True


def cached_relink_audit(args, entry):
    from bg_relinker import load_inventory

    if not args.audit:
        return None
    try:
        inventory = load_inventory(args.audit)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if (not inventory.get("entry") or Path(inventory["entry"]).resolve() != entry
            or any(row["code"] == "VERSION_INCOMPATIBLE" for row in inventory["issues"])):
        return None
    bpy = loaded_blender()
    if bpy is None and args.blender and not args.blender_version:
        # An explicit Blender executable with no version metadata needs a live check.
        return None
    recorded = inventory.get("scene_meta", {}).get("blender_version")
    version = bpy.app.version_string if bpy else args.blender_version or recorded
    current = bpy.app.version if bpy else version_tuple(version)
    try:
        header = blend_header(entry)
    except ModuleNotFoundError as error:
        if bpy is None and error.name == "zstandard":
            return None
        raise
    if header.version is None:
        return None
    if current:
        try:
            check_blend_version(header, current)
        except BlendVersionIncompatible as error:
            from bg_audit import incompatible_audit

            return incompatible_audit(entry, header, version, error)
        saved_runtime = version_tuple(recorded)
        if (saved_runtime and current[:2] < saved_runtime[:2]
                and (header.version > current[:2] or len(inventory.get("owners", ())) > 1)):
            # A newer Blender's audit cannot establish that this installation opens
            # a newer file or all of its linked libraries.
            return None
    try:
        if list(file_signature(entry.stat())) != inventory.get("entry_signature"):
            return None
        for ref in inventory["references"]:
            if ref.get("packed") or ref.get("bundled_system_asset"):
                continue
            # Directory and sequence membership can change without touching any recorded file.
            if ref.get("directory") or ref.get("sequence") or ref.get("bundled_replacement"):
                return None
            for row in ref["files"]:
                path = Path(row["path"])
                real = path if unc_path(str(path)) else path.resolve()
                if str(real) != row.get("real_path"):
                    return None
                try:
                    info = real.stat()
                except (FileNotFoundError, NotADirectoryError):
                    info = None
                exists = info is not None and stat.S_ISREG(info.st_mode)
                if exists != row["exists"] or exists and list(file_signature(info)) != row.get("file_signature"):
                    return None
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return None
    return inventory


def launch_blender(args, argv):
    from bg_common import blender_command, blender_env, path_key

    bpy = loaded_blender()
    executable = getattr(args, "blender", None)
    if executable is not None and sys.platform == "darwin" and executable.suffix.casefold() == ".app":
        executable = executable / "Contents" / "MacOS" / "Blender"
    if bpy and (executable is None or path_key(executable) == path_key(bpy.app.binary_path)):
        return None
    if not needs_blender(args):
        return None
    if executable is None:
        if sys.platform == "darwin":
            executable = next((path for path in discover_blender() if path.is_file() and os.access(path, os.X_OK)), None)
        else:
            executable = Path(__file__).resolve().parents[2] / "blender-5.2.5-windows-x64" / "blender.exe"
            if not executable.is_file():
                found = shutil.which("blender.exe") or shutil.which("blender")
                executable = Path(found) if found else None
        if executable is None:
            raise FileNotFoundError("请通过 --blender 指定便携 Blender。")
    executable = executable.resolve(strict=True)
    command = blender_command(Path(__file__).resolve(), argv, executable)
    run_dir = os.environ.get("BLENDGATE_RUN_DIR")
    if run_dir and Path(run_dir).is_absolute() and inside(args.out, run_dir):
        runtime = Path(run_dir) / "runtime" / "blender_fallback"
        if isolated_input(args):
            check_profile_output(runtime, args.blend or args.input)
        env = blender_env(runtime)
        return subprocess.run(command, cwd=runtime, stdin=subprocess.DEVNULL, env=env).returncode
    if sys.platform == "darwin":
        with TemporaryDirectory(prefix="blendgate-engine-") as directory:
            return subprocess.run(command, stdin=subprocess.DEVNULL, env=blender_env(Path(directory))).returncode
    # Start outside the source and search trees. The worker validates the requested output itself.
    runtime = Path(__file__).resolve().parents[1] / ".cache" / f".engine-{os.getpid()}"
    if isolated_input(args):
        check_profile_output(runtime, args.blend or args.input)
    return subprocess.run(command, stdin=subprocess.DEVNULL, env=blender_env(runtime)).returncode


def run_relink(args, out, result):
    from bg_relinker import relink_scan

    entry = args.scan_entry if args.action == "relink-scan" else blend_input(args.blend)
    if args.action == "relink-scan":
        search_dirs = [Path(value.strip()).resolve(strict=True) for value in args.search_dirs.split(";") if value.strip()]
        if not search_dirs:
            raise ValueError("请提供至少一个搜索目录。")
        new_output(out, [entry.parent, *search_dirs])
        inventory = args.inventory
        if inventory is None:
            from bg_audit import audit
            inventory = audit(entry)
        if any(row["code"] == "VERSION_INCOMPATIBLE" for row in inventory["issues"]):
            write_json(out / "audit.json", inventory)
            result.update(status="FAIL", entry=str(entry), audit=inventory, issues=inventory["issues"])
            return complete(out, result)
        write_json(out / "audit.json", inventory)
        plan, path = relink_scan(entry, search_dirs, out, inventory=inventory)
        result.update(status="PASS", plan=str(path), entry=str(entry),
                      **{key: plan[key] for key in ("total_missing", "matched_count", "unmatched_count")})
        return complete(out, result, "缺失资源扫描已完成")

    from bg_audit import audit
    from bg_packager import build
    from bg_relinker import read_selections
    from bg_verify import verify

    hash_cache = {}
    source = audit(entry, hash_cache=hash_cache)
    if any(row["code"] == "VERSION_INCOMPATIBLE" for row in source["issues"]):
        new_output(out, [entry.parent])
        result.update(status="FAIL", entry=str(entry), audit=source, source_audit=source, issues=source["issues"])
        write_json(out / "audit.json", source)
        if args.verify:
            result["acceptance"] = audit_without_render(source, entry.parent, source["issues"], "工程版本门禁未通过。")
            acceptance_report(out, result, args.studio_name, entry.stem, args.project_code, args.lang)
        return complete(out, result)
    replacements, rejected, search_dirs = read_selections(args.plan, entry, source)
    source_roots = [Path(owner).parent for owner in source["owners"]]
    selected_paths = [Path(value) for value in replacements.values()]
    new_output(out, [*source_roots, *search_dirs, *(path if path.is_dir() else path.parent for path in selected_paths)])
    result.update(entry=str(entry), source_audit=source)
    complete_inventory = audit(entry, replacements=replacements, hash_cache=hash_cache) if replacements else source
    if any(row["code"] == "VERSION_INCOMPATIBLE" for row in complete_inventory["issues"]):
        result.update(status="FAIL", audit=complete_inventory, issues=complete_inventory["issues"])
        write_json(out / "audit.json", complete_inventory)
        if args.verify:
            result["acceptance"] = audit_without_render(complete_inventory, entry.parent, result["issues"], "工程版本门禁未通过。")
            acceptance_report(out, result, args.studio_name, entry.stem, args.project_code, args.lang)
        return complete(out, result)
    package = build(complete_inventory, out / "package", args.ascii, replacements,
                    purge_orphans=args.purge_orphans, farm_safe=args.farm_safe)
    metadata = package_options(package["manifest"])
    result.update(metadata)
    delivery, root = Path(package["entry"]), Path(package["root"])
    repaired = {(row["ref_id"], row["missing_path"]) for row in package["recovered"]}
    for key in replacements.keys() - repaired:
        rejected.append({"ref_id": key[0], "missing_path": key[1], "reason": "所选资源未能写入对应的交付引用。"})
    options = render_options(args)
    if args.verify:
        # The source still has missing assets, so its pixels are not the acceptance baseline.
        acceptance = verify(delivery, root, out, options, initial_issues=package["issues"],
                            preverified_manifest=package["manifest"], known_hashes=package["file_digests"])
        if args.compare_source and replacements:
            from bg_verify import compare_repaired_frames

            compare_repaired_frames(source, acceptance, out, options)
        inventory = acceptance["delivery_audit"]
        result["acceptance"] = acceptance
    else:
        inventory = audit(delivery, package_root=root)
    issues = result["acceptance"]["issues"] if args.verify else [*inventory["issues"], *package["issues"]]
    for row in rejected:
        from bg_audit import issue

        issues.append(issue("RELINK_UNAPPLIED", "FAIL", {"resolved": row.get("missing_path")},
                            detail=row["reason"], suggestion="重新扫描并确认所选资源。"))
    result.update(mapping=package["mapping"], issues=issues, status=status_of(issues),
                  render_options=options, audit=inventory)
    write_json(out / "audit.json", inventory)
    report = {"schema_version": 1, "status": result["status"], "entry": str(delivery), "source": str(entry),
              "selected_count": len(replacements), "applied_count": len(repaired), "applied": package["recovered"],
              "unapplied": rejected, "issues": issues, "manifest": package["manifest"], **metadata}
    write_json(out / "relink_report.json", report)
    result["relink_report"] = str(out / "relink_report.json")
    if args.verify:
        acceptance_report(out, result, args.studio_name, entry.stem, args.project_code, args.lang)
    return complete(out, result, "隔离副本重连已完成")


def run(args):
    if args.action == "_batch-render":
        from bg_render_worker import run_worker
        return run_worker(args.request)
    if args.action == "_render":
        from bg_verify import render_worker

        render_worker(load_json(args.request))
        return 0
    action = {"run": "pack-and-verify", "verify": "verify-existing"}.get(args.action, args.action)
    out = args.out.resolve()
    result = {"schema_version": 1, "generated_at": utc_now(), "action": args.action}
    bpy = loaded_blender()
    if bpy:
        result["blender_version"] = bpy.app.version_string
    elif getattr(args, "blender_version", None):
        result["blender_version"] = args.blender_version

    if action == "detect-blender":
        out.mkdir(parents=True, exist_ok=True)
        found = detect_blender(out)
        result.update(status="PASS" if found else "FAIL", installations=found)
        return complete(out, result, "Blender 探测已完成")
    if action in {"relink-scan", "relink-apply"}:
        return run_relink(args, out, result)
    if action == "diff":
        from bg_diff import run_diff

        paths = [args.left.resolve(strict=True), args.right.resolve(strict=True)]
        new_output(out, [path if path.is_dir() else path.parent for path in paths
                         if path.suffix.casefold() == ".blend" or path.is_dir()])
        report = run_diff(*paths, out, packaged_input, render_options(args) if args.render_frames else None,
                          args.lang, (args.left_label, args.right_label))
        input_issues = report.get("input_issues", [])
        result.update(status=status_of(input_issues), issues=input_issues, diff_report=str(out / "diff_report.json"),
                      report=str(out / "diff_report.html"), report_language=args.lang, summary=report["summary"])
        return complete(out, result, "版本交付对比已完成")

    from zipfile import BadZipFile

    from bg_audit import audit, issue
    from bg_packager import build
    from bg_verify import verify

    path = getattr(args, "input", None) or getattr(args, "package", None) or args.blend
    if path is None:
        raise ValueError("请提供 --input、--blend 或 --package。")
    profile = getattr(args, "vram_profile", False)
    path = path.resolve(strict=not profile)
    supplied = args.blend if args.blend is not None and (args.input or getattr(args, "package", None)) else None
    # Resolve an explicit entry before output creation so an invalid input never changes its tree.
    protected = [path] if path.is_dir() else [path.parent] if path.suffix.casefold() == ".blend" else []
    new_output(out, protected)
    current_action = action
    try:
        if profile:
            root, entry, integrity = path.parent, path, None
        elif path.suffix.casefold() == ".zip" and path.is_file():
            try:
                root, entry, integrity = packaged_input(path, None, out)
            except (BadZipFile, ValueError) as exc:
                result.update(status="FAIL", entry=str(path), issues=[issue(
                    "ZIP_UNSAFE", "FAIL", {"resolved": str(path)}, detail="压缩包无法安全解压。",
                    suggestion="请重新导出路径规范且结构完整的压缩包。", diagnostic=str(exc))])
                return complete(out, result)
            result["zip_integrity"] = integrity
            if action == "pack-and-verify":
                current_action = "verify-existing"
        else:
            root, entry, integrity = packaged_input(path, supplied, out)

        initial = []
        fault = zip_fault(integrity, path)
        if fault:
            initial.append(fault)
        elif entry is None:
            initial.append(issue("ENTRY_MISSING", "FAIL", {"resolved": str(path)},
                                 detail="压缩包中未找到可用的 Blender 入口工程。"))
        if integrity and integrity["extra_files"]:
            initial.append(issue("EXTRA_FILE", "INFO", {"resolved": str(path)},
                                 detail=f"发现 {len(integrity['extra_files'])} 个清单外文件。"))
        result["entry"] = str(entry or path)
        event("starting", {"audit": "依赖诊断", "pack-and-verify": "打包修复并验收",
                           "verify-existing": "独立验收"}[current_action], path=result["entry"])
        if fault or entry is None:
            inventory = {"entry": str(entry or path), "references": [], "issues": initial, "size": {},
                         "scene_meta": {}, "geometry": {}}
            result.update(audit=inventory, issues=initial, status="FAIL")
            result["acceptance"] = audit_without_render(inventory, root, initial, "压缩包指纹门禁未通过。")
        elif current_action == "audit":
            inventory = audit(entry, package_root=root if integrity or path.is_dir() else None,
                              vram_profile=profile)
            inventory["issues"].extend(initial)
            result.update(audit=inventory, issues=inventory["issues"], status=status_of(inventory["issues"]))
            if integrity:
                result["acceptance"] = audit_without_render(inventory, root, inventory["issues"],
                                                           "本次执行资源审计，未安排抽帧。")
        elif current_action == "pack-and-verify" and args.texture_preset != "off":
            from bg_texopt import optimize

            result.update(optimize(entry, out, args, render_options(args)))
            inventory = result["audit"]
        else:
            source = baseline_frames = None
            package = None
            delivery = entry
            if current_action == "pack-and-verify":
                source = audit(entry)
                result["source_audit"] = source
                if any(row["code"] == "VERSION_INCOMPATIBLE" for row in source["issues"]):
                    source["issues"].extend(initial)
                    result.update(status="FAIL", audit=source, issues=source["issues"],
                                  acceptance=audit_without_render(source, root, source["issues"], "工程版本门禁未通过。"))
                    write_json(out / "audit.json", source)
                    acceptance_report(out, result, args.studio, args.project or entry.stem, args.project_label, args.lang)
                    return complete(out, result)
                package = build(source, out / "package", args.ascii,
                                purge_orphans=args.purge_orphans, farm_safe=args.farm_safe)
                result["mapping"] = package["mapping"]
                result.update(package_options(package["manifest"]))
                initial.extend(package["issues"])
                delivery, root = Path(package["entry"]), Path(package["root"])
            else:
                if getattr(args, "baseline", None):
                    loaded = load_json(args.baseline)
                    snapshot = loaded.get("audit", loaded)
                    if snapshot.get("inventoryMode") == "vram-header":
                        raise ValueError("A vram-header audit has no geometry. Use a normal audit for --baseline.")
                    source = {"geometry": snapshot.get("geometry", snapshot)}
                if getattr(args, "baseline_frames", None):
                    baseline_frames = args.baseline_frames.resolve(strict=True)
            options = render_options(args)
            acceptance = verify(delivery, root, out, options, source, baseline_frames, initial, integrity,
                                **({"preverified_manifest": package["manifest"], "known_hashes": package["file_digests"]}
                                   if package else {}))
            integrity = acceptance.pop("zip_integrity", None)
            if integrity is not None:
                result["zip_integrity"] = integrity
            inventory = acceptance["delivery_audit"]
            result.update(acceptance=acceptance, issues=acceptance["issues"],
                          status=status_of(acceptance["issues"]), render_options=options)
            result.update(package_options(acceptance["manifest"]))
        write_json(out / "audit.json", {**inventory, **({"zip_integrity": integrity} if integrity else {})})
        if "acceptance" in result:
            acceptance_report(out, result, getattr(args, "studio", "BlendGate"),
                              getattr(args, "project", None) or (entry or path).stem, getattr(args, "project_label", None), args.lang)
        return complete(out, result)
    except Exception as exc:
        write_json(out / "result.json", {**result, "status": "ERROR", "error": str(exc)})
        raise


if __name__ == "__main__":
    try:
        argv = arguments()
        parsed = parse(argv)
        if parsed.action == "relink-scan":
            parsed.scan_entry = blend_input(parsed.blend)
            parsed.inventory = cached_relink_audit(parsed, parsed.scan_entry)
        launched = None if parsed.action in {"_render", "_batch-render"} else launch_blender(parsed, argv)
        code = run(parsed) if launched is None else launched
    except Exception as exc:
        if not argv or argv[0] != "_batch-render":
            event("error", str(exc), status="ERROR")
        traceback.print_exc()
        code = 2
    # Blender's Python exit code only handles unhandled script exceptions.
    # SystemExit supplies a distinct code for a completed acceptance failure.
    if code:
        sys.stdout.flush()
        sys.stderr.flush()
        raise SystemExit(code)
