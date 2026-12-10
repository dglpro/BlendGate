# BlendGate v1.1

<p>
  <strong><a href="#简体中文">简体中文</a></strong> ·
  <strong><a href="#english">English</a></strong>
  &nbsp;|&nbsp;
  <a href="https://blendgate.pages.dev">官网 / Website</a> ·
  <a href="https://github.com/dglpro/BlendGate/releases/latest">下载最新版 / Download</a> ·
  <a href="https://afdian.com/a/dglpro">爱发电 / Afdian</a> ·
  <a href="https://github.com/dglpro/BlendGate/issues">问题反馈 / Issues</a>
</p>

![BlendGate Workbench](https://blendgate.pages.dev/assets/screens/04_relink_verified_heatmap.png)

---

## 简体中文

> 面向 **Blender 4.2 – 5.2 LTS** 的离线工程交付核验工作台（Windows / macOS） · [Switch to English ↓](#english)

### 解决什么问题

给甲方、同事或云渲染农场发送 `.blend` 工程时，最容易在对方电脑上暴露静默故障：贴图变粉红、UDIM 序列断链、路径写死在本地盘、中文/空格路径炸农场、漏打外部库或 VDB 缓存。

**BlendGate v1.1** 在发送前把交付问题拦截在本机：

| 核心能力 | 说明 |
| :--- | :--- |
| **只读体检与资产卫生** | 扫描缺失贴图、UDIM、>4K 超大贴图、色彩空间错配、未烘焙模拟与未引用孤立数据，绝不修改原始 `.blend`。 |
| **谨慎隔离瘦身（实验性）** | 默认关闭；开启后仅清理隔离交付副本中无伪用户（Fake User）保护的孤立数据块，不改源工程。 |
| **渲染农场与跨平台预检** | 检出非 ASCII/中文路径、空格与敏感符号及绝对输出路径；可选在隔离副本一键转纯 ASCII POSIX 路径与相对输出路径。 |
| **智能断链寻回** | 指向本地素材库高速检索候选文件，仅在隔离副本中应用修复。 |
| **脱离源目录隔离复验** | 将交付包移出原目录重新无头渲染抽帧，生成逐像素差异热力图。 |
| **收件方 ZIP 直验 & 版本对照** | 拖入交付 ZIP 校验 SHA-256 清单与出图；对比 v1 / v2 资产增删、哈希与渲染帧差异。 |
| **A4 签收函 PDF & 零污染便携** | 导出黑白印刷级 A4 验收报告（工作室版支持自定义抬头）；纯离线运行，Windows 便携版**不向 C 盘写入数据**。 |

### 实机界面

| 只读体检与农场预检 | 浅色工作台主题 | A4 签收函报告 |
| :---: | :---: | :---: |
| ![只读体检](https://blendgate.pages.dev/assets/screens/02_audit_working_state.png) | ![浅色主题](https://blendgate.pages.dev/assets/screens/10_light_mode_workbench.png) | ![签收报告](https://blendgate.pages.dev/assets/screens/09_a4_signoff_report.png) |

### 下载与校验

- **官方网站**：https://blendgate.pages.dev
- **最新版下载（Windows x64 便携版 & macOS Apple Silicon / Intel）**：[GitHub Releases Latest](https://github.com/dglpro/BlendGate/releases/latest)
- **v1.1.0 SHA-256 校验值**：
  ```text
  bf5a8d60d4808a97409d0547833b1e8608c47450a685fe2edd6e48a04047b9fb  BlendGate-v1.1-win-x64.zip
  4a8067b9e8cd487f3570d87389551d04b715b4ca54a5ac07f35d2492a5b1bd0e  BlendGate-v1.1.0-macos-arm64.dmg
  6187ac592fe24113f9d3b4383c086106250b773000ce52698783d8d628b3902b  BlendGate-v1.1.0-macos-arm64.zip
  3ba9940712eec751982be21a251d60f76a24028d5d15d336121922af18589a35  BlendGate-v1.1.0-macos-x64.dmg
  56f1a8dc171a21b92251996a26766a1328d25510ae9c4e3f6c4f1a517b7722da  BlendGate-v1.1.0-macos-x64.zip
  ```
- **Windows SmartScreen 提示**：独立发布版未购买商业代码签名证书。核对 SHA-256 一致后，首次启动如遇蓝色提示点击**「更多信息 → 仍要运行」**即可。
- **macOS 未公证首次打开**：右键点击 **打开**，或在终端运行 `xattr -cr /Applications/BlendGate.app`。

### 版本说明与买断获取

- **免费版（¥0 · 永久）**：不限次只读体检与资产卫生/农场预检、断链扫描预览、4 套内置演示工程全功能开放，免登录、无水印。
- **个人版（¥99 · 买断）**：隔离打包与瘦身/农场规范、断链应用、ZIP 直验、版本对照、批量队列、A4 签收函 PDF；1 台设备，v1.x 免费升级。→ [前往爱发电获取](https://afdian.com/item/c1307d18f49511f1b4c4525400c8052f)
- **工作室版（¥199 · 买断）**：包含个人版全部功能 + 3 台设备授权 + A4 签收函自定义团队抬头；v1.x 免费升级。→ [前往爱发电获取](https://afdian.com/item/c1307d18f49511f1b4c4525400c8052f)
- **官方爱发电主页**：[https://afdian.com/a/dglpro](https://afdian.com/a/dglpro)（支持买断授权与开发赞助）

### 仓库内容与双层许可协议

本公开仓库包含两部分内容：
1. **官方安装包发布（Releases）与问题追踪（Issues）**。
2. **`engine/` — 开源 Blender Python 核心引擎（`GNU GPL v3.0`）**：所有运行在 Blender 侧的只读体检、断链寻回、隔离打包、无头复验、版本对照与报告模块（`engine/bg_*.py`）均按 [LICENSE-GPLv3.txt](./LICENSE-GPLv3.txt) 公开，可供审计。

BlendGate 桌面应用外壳（界面与离线授权组件）为商业软件，适用 [BlendGate-LICENSE.txt](./BlendGate-LICENSE.txt)。BlendGate 为独立工具，与 Blender Foundation 无隶属或背书关系。

### 反馈与技术支持

- 问题提交与建议：[GitHub Issues](https://github.com/dglpro/BlendGate/issues)
- 支持邮箱：`364397490@qq.com`（可在软件内点击**「帮助与反馈 → 导出诊断包」**生成自动脱敏的诊断 ZIP 一并发送）

---

## English

> Offline delivery verification workbench for **Blender 4.2 – 5.2 LTS** (Windows / macOS) · [返回简体中文 ↑](#简体中文)

### Why BlendGate

Sending a `.blend` project to a client, teammate, or render farm often fails silently: pink missing textures, broken UDIM tiles, hardcoded local paths, non-ASCII/space farm failures, or missing linked libraries and VDB caches.

**BlendGate v1.1** catches delivery defects **before you send**:

| Capability | Description |
| :--- | :--- |
| **Read-Only Audit & Asset Hygiene** | Inspects missing textures, UDIMs, >4K textures, colorspace mismatches, unbaked simulations, and unreferenced orphans without modifying the source `.blend`. |
| **Isolated Orphan Purge (Experimental)** | Off by default; removes unreferenced non-Fake-User datablocks strictly inside the isolated delivery copy, leaving the source untouched. |
| **Render-Farm & Cross-Platform Safety** | Detects non-ASCII paths, spaces/unsafe characters, and absolute render outputs; optional isolated ASCII POSIX path and relative output normalization. |
| **Smart Relinker** | Fast local asset library indexing (`os.scandir`) with fixes applied strictly on an isolated copy. |
| **Isolated Frame Verification** | Re-opens the packaged delivery away from the source folder, renders key frames headlessly, and outputs pixel-level diff heatmaps. |
| **Direct ZIP Check & Version Diff** | Drop any delivery ZIP to verify SHA-256 hashes and renders; compare v1 vs. v2 asset changes, hashes, and frame deltas. |
| **A4 Sign-Off PDF & Zero-Clutter Portable** | Monochrome print-grade A4 acceptance reports (custom team letterhead on Studio tier); 100% offline, Windows portable writes **zero files to `C:\`**. |

### Screenshots

| Read-Only Audit & Farm Preflight | Daylight Studio Theme | A4 Sign-Off Report |
| :---: | :---: | :---: |
| ![Audit](https://blendgate.pages.dev/assets/screens/02_audit_working_state.png) | ![Daylight](https://blendgate.pages.dev/assets/screens/10_light_mode_workbench.png) | ![PDF](https://blendgate.pages.dev/assets/screens/09_a4_signoff_report.png) |

### Download & Verify

- **Official Website**: https://blendgate.pages.dev
- **Latest Release (Windows x64 Portable & macOS Apple Silicon / Intel)**: [GitHub Releases Latest](https://github.com/dglpro/BlendGate/releases/latest)
- **v1.1.0 SHA-256 Checksums**:
  ```text
  bf5a8d60d4808a97409d0547833b1e8608c47450a685fe2edd6e48a04047b9fb  BlendGate-v1.1-win-x64.zip
  4a8067b9e8cd487f3570d87389551d04b715b4ca54a5ac07f35d2492a5b1bd0e  BlendGate-v1.1.0-macos-arm64.dmg
  6187ac592fe24113f9d3b4383c086106250b773000ce52698783d8d628b3902b  BlendGate-v1.1.0-macos-arm64.zip
  3ba9940712eec751982be21a251d60f76a24028d5d15d336121922af18589a35  BlendGate-v1.1.0-macos-x64.dmg
  56f1a8dc171a21b92251996a26766a1328d25510ae9c4e3f6c4f1a517b7722da  BlendGate-v1.1.0-macos-x64.zip
  ```
- **Windows SmartScreen Note**: Independent unsigned build. Verify SHA-256 above, then choose **More info -> Run anyway** on first launch.
- **macOS Unsigned Launch**: Right-click **Open**, or run `xattr -cr /Applications/BlendGate.app`.

### Editions & Storefront

- **Free (`¥0` · Permanent)**: Unlimited read-only audits, hygiene & farm preflight, relink scan/preview, 4 built-in demos unlocked, zero login, no watermark.
- **Personal (`¥99` · One-time)**: Isolated packaging, orphan purge & farm normalization, relink apply, ZIP verify, version diff, batch queue, A4 PDF, 1 device, free v1.x updates. -> [Get on Afdian](https://afdian.com/item/c1307d18f49511f1b4c4525400c8052f)
- **Studio (`¥199` · One-time)**: Everything in Personal + 3 devices + custom team letterhead on A4 sign-off PDF, free v1.x updates. -> [Get on Afdian](https://afdian.com/item/c1307d18f49511f1b4c4525400c8052f)
- **Official Afdian Page**: [https://afdian.com/a/dglpro](https://afdian.com/a/dglpro) (buyout licenses & creator support)

### Repository Contents & Dual-Layer License

This public repository hosts:
1. **Official Releases & Issue Tracker** for the BlendGate desktop application.
2. **`engine/` — Open-Source Blender Python Engine (`GNU GPL v3.0`)**: All Blender-side read-only audit, smart relink, packager, headless render verification, diff, and report modules (`engine/bg_*.py`) are publicly auditable here under [LICENSE-GPLv3.txt](./LICENSE-GPLv3.txt).

The BlendGate desktop application shell (UI and offline license runtime) is proprietary commercial software governed by [BlendGate-LICENSE.txt](./BlendGate-LICENSE.txt). BlendGate is an independent tool and is not affiliated with or endorsed by the Blender Foundation.

### Support & Diagnostics

- Bug reports & feature requests: [GitHub Issues](https://github.com/dglpro/BlendGate/issues)
- Email support: `364397490@qq.com` (in-app **Help & Feedback -> Export diagnostics** generates a privacy-redacted diagnostics ZIP)