# BlendGate v1.0

**Offline delivery verification workbench for Blender 4.2 – 5.2 LTS**  
**面向 Blender 4.2 – 5.2 LTS 的离线工程交付核验工作台**

<p>
  <a href="https://blendgate.pages.dev"><strong>Website 官网</strong></a> ·
  <a href="https://github.com/dglpro/BlendGate/releases/latest"><strong>Download v1.0 下载</strong></a> ·
  <a href="https://github.com/dglpro/BlendGate/issues"><strong>Issues 问题反馈</strong></a> ·
  <a href="mailto:364397490@qq.com"><strong>Support 邮件支持</strong></a>
</p>

![BlendGate Workbench](https://blendgate.pages.dev/assets/screens/04_relink_verified_heatmap.png)

---

## Why BlendGate / 解决什么问题

Sending a `.blend` file to a client, teammate, or render farm often fails silently: pink missing textures, broken UDIM tiles, hardcoded local paths, forgotten linked libraries, or VDB/cache drift.

**BlendGate** catches delivery defects **before you send**:

| Capability | Description |
| :--- | :--- |
| **Read-Only Audit · 只读体检** | Inspects missing textures, UDIMs, out-of-root paths, linked libraries, and caches without modifying the source `.blend`. |
| **Smart Relinker · 智能断链寻回** | Indexes local asset libraries (`os.scandir` fast-path) and applies fixes strictly on an isolated copy. |
| **Isolated Verification · 脱离源目录隔离复验** | Re-opens the packaged delivery away from the original folder, renders key frames headlessly, and outputs pixel-level diff heatmaps. |
| **Direct ZIP Check · 收件方 ZIP 直验** | Drop any delivery ZIP to verify SHA-256 manifest hashes and re-render check frames. |
| **Version Diff · 双版本对照** | Compares v1 vs. v2 asset additions/removals, hashes, and render deltas. |
| **A4 Sign-Off PDF · A4 签收函** | Generates monochrome print-grade A4 acceptance reports (Studio tier supports custom team letterhead). |
| **Portable & Private · 便携零污染** | 100% offline. Windows portable build writes **zero files to `C:\`**; all runtime data stays inside `<appDir>\data\`. |

---

## Screenshots / 实机界面

| Read-Only Audit & Relink | Daylight Studio Theme | A4 Sign-Off Report |
| :---: | :---: | :---: |
| ![Audit](https://blendgate.pages.dev/assets/screens/02_audit_working_state.png) | ![Daylight](https://blendgate.pages.dev/assets/screens/10_light_mode_workbench.png) | ![PDF](https://blendgate.pages.dev/assets/screens/09_a4_signoff_report.png) |

---

## Download & Verify / 下载与校验

- **Official Website**: https://blendgate.pages.dev
- **Latest Release (Windows Portable x64)**: [BlendGate-v1.0-win-x64.zip](https://github.com/dglpro/BlendGate/releases/download/v1.0.0/BlendGate-v1.0-win-x64.zip) (`136 MB`)
- **SHA-256 (`v1.0.0`)**:
  ```text
  b16a1dadf4dc879065bff3d830ecaa6805090566fe3e5cb6d9a86946c4e0758c  BlendGate-v1.0-win-x64.zip
  ```
- **Windows SmartScreen Note**: Independent unsigned build. Verify the SHA-256 above (`Get-FileHash BlendGate-v1.0-win-x64.zip -Algorithm SHA256`), then choose **More info -> Run anyway** if prompted on first launch.
- **macOS (M1–M4 / Intel)**: Compatibility ready; `.dmg` release coming shortly.

---

## Editions / 版本说明

- **Free (`¥0` · Permanent)**: Unlimited read-only audits, relink scan/preview, 4 built-in Blender demos unlocked, zero login, no watermark.
- **Personal (`¥99` · One-time)**: Isolated packaging, relink apply, ZIP direct verify, version diff, batch queue, A4 PDF, 1 device, free v1.x updates.
- **Studio (`¥199` · One-time)**: Everything in Personal + 3 devices + custom team letterhead on A4 sign-off PDF, free v1.x updates.

---

## Repository Contents & Dual-Layer License / 仓库结构与开源协议

This public repository hosts:
1. **Official Releases & Issue Tracker** for the BlendGate desktop application.
2. **`engine/` — Open-Source Blender Python Engine (`GNU GPL v3.0`)**: All Blender-side read-only audit, smart relink, packager, headless render verification, diff, and report modules (`engine/bg_*.py`) are publicly auditable here under [LICENSE-GPLv3.txt](./LICENSE-GPLv3.txt).

The BlendGate desktop application shell (UI and offline license runtime) is proprietary commercial software governed by [BlendGate-LICENSE.txt](./BlendGate-LICENSE.txt). BlendGate is an independent tool and is not affiliated with or endorsed by the Blender Foundation.

---

## Support & Diagnostics / 反馈与支持

- Bug reports & feature requests: [GitHub Issues](https://github.com/dglpro/BlendGate/issues)
- Email support: `364397490@qq.com` (in-app **Help & Feedback -> Export diagnostics** generates a privacy-redacted diagnostics ZIP)
