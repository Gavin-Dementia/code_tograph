# Changelog

Earlier versions: see the commits between their tags.

## 0.3.4 (2026-12-23)

- **Says when the graph is incomplete.** Files that did not parse are kept in
  the graph; `status`, every answer about calls, the viewer and the vault index
  mention them. A build where more than half of the C++ files have errors now
  exits 6 (the vault is still written).
- **Linux and macOS: calls are no longer lost** in files including standard
  headers. The compiler's own headers are taken from clang or gcc on `PATH`.
  On macOS the SDK is found too, and CI now tests there.
- **Calls inside templates** that have no fixed target are listed by `callers`
  as "maybe also at".
- Folders named `external`, `extern`, `vendor` and `_deps`, and the CMake build
  directory, are skipped by default. To keep one of them, set `exclude` in
  `.code_tograph.toml`; it replaces the default list.
- The first build after updating parses every file again.
