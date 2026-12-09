# Changelog

## v1.0.0

- Initial public release for Windows x64 portable (`BlendGate-v1.0-win-x64.zip`, zero writes to `C:\`).
- Read-only diagnostics for Blender 4.2 – 5.2 LTS (missing textures, UDIMs, out-of-root paths, linked libraries, caches).
- Smart missing-asset relinker with `os.scandir` fast indexing and isolated copy apply.
- Isolated headless render verification with concurrent baseline/delivery rendering and pixel diff heatmaps.
- Receiver-side direct ZIP verification, version diffing, and print-grade A4 sign-off PDFs (with custom Studio letterhead).
- Dark Studio & Daylight themes, bundled typography, zh-CN / en-US UI, offline Ed25519 licensing, and redacted diagnostics export.
- Public release of the `GNU GPL v3.0` Blender Python engine (`engine/bg_*.py`).
