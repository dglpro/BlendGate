# SPDX-License-Identifier: GPL-3.0-or-later
"""Acceptance documents with a twelve-column A4 grid."""

import base64
from collections import Counter
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re

from bg_common import MANIFEST, sha256 as file_hash, walk_files
from bg_report_copy import EN, ISSUES_EN, TEXTURE_LABELS, copy_for

CODE_TO_ZH_LABEL = {
    **{key: labels[0] for key, labels in TEXTURE_LABELS.items()},
    "VERSION_INCOMPATIBLE": "Blender 版本过低，无法读取高版本工程",
    "MISSING_FILE": "资源文件缺失", "MISSING_TILE": "UDIM 瓦片缺失", "MISSING_FRAME": "序列帧缺口",
    "MISSING_LIB": "外链库缺失", "LIBRARY_MISSING": "外链库缺失", "MISSING_CACHE": "模拟缓存缺失",
    "PATH_ESCAPE": "外链路径越界", "OBJECT_DROPPED": "对象丢失", "ZIP_TAMPERED": "交付包指纹篡改",
    "VISUAL_VERIFY": "渲染画面异常", "NON_ASCII_PATH": "非 ASCII 跨机路径", "CASE_COLLISION": "大小写路径冲突",
    "CASEFOLD_BASENAME": "同名或大小写路径冲突", "UNC_PATH": "局域网共享路径", "USD_INTERNAL_MISSING": "USD 内部引用缺失",
    "ABSOLUTE_PATH": "使用了绝对路径", "PORTABLE_NAME": "跨平台文件名不兼容", "RELATIVE_TRAVERSAL": "相对路径越界",
    "COVERAGE_LIMIT": "自动检查范围受限", "POINT_CACHE_EXTERNAL": "外置模拟缓存", "MANIFEST_INVALID": "交付清单无效",
    "ZIP_UNSAFE": "压缩包无法安全读取", "USD_READ_FAILED": "USD 层无法读取", "RESOURCE_UNREADABLE": "资源无法读取",
    "ENTRY_MISSING": "入口工程缺失", "RELINK_UNAPPLIED": "寻回资源未接入", "EXTRA_FILE": "交付包含清单外文件",
    "CAMERA_MISSING": "活动相机缺失", "IMAGE_INVALID": "图像文件损坏", "BUNDLED_LIBRARY": "已定位内置节点库",
    "LIB_LINK_BROKEN": "链接库无法载入", "HASH_MISMATCH": "文件内容与指纹不符",
    "PIXEL_DIFF_EXCEED": "画面差异超出阈值", "ADDON_MISSING": "依赖插件未安装", "VERSION_MISMATCH": "Blender 版本不一致",
}
STATUS_LABELS = {"PASS": "验收通过", "WARN": "验收有提示", "FAIL": "验收未通过", "ERROR": "验收中断"}
LEVEL_LABELS = {"FAIL": "阻断", "WARN": "警告", "INFO": "提示"}
KIND_LABELS = {
    "LIBRARY": "外链库", "IMAGE": "贴图", "IMAGE_SEQUENCE": "贴图序列", "VDB": "体积缓存", "CACHE": "几何缓存",
    "UDIM": "UDIM 贴图", "FONT": "字体", "SOUND": "声音", "MOVIE_CLIP": "跟踪片段", "IES": "灯光配置",
    "POINT_CACHE": "点缓存", "GEONODES_BAKE": "几何节点烘焙", "USD_ASSET": "USD 资源", "CACHE_LAYER": "缓存层",
    "MESH_CACHE": "网格缓存", "VSE_IMAGE": "序列器图像", "VSE_SOUND": "序列器声音", "VSE_MOVIE": "序列器视频",
    "OTHER": "其他引用", "SHARED": "共享资源",
}
FIELD_LABELS = {
    "blender_version": "Blender 版本", "blend_file_version": "工程文件版本", "render_engine": "渲染引擎",
    "resolution_x": "输出宽度", "resolution_y": "输出高度", "resolution_percentage": "输出比例",
    "frame_start": "起始帧", "frame_end": "结束帧", "frame_step": "帧步长", "fps": "帧率", "samples": "采样数",
    "camera_name": "活动相机", "view_transform": "显示变换", "look": "显示风格", "object_count": "对象数量",
    "material_count": "材质数量", "is_compressed_blend": "压缩工程", "override_count": "库覆盖数量",
    "library_count": "外链库数量", "bytes": "体积", "sha256": "内容指纹", "path": "文件路径",
    "colorspace": "色彩空间", "format": "文件格式", "dimensions": "图像尺寸", "exists": "文件状态",
}
VALUE_LABELS = {"CYCLES": "Cycles", "BLENDER_EEVEE": "Eevee", "BLENDER_EEVEE_NEXT": "Eevee",
                "BLENDER_WORKBENCH": "Workbench", "OPEN_EXR": "OpenEXR", "OPEN_EXR_MULTILAYER": "多层 OpenEXR"}
