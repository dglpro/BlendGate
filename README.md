# BlendGate v1.2.0

<p>
  <strong><a href="#简体中文">简体中文</a></strong> ·
  <strong><a href="#english">English</a></strong>
  &nbsp;|&nbsp;
  <a href="https://blendgate.pages.dev">官网 / Website</a> ·
  <a href="https://github.com/dglpro/BlendGate/releases/latest">下载最新版 / Download</a> ·
  <a href="https://afdian.com/a/dglpro">爱发电 / Afdian</a> ·
  <a href="https://github.com/dglpro/BlendGate/issues">问题反馈 / Issues</a>
</p>

![BlendGate Workbench](./docs/screens/11_vram_dark.png)

---

## 简体中文

> 面向 **Blender 4.2 – 5.2 LTS** 的离线工程交付核验与生产渲染工作台（Windows / macOS） · [Switch to English ↓](#english)

### 解决什么问题

给甲方、同事或云渲染农场发送 `.blend` 工程，或本机过夜渲染序列帧时，最容易遇到静默故障：贴图变粉红、UDIM 序列断链、路径写死在本地盘、显存爆掉却找不到大头、压缩贴图毁法线/细节、过夜渲染半夜卡死或出坏帧。

**BlendGate v1.2.0** 在发送和交付前把问题拦在本机：

| 核心能力 | 说明 |
| :--- | :--- |
| **只读显存账本（v1.2 新增）** | 零像素解码头探头（OIIO + 纯 Python 有界解析），按 Cycles / EEVEE 估算纹理、静态几何/细分与实例显存占用并列出覆盖缺口，绝不修改原始 `.blend`。 |
| **隔离贴图降采样与 A/B 门禁（v1.2 新增）** | 按着色器通道角色（主色 / 法线 / 标量数据）仅对隔离交付副本降采样，默认保护位移、HDRI 与未知用途；保留 16-bit PNG / EXR 精度与法线单位长度，必须通过双路 Cycles CPU 渲染 A/B 阈值才会发布，不通过自动拦包。 |
| **过夜无界面渲染队列（v1.2 新增）** | 预检隔离输入、16×16 实渲设备验证、Win Job Object / macOS PGID 整树围栏、空闲/硬超时双计时、逐帧结构与像素门禁、两阶段原子提交、连续坏帧熔断与崩溃重启对账。 |
| **只读体检、资产卫生与农场规范** | 扫描缺失贴图、UDIM、超大贴图、色彩空间错配、未烘焙模拟与孤立数据；可选在隔离副本清理孤立数据块并转纯 ASCII POSIX 路径与相对输出路径。 |
| **智能断链寻回 & 脱离源目录复验** | 本地素材库高速检索候选并在隔离副本修复；脱离源目录无头重开渲染抽帧，输出逐像素差异热力图。 |
| **收件方 ZIP 直验 & 版本对照** | 拖入交付 ZIP 校验 SHA-256 清单与出图；对比 v1 / v2 资产增删、哈希与渲染帧差异。 |
| **A4 签收函 PDF & 零污染便携** | 导出黑白印刷级 A4 验收报告（含显存估算与降采样 A/B 指标，工作室版支持自定义抬头）；纯离线运行，Windows 便携版**不向 C 盘写入数据**。 |

### 实机界面

| 只读显存账本 | 隔离降采样与结果（浅色） | 过夜生产渲染队列 | A4 签收函报告 |
| :---: | :---: | :---: | :---: |
| ![显存账本](./docs/screens/11_vram_dark.png) | ![降采样](./docs/screens/12_downsampling_light.png) | ![生产渲染](./docs/screens/15_render_active_dark.png) | ![签收报告](./docs/screens/09_a4_signoff_report.png) |

### 下载与校验

- **官方网站**：https://blendgate.pages.dev
- **最新版下载（Windows x64 便携版 & macOS Apple Silicon / Intel）**：[GitHub Releases Latest](https://github.com/dglpro/BlendGate/releases/latest)
- **v1.2.0 SHA-256 校验值**：
  ```text
  91a35cd72f767c15604b40ff8f1e9bddbef79a6dd0f63e239f01bf802fb9fe04  BlendGate-v1.2.0-win-x64.zip
  b9348103cd52ca585d2564fdd98073c4a776460ea7130bea4a0f6b49d39dab37  BlendGate-v1.2.0-macos-arm64.zip
  6bfb94e1018281cee275130ba72d920eb351dca44165889809125dccfdb1f78e  BlendGate-v1.2.0-macos-arm64.dmg
  527004a7b9321f013578567820ed98664bafd81163a7e3b79deaef45b87420bd  BlendGate-v1.2.0-macos-x64.zip
  e2931c53cc4c949062759cb437b9cb193b2b78b6f204454aaf96bf278e62951b  BlendGate-v1.2.0-macos-x64.dmg
  ```
- **Windows SmartScreen 提示**：独立发布版未购买商业代码签名证书。核对 SHA-256 一致后，首次启动如遇蓝色提示点击**「更多信息 → 仍要运行」**即可。
- **macOS 未公证首次打开**：右键点击 **打开**，或在终端运行 `xattr -cr /Applications/BlendGate.app`。

### 版本说明与买断获取

- **免费版（¥0 · 永久）**：不限次只读体检、显存账本诊断、资产卫生/农场预检、断链扫描预览、设备探测与 4 套内置演示工程全功能开放，免登录、无水印。
- **个人版（¥99 · 买断）**：隔离打包与贴图降采样/瘦身/农场规范、断链应用、ZIP 直验、版本对照、批量验收队列、过夜生产渲染队列、A4 签收函 PDF；1 台设备，v1.x 免费升级。→ [前往爱发电获取](https://afdian.com/item/c1307d18f49511f1b4c4525400c8052f)
- **工作室版（¥199 · 买断）**：包含个人版全部功能 + 3 台设备授权 + A4 签收函自定义团队抬头；v1.x 免费升级。→ [前往爱发电获取](https://afdian.com/item/c1307d18f49511f1b4c4525400c8052f)
- **官方爱发电主页**：[https://afdian.com/a/dglpro](https://afdian.com/a/dglpro)（支持买断授权与开发赞助）

### 仓库内容与双层许可协议

本公开仓库包含两部分内容：
1. **官方安装包发布（Releases）与问题追踪（Issues）**。
2. **`engine/` — 开源 Blender Python 核心引擎（`GNU GPL v3.0 or later`）**：所有运行在 Blender 侧的只读体检、显存账本、隔离贴图降采样、断链寻回、隔离打包、无头复验、过夜渲染 worker、版本对照与报告模块（`engine/bg_*.py`）均按 [LICENSE-GPLv3.txt](./LICENSE-GPLv3.txt) 公开，可供审计。

BlendGate 桌面应用外壳（界面、队列监督器与离线授权组件）为商业软件，适用 [BlendGate-LICENSE.txt](./BlendGate-LICENSE.txt)。BlendGate 为独立工具，与 Blender Foundation 无隶属或背书关系。

### 反馈与技术支持

- 问题提交与建议：[GitHub Issues](https://github.com/dglpro/BlendGate/issues)
- 支持邮箱：`364397490@qq.com`（可在软件内点击**「帮助与反馈 → 导出诊断包」**生成自动脱敏的诊断 ZIP 一并发送）

---

## English

> Offline delivery verification & production render workbench for **Blender 4.2 – 5.2 LTS** (Windows / macOS) · [返回简体中文 ↑](#简体中文)

### Why BlendGate

Sending a `.blend` project to a client, teammate, or render farm — or running overnight frame renders locally — often fails silently: pink missing textures, broken UDIM tiles, hardcoded local paths, surprise VRAM blowups, broken normal maps after manual resizing, or hung overnight renders.

**BlendGate v1.2.0** catches delivery and render defects **before they cost hours**:

| Capability | Description |
| :--- | :--- |
| **Read-Only VRAM Ledger (New in v1.2)** | Zero-decode header probes (OpenImageIO + pure-Python bounded fallback) estimating Cycles/EEVEE texture, static geometry/subsurf, and instance GPU-equivalent memory with explicit coverage gaps, without modifying the source `.blend`. |
| **Isolated Texture Downsampling & A/B Gate (New in v1.2)** | Channel-aware downsampling (`conservative` / `balanced` / `aggressive`) strictly on an isolated delivery copy, protecting displacement, HDRI, and unknown maps; preserves 16-bit PNG / HALF & FLOAT EXR precision and normal unit length; requires dual Cycles CPU A/B verification before publishing. |
| **Overnight Headless Render Queue (New in v1.2)** | Isolated preflight, 16×16 real-render Cycles/EEVEE device validation, Win32 Job Object / macOS PGID process-tree containment, idle & hard monotonic timeouts, structural + pixel frame gates, two-phase atomic frame commits, circuit breaker, and crash/restart reconciliation. |
| **Read-Only Audit, Hygiene & Farm Safety** | Inspects missing textures, UDIMs, oversized maps, colorspace mismatches, unbaked simulations, and orphans; opt-in isolated orphan purge and ASCII POSIX farm path normalization. |
| **Smart Relinker & Isolated Verification** | Fast local asset library indexing (`os.scandir`) applied strictly on a copy; re-opens packaged deliveries away from the source tree to render key frames and pixel diff heatmaps. |
| **Direct ZIP Check & Version Diff** | Drop any delivery ZIP to verify SHA-256 hashes and renders; compare v1 vs. v2 asset changes, hashes, and frame deltas. |
| **A4 Sign-Off PDF & Zero-Clutter Portable** | Monochrome print-grade A4 acceptance reports (including VRAM & A/B metrics; custom team letterhead on Studio tier); 100% offline, Windows portable writes **zero files to `C:\`**. |

### Screenshots

| Read-Only VRAM Ledger | Isolated Downsampling (Daylight) | Overnight Production Queue | A4 Sign-Off Report |
| :---: | :---: | :---: | :---: |
| ![VRAM](./docs/screens/11_vram_dark.png) | ![Downsampling](./docs/screens/12_downsampling_light.png) | ![Queue](./docs/screens/15_render_active_dark.png) | ![PDF](./docs/screens/09_a4_signoff_report.png) |

### Download & Verify

- **Official Website**: https://blendgate.pages.dev
- **Latest Release (Windows x64 Portable & macOS Apple Silicon / Intel)**: [GitHub Releases Latest](https://github.com/dglpro/BlendGate/releases/latest)
- **v1.2.0 SHA-256 Checksums**:
  ```text
  91a35cd72f767c15604b40ff8f1e9bddbef79a6dd0f63e239f01bf802fb9fe04  BlendGate-v1.2.0-win-x64.zip
  b9348103cd52ca585d2564fdd98073c4a776460ea7130bea4a0f6b49d39dab37  BlendGate-v1.2.0-macos-arm64.zip
  6bfb94e1018281cee275130ba72d920eb351dca44165889809125dccfdb1f78e  BlendGate-v1.2.0-macos-arm64.dmg
  527004a7b9321f013578567820ed98664bafd81163a7e3b79deaef45b87420bd  BlendGate-v1.2.0-macos-x64.zip
  e2931c53cc4c949062759cb437b9cb193b2b78b6f204454aaf96bf278e62951b  BlendGate-v1.2.0-macos-x64.dmg
  ```
- **Windows SmartScreen Note**: Independent unsigned build. Verify SHA-256 above, then choose **More info -> Run anyway** on first launch.
- **macOS Unsigned Launch**: Right-click **Open**, or run `xattr -cr /Applications/BlendGate.app`.

### Editions & Storefront

- **Free (`¥0` · Permanent)**: Unlimited read-only audits, VRAM ledger diagnostics, hygiene & farm preflight, relink scan/preview, device probe, 4 built-in demos unlocked, zero login, no watermark.
- **Personal (`¥99` · One-time)**: Isolated packaging, texture downsampling, orphan purge & farm normalization, relink apply, ZIP verify, version diff, verification & production render queues, A4 PDF, 1 device, free v1.x updates. -> [Get on Afdian](https://afdian.com/item/c1307d18f49511f1b4c4525400c8052f)
- **Studio (`¥199` · One-time)**: Everything in Personal + 3 devices + custom team letterhead on A4 sign-off PDF, free v1.x updates. -> [Get on Afdian](https://afdian.com/item/c1307d18f49511f1b4c4525400c8052f)
- **Official Afdian Page**: [https://afdian.com/a/dglpro](https://afdian.com/a/dglpro) (buyout licenses & creator support)

### Repository Contents & Dual-Layer License

This public repository hosts:
1. **Official Releases & Issue Tracker** for the BlendGate desktop application.
2. **`engine/` — Open-Source Blender Python Engine (`GNU GPL v3.0 or later`)**: All Blender-side read-only audit, VRAM ledger, isolated texture downsampling, smart relink, packager, headless render verification, overnight render worker, diff, and report modules (`engine/bg_*.py`) are publicly auditable here under [LICENSE-GPLv3.txt](./LICENSE-GPLv3.txt).

The BlendGate desktop application shell (UI, render supervisor, and offline license runtime) is proprietary commercial software governed by [BlendGate-LICENSE.txt](./BlendGate-LICENSE.txt). BlendGate is an independent tool and is not affiliated with or endorsed by the Blender Foundation.

### Support & Diagnostics

- Bug reports & feature requests: [GitHub Issues](https://github.com/dglpro/BlendGate/issues)
- Email support: `364397490@qq.com` (in-app **Help & Feedback -> Export diagnostics** generates a privacy-redacted diagnostics ZIP)
