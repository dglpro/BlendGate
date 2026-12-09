# BlendGate v1.0

<p>
  <strong><a href="#简体中文">简体中文</a></strong> ·
  <strong><a href="#english">English</a></strong>
  &nbsp;|&nbsp;
  <a href="https://blendgate.pages.dev">官网 / Website</a> ·
  <a href="https://github.com/dglpro/BlendGate/releases/latest">下载 v1.0 / Download</a> ·
  <a href="https://github.com/dglpro/BlendGate/issues">问题反馈 / Issues</a>
</p>

![BlendGate Workbench](https://blendgate.pages.dev/assets/screens/04_relink_verified_heatmap.png)

---

## 简体中文

> 面向 **Blender 4.2 – 5.2 LTS** 的离线工程交付核验工作台 · [Switch to English ↓](#english)

### 解决什么问题

给甲方、同事或渲染农场发送 `.blend` 工程时，最容易在对方电脑上暴露静默故障：贴图变粉红、UDIM 序列断链、路径写死在本地盘、漏打外部库或 VDB 缓存。

**BlendGate** 在发送前把交付问题拦截在本机：

| 核心能力 | 说明 |
| :--- | :--- |
| **只读体检** | 扫描缺失贴图、UDIM、越界路径、外部链接库与缓存，绝不修改原始 `.blend` 文件。 |
| **智能断链寻回** | 指向本地素材库快速检索候选文件，仅在隔离副本中应用修复。 |
| **脱离源目录隔离复验** | 将交付包移出原目录重新无头渲染抽帧，生成逐像素差异热力图。 |
| **收件方 ZIP 直验** | 拖入任意交付 ZIP，直接校验 SHA-256 清单哈希并抽帧复验。 |
| **双版本对照** | 对比 v1 / v2 工程的资产增删、文件哈希变更与渲染帧差异。 |
| **A4 签收函 PDF** | 导出黑白印刷级 A4 验收签收报告（工作室版支持自定义团队抬头）。 |
| **便携与隐私** | 纯离线运行；Windows 便携版**不向 C 盘写入数据**，运行数据全部留在软件同级 `data` 目录。 |

### 实机界面

| 只读体检与断链定位 | 浅色工作台主题 | A4 签收函报告 |
| :---: | :---: | :---: |
| ![只读体检](https://blendgate.pages.dev/assets/screens/02_audit_working_state.png) | ![浅色主题](https://blendgate.pages.dev/assets/screens/10_light_mode_workbench.png) | ![签收报告](https://blendgate.pages.dev/assets/screens/09_a4_signoff_report.png) |

### 下载与校验

- **官方网站**：https://blendgate.pages.dev
- **最新版下载（Windows x64 便携版）**：[BlendGate-v1.0-win-x64.zip](https://github.com/dglpro/BlendGate/releases/download/v1.0.0/BlendGate-v1.0-win-x64.zip)（约 `136 MB`）
- **SHA-256 校验值（`v1.0.0`）**：
  ```text
  b16a1dadf4dc879065bff3d830ecaa6805090566fe3e5cb6d9a86946c4e0758c  BlendGate-v1.0-win-x64.zip
  ```
- **Windows SmartScreen 提示**：独立发布版未购买商业代码签名证书。下载后可先用 PowerShell 执行 `Get-FileHash BlendGate-v1.0-win-x64.zip -Algorithm SHA256` 核对一致；首次启动若弹出蓝色安全提示，点击**「更多信息 → 仍要运行」**即可。
- **macOS（M1–M4 / Intel）**：已完成兼容适配，`.dmg` 安装包即将同步发布。

### 版本说明

- **免费版（¥0 · 永久）**：不限次只读体检、断链扫描与预览、4 套内置演示工程全功能开放，免登录、无水印。
- **个人版（¥99 · 买断）**：隔离打包、断链一键应用、ZIP 直验、版本对照、批量队列、A4 签收函 PDF；1 台设备，支持 v1.x 免费升级。
- **工作室版（¥199 · 买断）**：包含个人版全部功能 + 3 台设备授权 + A4 签收函自定义团队抬头；支持 v1.x 免费升级。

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

> Offline delivery verification workbench for **Blender 4.2 – 5.2 LTS** · [返回简体中文 ↑](#简体中文)

### Why BlendGate

Sending a `.blend` project to a client, teammate, or render farm often fails silently: pink missing textures, broken UDIM tiles, hardcoded local paths, forgotten linked libraries, or VDB/cache drift.

**BlendGate** catches delivery defects **before you send**:

| Capability | Description |
| :--- | :--- |
| **Read-Only Audit** | Inspects missing textures, UDIMs, out-of-root paths, linked libraries, and caches without modifying the source `.blend`. |
| **Smart Relinker** | Indexes local asset libraries (`os.scandir` fast-path) and applies fixes strictly on an isolated copy. |
| **Isolated Verification** | Re-opens the packaged delivery away from the original folder, renders key frames headlessly, and outputs pixel-level diff heatmaps. |
| **Direct ZIP Check** | Drop any delivery ZIP to verify SHA-256 manifest hashes and re-render check frames. |
| **Version Diff** | Compares v1 vs. v2 asset additions/removals, hashes, and render deltas. |
| **A4 Sign-Off PDF** | Generates monochrome print-grade A4 acceptance reports (Studio tier supports custom team letterhead). |
| **Portable & Private** | 100% offline. Windows portable build writes **zero files to `C:\`**; all runtime data stays inside `<appDir>\data\`. |

### Screenshots

| Read-Only Audit & Relink | Daylight Studio Theme | A4 Sign-Off Report |
| :---: | :---: | :---: |
| ![Audit](https://blendgate.pages.dev/assets/screens/02_audit_working_state.png) | ![Daylight](https://blendgate.pages.dev/assets/screens/10_light_mode_workbench.png) | ![PDF](https://blendgate.pages.dev/assets/screens/09_a4_signoff_report.png) |

### Download & Verify

- **Official Website**: https://blendgate.pages.dev
- **Latest Release (Windows Portable x64)**: [BlendGate-v1.0-win-x64.zip](https://github.com/dglpro/BlendGate/releases/download/v1.0.0/BlendGate-v1.0-win-x64.zip) (`136 MB`)
- **SHA-256 Checksum (`v1.0.0`)**:
  ```text
  b16a1dadf4dc879065bff3d830ecaa6805090566fe3e5cb6d9a86946c4e0758c  BlendGate-v1.0-win-x64.zip
  ```
- **Windows SmartScreen Note**: Independent unsigned build. Verify the SHA-256 above (`Get-FileHash BlendGate-v1.0-win-x64.zip -Algorithm SHA256`), then choose **More info -> Run anyway** if prompted on first launch.
- **macOS (M1–M4 / Intel)**: Compatibility ready; `.dmg` release coming shortly.

### Editions

- **Free (`¥0` · Permanent)**: Unlimited read-only audits, relink scan/preview, 4 built-in Blender demos unlocked, zero login, no watermark.
- **Personal (`¥99` · One-time)**: Isolated packaging, relink apply, ZIP direct verify, version diff, batch queue, A4 PDF, 1 device, free v1.x updates.
- **Studio (`¥199` · One-time)**: Everything in Personal + 3 devices + custom team letterhead on A4 sign-off PDF, free v1.x updates.

### Repository Contents & Dual-Layer License

This public repository hosts:
1. **Official Releases & Issue Tracker** for the BlendGate desktop application.
2. **`engine/` — Open-Source Blender Python Engine (`GNU GPL v3.0`)**: All Blender-side read-only audit, smart relink, packager, headless render verification, diff, and report modules (`engine/bg_*.py`) are publicly auditable here under [LICENSE-GPLv3.txt](./LICENSE-GPLv3.txt).

The BlendGate desktop application shell (UI and offline license runtime) is proprietary commercial software governed by [BlendGate-LICENSE.txt](./BlendGate-LICENSE.txt). BlendGate is an independent tool and is not affiliated with or endorsed by the Blender Foundation.

### Support & Diagnostics

- Bug reports & feature requests: [GitHub Issues](https://github.com/dglpro/BlendGate/issues)
- Email support: `364397490@qq.com` (in-app **Help & Feedback -> Export diagnostics** generates a privacy-redacted diagnostics ZIP)