INTEGRITY_LABELS = {"VERIFIED": "指纹校验通过", "TAMPERED": "发现缺失或篡改",
                    "UNVERIFIED_THIRD_PARTY": "第三方压缩包无指纹清单"}
PROGRAM_TOKEN = re.compile(r"\b[A-Z]{2,}_[A-Z0-9_]+\b")


def h(value):
    text = "" if value is None else str(value)
    # Keep the spelling of a client filename even if it happens to resemble an internal code.
    return PROGRAM_TOKEN.sub(lambda match: match[0].replace("_", "&#95;"), escape(text, quote=True))


def clean_copy(value, lang):
    def label(match):
        code = match[0]
        if lang == "en-US":
            return ISSUES_EN.get(code, ("Internal state",))[0]
        return CODE_TO_ZH_LABEL.get(code, "工程内部状态")
    return PROGRAM_TOKEN.sub(label, str(value or ""))


def value_label(value, lang="zh-CN"):
    tr = copy_for(lang)
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return tr("是" if value else "否")
    if isinstance(value, dict):
        return " · ".join(f"{tr(FIELD_LABELS.get(k, '场景设置'))} {value_label(v, lang)}" for k, v in value.items())
    mapped = VALUE_LABELS.get(str(value))
    return tr(mapped) if mapped else clean_copy(value, lang)


def category(value, tr):
    return tr(KIND_LABELS.get(value, "其他资源"))


