# Changelog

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