# Changelog

## v1.2.0

- **Read-Only VRAM Ledger & Channel Classifier (`audit --vram-profile`)**: Zero-decode header probes (OpenImageIO + pure-Python bounded fallback for PNG, JPEG, TIFF LE/BE, EXR, Radiance HDR, packed images, and UDIM tiles), static GPU-equivalent Cycles/EEVEE texture & geometry/subsurf/instance estimation with explicit coverage gaps, and shader/world channel role classification (`HERO_COLOR`, `NORMAL`, `DATA_SCALAR`, `DISPLACEMENT_HEIGHT`, `HDRI_ENV`, `UNKNOWN_CONSERVATIVE`).
- **Isolated Texture Downsampling & A/B Visual Verification (`pack-and-verify --texture-preset`)**: Content-aware downsampling (`conservative`, `balanced`, `aggressive`) strictly on an isolated delivery copy (source `.blend` stays 100% read-only) with linear color/alpha handling, tangent normal renormalization, 16-bit PNG & HALF/FLOAT EXR preservation, transactional UDIM/packed rewrite, and strict dual-render Cycles CPU A/B gate (`MAD ≤ 0.10%`, `Changed pixels ≤ 0.50%`, `Max diff ≤ 12.00%`, `Alpha diff ≤ 0.50%`) that blocks publication and ZIP export on rejection.
- **Overnight Headless Render Queue (`bg_render_worker.py` + Process-Tree Supervisor)**: Isolated read-only preflight (rejecting writable caches, unbaked simulations, and Compositor File Output nodes), 16×16 real-render Cycles/EEVEE device validation, Win32 Job Object / macOS PGID process-tree containment, idle & hard monotonic timeouts, structural + pixel frame gates, two-phase atomic frame commits with SHA-256 receipts, circuit breaker, and crash/restart reconciliation.
- **Desktop Workbench Typography & Layout Upgrade**: Scaled bilingual (`zh-CN` / `en-US`) Dark & Daylight Swiss-industrial UI (`1400×880` default window, zero-overflow verified at `1280×800`, compact density preserved), VRAM Estimate tab, Texture Downsampling & A/B metrics views, Production Render Queue workspace, close confirmation dialog while rendering, and updated HTML / A4 sign-off reports.

## v1.1.2

- **ZIP Direct Verification & Integrity Hardening**: Strictly requires every in-package dependency consumed by Blender to be registered in `manifest.sha256.json` before awarding `VERIFIED` (revoking `VERIFIED` to `TAMPERED` if an unhashed extra asset is referenced). Added member-count and declared/streamed byte extraction budgets with automatic cleanup on abort.
- **Entry Selection & Diff Reliability**: Rejects mismatched sibling manifests on loose `.blend` inputs and flags ambiguous multi-scene top-level third-party ZIPs; Version Diff now samples shared overlapping timeline frames and preserves unknown historical hashes instead of hashing present-day disk files.
- **Smart Relinker & Verification Edge Cases**: Relink scan invalidates stale cached audits when `.blend` or dependencies change on disk, supports dotted cache directory names (e.g. `sim.v1`), and honors `--max-frames` during isolated acceptance. Intentional pure-black or magenta frames that match the baseline within tolerance now emit `WARN` instead of false `FAIL`.
- **Desktop Updater, Logs & PDF Cache**: Desktop update checker now routes `win32-x64`, `darwin-arm64`, and `darwin-x64` to platform-specific or release URLs (never sending macOS users to the Windows ZIP); log drawer includes OOM sequential retry logs; PDF export verifies trailer and xref integrity before reusing cached PDFs.

## v1.1.1

- **Real-World Blind Stress-Test Fixes** (verified on official Blender scenes `classroom`, `UDIM_monster`, `lava_fluid-viscosity-demo`, and `blender-5.2-splash`):
  - Prevented unbaked fluid domains defaulting to `/tmp` or `C:\tmp\` from sweeping unrelated OS files.
  - Recognized Blender 4.3–5.2 bundled Essentials brush libraries as `BUNDLED_LIBRARY` without false `PATH_ESCAPE` or duplication.
  - Prevented in-memory baked particle systems from emitting bogus `//blendcache_*` coverage issues.
  - Added memory-aware sequential verification rendering with OOM retry fallback for heavy scenes.
- Wired official Afdian creator storefront links across desktop and website.

## v1.1.0

- **Asset Hygiene & Cautious Isolated Bloat Cleanup**: Read-only audit now reports unreferenced orphan datablocks (while preserving Fake-User protected data), oversized (>4K) textures, color-space mismatches, and unbaked simulations. Opt-in `--purge-orphans` (default OFF) cleans unreferenced local orphans strictly inside the isolated delivery copy without touching the source `.blend`.
- **Render-Farm & Cross-Platform Safety Preflight**: Read-only audit detects non-ASCII/CJK paths, spaces/farm-hostile characters, and absolute Windows render output paths. Opt-in `--farm-safe` (default OFF) normalizes isolated delivery paths to pure ASCII POSIX (including UDIM tiles and linked `.blend` libraries) and relative `//render_output/frame_` output paths.
- **A4 Sign-Off PDF & UI Updates**: Workbench displays Asset Hygiene & Farm Safety cards (Dark & Daylight, zh-CN & en-US), opt-in controls, and includes cleanup/normalization metrics in verification results and A4 sign-off PDFs.
- **macOS Full Parity**: Verified GitHub Actions macOS `arm64` (Apple Silicon) + `x64` (Intel) build pipeline with bundled typography, `findBlenderPython()` fast-path, and v1.1.0 feature parity.

## v1.0.0

- Initial public release for Windows x64 portable (`BlendGate-v1.0-win-x64.zip`, zero writes to `C:\`).
- Read-only diagnostics for Blender 4.2 – 5.2 LTS (missing textures, UDIMs, out-of-root paths, linked libraries, caches).
- Smart missing-asset relinker with `os.scandir` fast indexing and isolated copy apply.
- Isolated headless render verification with concurrent baseline/delivery rendering and pixel diff heatmaps.
- Receiver-side direct ZIP verification, version diffing, and print-grade A4 sign-off PDFs (with custom Studio letterhead).
- Dark Studio & Daylight themes, bundled typography, zh-CN / en-US UI, offline Ed25519 licensing, and redacted diagnostics export.
- Public release of the `GNU GPL v3.0` Blender Python engine (`engine/bg_*.py`).