def table(headers, rows, tr, css=""):
    if not rows:
        return f'<p class="muted">{h(tr("没有记录"))}</p>'
    head = "".join(f"<th scope=\"col\">{h(tr(title))}</th>" for title in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<table class="{css}"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def facts(rows, tr):
    return '<table class="facts"><tbody>' + "".join(
        f'<tr><th scope="row">{h(tr(label))}</th><td>{value}</td></tr>' for label, value in rows
    ) + "</tbody></table>"


def display_path(value, root=None):
    if not value:
        return "—"
    name = str(value)
    if root and Path(value).is_absolute():
        try:
            name = Path(value).relative_to(root).as_posix()
        except ValueError:
            pass
    visible = re.sub(r"([/\\])", r"\1<wbr>", h(name))
    return f'<code title="{h(value)}">{visible}</code>'


def issue_row(row, index, lang, root=None):
    tr = copy_for(lang)
    locations = [row.get("path") or row.get("raw"), *(ref.get("path") for ref in row.get("references", []))]
    paths = "<br>".join(display_path(path, root) for path in dict.fromkeys(filter(None, locations)))
    names = dict.fromkeys(filter(None, [row.get("name"), *row.get("objects", []), *row.get("materials", [])]))
    affected = h(" · ".join(names))
    if paths:
        affected += ("<br>" if affected else "") + paths
    code = row.get("code")
    if code in TEXTURE_LABELS:
        label = TEXTURE_LABELS[code][lang == "en-US"]
        description = {
            "JPEG/TIFF requires OpenImageIO": "未安装 OpenImageIO，保留 JPEG/TIFF 原文件。",
            "Compositing is disabled in the sampling worker": "合成器可能改变画面，抽帧无法验证。",
            "Dynamic simulation cannot be verified by sparse frames": "动态模拟无法通过稀疏抽帧验证。",
            "Sequencer output cannot verify material changes": "序列器输出无法验证材质改动。",
            "Missing camera or unsupported render engine": "缺少相机或使用了不支持的渲染引擎。",
            "Engine-specific shader or dynamic node simulation": "引擎专用材质或动态节点无法验证。",
        }.get(row.get("detail"))
        detail = [tr(description) if description else label]
        if code == "TEXOPT_VISUAL_REJECTED" and row.get("detail", "").startswith("F"):
            metrics = {"mad_pct": "MAD", "changed_pixel_pct": tr("变化像素"), "max_diff_pct": tr("最大差值"),
                       "alpha_changed_pct": tr("透明度变化"), "black": tr("纯黑画面")}
            detail = [re.sub(r"[a-z_]+", lambda m: metrics.get(m[0], m[0]), row["detail"])]
    elif lang == "en-US":
        label, advice = ISSUES_EN.get(code, ("Other finding", "Review the affected items and check the run log."))
        detail = [advice]
        for key, copy in (("magenta", "洋红像素占 {value}%"), ("black", "纯黑像素占 {value}%"),
                          ("changed", "与基线有差异的像素占 {value}%")):
            if key in row.get("metrics", {}):
                detail.insert(0, tr(copy, value=f"{row['metrics'][key]:.2f}"))
    else:
        label = CODE_TO_ZH_LABEL.get(code, "未分类问题")
        detail = [row.get("detail"), row.get("suggestion")]
    if row.get("tile") is not None:
        detail.insert(0, tr("瓦片 {tile}。", tile=row["tile"]))
    if row.get("frames"):
        detail.insert(0, tr("第 {frames} 帧。", frames=(", " if lang == "en-US" else "、").join(map(str, row["frames"]))))
    return (str(index), f"{h(label)}<br><span class=\"muted\">{h(tr(LEVEL_LABELS.get(row.get('severity'), '提示')))}</span>",
            affected or "—", "<br>".join(h(clean_copy(value, lang)) for value in detail if value))


def picture(path, label, tr, thumbnail=False):
    if not path or not Path(path).is_file():
        return "" if thumbnail else f'<figure><p class="missing-picture">{h(tr("没有{label}", label=label))}</p></figure>'
    data = base64.b64encode(Path(path).read_bytes()).decode("ascii")
    css = "thumbnail" if thumbnail else ""
    return (f'<figure class="{css}"><img src="data:image/png;base64,{data}" alt="{h(label)}">'
            f'<figcaption>{h(label)}</figcaption></figure>')


def frame_card(before, after, heatmap, caption, labels, tr):
    return (f'<article class="frame"><div class="frame-pair grid">{picture(before, tr(labels[0]), tr)}'
            f'{picture(after, tr(labels[1]), tr)}</div><div class="frame-note">'
            f'<p>{h(caption)}</p>{picture(heatmap, tr("像素差值热力图"), tr, thumbnail=True)}</div></article>')


def section(title, content, css=""):
    return f'<section class="{css}"><h2>{h(title)}</h2>{content}</section>'


def signoff(tr):
    return (f'<section class="signoff grid" aria-label="{h(tr("签收确认"))}">' +
            "".join(f'<div><strong>{h(tr(name))}</strong><span></span><small>{h(tr(note))}</small></div>'
                    for name, note in (("交付方", "（签字/盖章）"), ("接收方", "（签字/盖章）"), ("日期", "（年 / 月 / 日）"))) +
            "</section>")


def frame_sheets(cards, empty_copy, tr):
    if not cards:
        return section(tr("关键帧对照"), f'<p>{h(empty_copy)}</p>' + signoff(tr), "frame-sheet final-sheet")
    groups = [cards[index:index + 3] for index in range(0, len(cards), 3)]
    return "".join(section(tr("关键帧对照"), "".join(group) + (signoff(tr) if index == len(groups) - 1 else ""),
                           "frame-sheet final-sheet" if index == len(groups) - 1 else "frame-sheet")
                   for index, group in enumerate(groups))


def header(studio, title, project, number, date, tr):
    return (f'<header class="grid"><div class="letterhead"><strong>{h(studio)}</strong><p>{h(title)}</p></div>'
            f'<div class="document-id"><span>{h(tr("编号"))}</span> <code>{h(number)}</code><br>'
            f'<span>{h(tr("出具日期"))}</span> <time>{h(date)}</time></div></header><h1>{h(project)}</h1>')


def document(path, title, content, digest, lang):
    tr = copy_for(lang)
    footer = json.dumps(tr("由 BlendGate 隔离验收生成，报告哈希 {digest}", digest=f"{digest[:8]}…{digest[-4:]}"), ensure_ascii=False)
    page_number = '"Page " counter(page) " / " counter(pages)' if lang == "en-US" else '"第 " counter(page) " / " counter(pages) " 页"'
    path.write_text(f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{h(title)}</title><style>
@page {{ size:A4; margin:18mm 18mm 16mm;
  @bottom-left {{ content:{footer}; font:7pt "Microsoft YaHei",sans-serif; color:#999;
    border-top:.5pt solid #CFCFCF; padding-top:2mm; vertical-align:top }}
  @bottom-right {{ content:{page_number}; font:7pt Consolas,monospace; color:#999;
    border-top:.5pt solid #CFCFCF; padding-top:2mm; vertical-align:top }}
}}
:root {{ color:#1A1A1A; background:#fff; font:9pt/1.4 "Source Han Sans SC","Noto Sans SC","Microsoft YaHei",sans-serif;
  font-variant-numeric:tabular-nums; --rule:#CFCFCF; --secondary:#666 }}
* {{ box-sizing:border-box }} body,h1,h2,p,figure {{ margin:0 }} strong {{ font-weight:600 }}
main {{ width:min(174mm,100%); margin:10mm auto }}
.grid {{ display:grid; grid-template-columns:repeat(12,minmax(0,1fr)); column-gap:4mm }}
header {{ border-bottom:1.5pt solid #1A1A1A; padding-bottom:3mm; align-items:end }}
.letterhead {{ grid-column:span 8 }} .letterhead strong {{ font-size:12pt }}
.document-id {{ grid-column:span 4; text-align:right; overflow-wrap:anywhere; font-size:8pt }}
.document-id span,.muted,figcaption {{ color:var(--secondary) }}
h1 {{ font-size:18pt; font-weight:600; line-height:1.16; margin:5mm 0 3mm; overflow-wrap:anywhere }}
h2 {{ font-size:10pt; font-weight:600; letter-spacing:.08em; padding-bottom:1mm; border-bottom:.5pt solid var(--rule);
  margin-bottom:1mm; break-after:avoid }}
section {{ margin-top:4mm }} code,time {{ font-family:"JetBrains Mono",Consolas,monospace }}
code {{ overflow-wrap:anywhere }} .digest {{ font-size:8pt; word-break:break-all; hyphens:none }}
table {{ border-collapse:collapse; width:100%; table-layout:fixed; font-size:8.5pt; line-height:1.3 }}
thead {{ display:table-header-group; border-bottom:1pt solid #1A1A1A }}
th,td {{ border-bottom:.5pt solid var(--rule); padding:.85mm 1mm .85mm 0; text-align:left;
  vertical-align:top; overflow-wrap:anywhere }}
tr {{ break-inside:avoid }} th {{ font-weight:600 }} .facts th {{ width:25%; color:var(--secondary) }}
.faults th:nth-child(1) {{ width:7% }} .faults th:nth-child(2) {{ width:23% }} .faults th:nth-child(3) {{ width:31% }}
.stamp {{ font-size:14pt; font-weight:600; margin-bottom:1mm }}
.stamp::before {{ content:""; width:6pt; height:6pt; display:inline-block; margin:0 2mm .7mm 0; background:#666 }}
.stamp.PASS::before {{ background:#1E7F55 }} .stamp.FAIL::before,.stamp.ERROR::before {{ background:#B3261E }}
.frame {{ break-inside:avoid; page-break-inside:avoid; margin:1mm 0 2mm; padding-bottom:1mm; border-bottom:.5pt solid var(--rule) }}
.frame-pair figure {{ grid-column:span 6; min-width:0 }}
.frame-pair img,.missing-picture {{ display:block; width:100%; aspect-ratio:16 / 9; object-fit:contain }}
.missing-picture {{ display:grid; place-items:center; border:.5pt solid var(--rule); color:var(--secondary) }}
figcaption,.frame-note {{ font-size:7pt }} .frame-note {{ display:flex; gap:3mm; align-items:center; margin-top:1mm }}
.thumbnail {{ display:flex; align-items:center; gap:1mm; margin-left:auto }} .thumbnail img {{ width:14mm; height:auto }}
.signoff {{ break-inside:avoid; padding-top:4mm; border-top:.5pt solid var(--rule); margin-top:8mm }}
.signoff div {{ grid-column:span 4 }} .signoff span {{ display:block; width:min(50mm,100%); height:8mm; border-bottom:.5pt solid #1A1A1A }}
.signoff small {{ font-size:7pt; color:var(--secondary) }} .appendix {{ margin-top:6mm }}
@media print {{
  main {{ width:auto; margin:0 }} .no-print {{ display:none }} * {{ print-color-adjust:exact; -webkit-print-color-adjust:exact }}
  img {{ break-inside:avoid }} .frame-sheet {{ break-before:page; margin-top:0 }}
  .final-sheet {{ min-height:260mm; display:flex; flex-direction:column }}
  .final-sheet .signoff {{ margin-top:auto }}
}}
@media screen {{
  :root {{ font-size:14.5px; line-height:1.5 }}
  main {{ width:min(820px,100%); padding:0 20px; margin:28px auto }}
  h2 {{ font-size:16px }} table {{ font-size:13.5px; line-height:1.45 }}
  .document-id,.digest,figcaption,.frame-note,.signoff small {{ font-size:12.5px }}
  .frame-note {{ flex-wrap:wrap }}
}}
</style></head><body><main>{content}</main></body></html>
""", encoding="utf-8")


def report_identity(acceptance):
    manifest = acceptance.get("manifest")
    candidate = Path(acceptance["package_root"]) / MANIFEST
    if manifest and candidate.is_file():
        return file_hash(candidate), "交付清单"
    record = {"geometry": acceptance["delivery_audit"].get("geometry"), "issues": acceptance["issues"],
              "dependencies": acceptance["delivery_audit"].get("references", [])}
    return sha256(json.dumps(record, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest(), "验收记录"


def texture_sections(result, lang):
    tr = copy_for(lang)
    audit = result.get("audit") or result["acceptance"]["delivery_audit"]
    profile, opt = audit.get("vramProfile"), result.get("textureOptimization")
    names = {r.get("ref_id"): r.get("name") for r in audit.get("references", [])}
    coverage = {"COMPLETE_FOR_MODEL": "模型内完整", "PARTIAL": "部分覆盖", "UNAVAILABLE": "不可用"}

    def mb(value):
        return "—" if value is None else f"{value / 1_000_000:,.4f} MB"

    def label(code):
        return TEXTURE_LABELS[code][lang == "en-US"]

    def dims(size):
        return " × ".join(map(str, size)) if size else "—"

    content = ""
    if profile:
        rows = [("已知项", mb(profile["knownBytes"])), ("覆盖范围", tr(coverage[profile["coverage"]])),
                ("贴图", mb(profile["textureBytes"])), ("几何体", mb(profile["meshBytes"])),
                ("实例", mb(profile["instanceBytes"]))]
        body = facts(rows, tr) + f'<p class="muted">{h(tr("显存为 GPU 等效估算，不代表实际峰值。1 MB = 1,000,000 字节。"))}</p>'
        if profile["gaps"]:
            body += table(("覆盖缺口", "涉及对象"),
                          [(h(label(g["code"])), h(names.get(g["refId"]) or profile["scene"]))
                           for g in profile["gaps"]], tr)
        content += section(tr("显存估算"), body)
    if not opt:
        return content
    status = {"APPLIED": "已应用", "SKIPPED": "已跳过", "REJECTED": "已拒绝，未发布交付包"}
    presets = {"conservative": "保守", "balanced": "均衡", "aggressive": "激进"}
    roles = {"HERO_COLOR": "主色", "NORMAL": "切线法线", "DATA_SCALAR": "标量数据",
             "HDRI_ENV": "环境光", "DISPLACEMENT_HEIGHT": "位移高度", "UNKNOWN_CONSERVATIVE": "用途不明"}
    summary = " · ".join(tr(t) for t in (presets[opt["preset"]], status[opt["status"]], "仅处理交付副本"))
    rows = [(tr(title), mb(data["vramBytes"]), tr(coverage[data["coverage"]]), mb(data["diskBytes"]))
            for title, data in (("未优化副本", opt["before"]), ("候选副本", opt["after"])) if data]
    body = f"<p><strong>{h(summary)}</strong></p>" + table(("项目", "显存估算", "覆盖范围", "实测文件大小"), rows, tr)
    if opt["status"] == "REJECTED":
        reasons = [label(i["code"]) for i in result["issues"] if i["severity"] == "FAIL" and i["code"] in TEXTURE_LABELS]
        body += f'<p>{h(tr("拒绝原因"))}: {h(" · ".join(reasons))}</p>'
    items = []
    for item in opt["items"]:
        sizes = []
        for tile in item["tiles"]:
            prefix = f'{tile["tile"]}: ' if tile["tile"] is not None else ""
            sizes.append(h(prefix + dims(tile["before"]) + " → " + dims(tile["after"])))
        decision = tr("已缩小") if item["status"] == "RESIZED" else tr("已保留")
        if item["code"]:
            decision += " · " + label(item["code"])
        items.append((h(names.get(item["refId"]) or item["refId"]), tr(roles[item["role"]]), h(decision),
                      "<br>".join(sizes), str(item["degenerateNormals"])))
    body += table(("名称", "贴图用途", "处理方式", "尺寸变化", "退化法线"), items, tr)
    content += section(tr("贴图降采样"), body)
    keys = ("mad_pct", "changed_pixel_pct", "max_diff_pct", "alpha_changed_pct")
    metrics = [(str(frame["frame"]), *(f"{frame[k]:.4f}%" for k in keys)) for frame in opt["verification"]["frames"]]
    body = ""
    if metrics:
        options = result["render_options"]
        body += facts([("抽检设置", dims(options["resolution"]) + " · " +
                        tr("每帧 {samples} 采样", samples=options["samples"]))], tr)
        body += table(("帧", "MAD ≤ 0.10%", tr("变化像素") + " ≤ 0.50%", tr("最大差值") + " ≤ 12.00%",
                       tr("透明度变化") + " ≤ 0.50%"), metrics, tr)
        body += f'<p>{h(tr("仅代表本次抽检帧与渲染条件，不保证像素无损。"))}</p>'
    else:
        body = f'<p>{h(tr("未执行双路画面门禁。"))}</p>'
    return content + section(tr("双路抽帧"), body)


def render_report(path, result, studio, project, project_label=None, lang="zh-CN"):
    tr = copy_for(lang)
    acceptance = result["acceptance"]
    manifest = acceptance.get("manifest") or {}
    audit = acceptance["delivery_audit"]
    root = Path(acceptance["package_root"])
    scene = audit.get("scene_meta", {})
    integrity = result.get("zip_integrity")
    digest, basis = report_identity(acceptance)
    result["report_digest"] = digest
    date = result["generated_at"][:10]
    number = project_label or f"BG-{date.replace('-', '')}-{int(digest[:8], 16) % 10000:04}"
    files = manifest.get("files", [])
    bytes_total = sum(row["bytes"] for row in files)
    if files:
        bytes_total += (root / MANIFEST).stat().st_size if (root / MANIFEST).is_file() else 0
    elif integrity:
        bytes_total = sum(item.stat().st_size for item in walk_files(root) if item.is_file() and not item.is_symlink())
    else:
        bytes_total = (audit.get("entry_bytes") or 0) + audit.get("size", {}).get("external_bytes", 0)
    engine = value_label(scene.get("render_engine"), lang)
    mode = tr("ZIP 包" if integrity else "文件夹")
    sizes = f"{scene['resolution_x']} × {scene['resolution_y']}" if "resolution_x" in scene else "—"
    frames_range = tr("{start} 至 {end}", start=scene["frame_start"], end=scene["frame_end"]) if "frame_start" in scene else "—"
    overview_rows = [
        ("项目名称", h(project)), ("工程文件", display_path(Path(result["entry"]).name)),
        ("Blender 版本", h(scene.get("blender_version", result.get("blender_version", "—")))),
        ("渲染引擎", h(engine)), ("分辨率", h(sizes)), ("帧范围", h(frames_range)),
        ("帧率与相机", h(f"{scene.get('fps', '—')} / {scene.get('camera_name') or tr('未设置')}")),
        ("显示色彩", h(value_label(scene.get("color_management"), lang))),
        ("交付方式", mode), ("资源总数", f"{len(audit.get('references', [])):,}"),
        ("总体积", f"<code>{bytes_total:,}</code> {tr('字节')}"),
    ]
    cleanup = acceptance.get("bloatCleanup") or result.get("bloatCleanup") or {}
    if cleanup.get("enabled"):
        overview_rows.append(("隔离瘦身", h(tr("节省 {bytes} 字节 · 清理 {count} 个孤立数据块",
                                             bytes=f"{cleanup['savedBytes']:,}", count=f"{cleanup['orphansRemoved']:,}"))))
    farm = acceptance.get("farmNormalization") or result.get("farmNormalization") or {}
    if farm.get("enabled"):
        overview_rows.append(("农场规范", h(tr("规范 {scenes} 个场景输出 · 重命名 {assets} 项资源",
                                             scenes=f"{farm['normalizedOutputScenes']:,}",
                                             assets=f"{farm['renamedAssetCount']:,}"))))
    overview = facts(overview_rows, tr)
    issues = result["issues"]
    counts = Counter(row["severity"] for row in issues)
    status = result["status"] if result["status"] in STATUS_LABELS else "ERROR"
    renders = acceptance["renders"]
    frames = renders.get("delivery", {}).get("frames", [])
    inspection_text = tr("隔离环境完成 {count} 帧抽检", count=len(frames)) if frames else tr("本次依赖检查")
    if counts["FAIL"]:
        conclusion = tr("{inspection}，发现 {fail} 项阻断、{warn} 项警告、{info} 条提示，处理建议见下表。",
                        inspection=inspection_text, fail=counts["FAIL"], warn=counts["WARN"], info=counts["INFO"])
    elif counts["WARN"] or counts["INFO"]:
        if lang == "zh-CN":
            notes = "、".join(label for count, label in ((counts["WARN"], f"{counts['WARN']} 条警告"),
                                                       (counts["INFO"], f"{counts['INFO']} 条提示")) if count)
            conclusion = f"{inspection_text}，未发现阻断项（含 {notes}）。"
        else:
            conclusion = tr("{inspection}，未发现阻断项（{warn} 条警告、{info} 条提示）。",
                            inspection=inspection_text, warn=counts["WARN"], info=counts["INFO"])
    else:
        conclusion = tr("{inspection}，未发现阻断、警告或提示项。", inspection=inspection_text)
    stamp = f'<p class="stamp {status}">{h(tr(STATUS_LABELS[status]))}</p><p>{h(conclusion)}</p>'
    inspection = INTEGRITY_LABELS.get(integrity["integrity_status"], "") if integrity else (
        "已核对交付清单" if files else "已记录本次验收摘要")
    checked = len(integrity.get("verified_files", [])) if integrity else len(files)
    digest_value = integrity.get("manifest_sha256", digest) if integrity else digest
    fingerprint_rows = [("算法", "SHA-256"), (tr("{basis}哈希", basis=tr(basis)), f'<code class="digest">{h(digest_value)}</code>'),
                        ("核对文件数", f"{checked:,}"), ("校验结论", h(tr(inspection)))]
    if integrity:
        fingerprint_rows.extend([
            ("缺失 / 内容异常 / 清单外", f"{len(integrity['missing_files'])} / "
             f"{len(integrity['tampered_files'])} / {len(integrity['extra_files'])}"),
        ])
    fault_rows = [issue_row(row, index, lang, root) for index, row in enumerate(sorted(
        issues, key=lambda item: {"FAIL": 0, "WARN": 1, "INFO": 2}.get(item["severity"], 3)), 1)]
    if integrity:
        for bad in integrity["tampered_files"]:
            fault_rows.append((str(len(fault_rows) + 1), h(ISSUES_EN["HASH_MISMATCH"][0] if lang == "en-US" else CODE_TO_ZH_LABEL["HASH_MISMATCH"]),
                               display_path(bad["path"]),
                               f"{h(tr('期望'))} <code class=\"digest\">{h(bad['expected_sha256'])}</code><br>"
                               f"{h(tr('实测'))} <code class=\"digest\">{h(bad['actual_sha256'])}</code>"))
        for missing in integrity["missing_files"]:
            fault_rows.append((str(len(fault_rows) + 1), h(tr("清单文件缺失")), display_path(missing), h(tr("请重新取得原始交付包。"))))
    faults = table(("序号", "问题类别", "涉及对象", "处理结果"), fault_rows, tr, "faults")
    cards = []
    for row in frames:
        delta = row.get("mad_pct")
        caption = tr("第 {frame} 帧", frame=row["frame"])
        if row.get("baseline") and delta is not None:
            caption += " · " + tr("差异 {delta}%", delta=f"{delta:.2f}") + " · " + tr("一致" if not delta else "存在差异")
        else:
            caption += " · " + tr("独立抽检")
        labels = ("寻回前渲染", "寻回后隔离渲染") if row.get("comparison") == "before_relink" else ("源工程渲染", "隔离还原渲染")
        if result.get("textureOptimization"):
            labels = ("未优化交付副本渲染", "候选副本渲染")
        cards.append(frame_card(row.get("baseline"), row["image"], row.get("heatmap_path"), caption, labels, tr))
    omitted = acceptance["unselected_missing_frames"]
    if omitted:
        separator = ", " if lang == "en-US" else "、"
        faults += f'<p class="muted">{h(tr("抽帧上限之外的缺失帧为 {frames}。", frames=separator.join(map(str, omitted))))}</p>'
    appendix = ""
    if result.get("mapping"):
        rows = [(h(row["name"]), display_path(row["original"]), display_path(row["rewritten"])) for row in result["mapping"]]
        appendix += section(tr("路径改写对照"), table(("数据块", "原始路径", "交付路径"), rows, tr), "appendix no-print")
    size = audit.get("size", {})
    if size.get("top15"):
        rows = [(h(category(row["category"], tr)), display_path(row["path"]), f"{row['bytes']:,}")
                for row in size["top15"]]
        appendix += section(tr("依赖体积"), table(("类别", "文件", "字节"), rows, tr), "appendix no-print")
    reason = acceptance.get("visual_skip_reason")
    blank = tr(reason if reason and (lang == "zh-CN" or reason in EN) else "没有生成可用的抽帧。")
    title = tr("工程交付验收签收函")
    rejected = result.get("textureOptimization", {}).get("status") == "REJECTED"
    content = (header(studio, title, project, number, date, tr) + section(tr("交付概要"), overview) +
               section(tr("验收结论"), stamp) + section(tr("候选副本指纹" if rejected else "交付指纹摘要"),
                                                     facts(fingerprint_rows, tr)) +
               texture_sections(result, lang) + section(tr("问题与处理清单"), faults) +
               frame_sheets(cards, blank, tr) + appendix)
    document(path, f"{project} · {title}", content, digest, lang)

