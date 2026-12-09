# Changelog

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