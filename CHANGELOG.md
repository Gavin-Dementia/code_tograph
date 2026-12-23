# Changelog

Earlier versions: see the commits between their tags.

## 0.3.5 (2026-12-23)

- **C++ -> shader links work in more projects.** Shaders sharing a file name are
  told apart by the folder in the C++ string, then by the nearest folder; before,
  they were not linked at all. In Sascha Willems' Vulkan examples 350 of 354
  strings link now.
- **Shaders loaded from source** (`"cube.vs"`, `"shaders/mesh.frag"`) are linked
  too, and `.vs`, `.fs`, `.gs`, `.tcs`, `.tes`, `.vsh`, `.fsh` and `x.frag.glsl`
  are read as GLSL. This is for OpenGL projects; set `glsl` to the folder
  holding them.
- **HLSL** is read like GLSL: `.hlsl`, `.hlsli`, `.fx`, `.usf`, `.ush`,
  `.compute`, `.cginc`, and HLSL in `.vert` / `.frag` files. C++ strings naming a
  `.hlsl`, `.cso` or `.dxil` file are linked. Entry points are found by
  `[numthreads]`, `[shader("...")]`, `SV_Target` and `#pragma vertex / kernel`.
- **Unreal Engine**: `IMPLEMENT_GLOBAL_SHADER` and its relatives link the C++
  shader class to its function in the `.usf`, and the C++ functions using the
  class to it as well. `code-tograph init` knows Unreal projects; see
  [setup](docs/setup.md#unreal-engine).
- Functions made by a library's macro in project code (Unreal's
  `SHADER_PARAMETER`, `GENERATED_BODY`; Qt's `Q_OBJECT`) are left out; they
  counted as project functions nobody calls. Those that call the project's code
  are kept, and `unused` names the macro instead of calling them unused.
- **MSVC 14.5x with C++20**: its headers no longer cause errors in every file.
- Errors that cannot cost calls no longer mark the graph incomplete: warnings
  made errors by `/WX` or `-Werror` (every file of an MSVC project using `/WX`
  was reported), and code MSVC accepts and clang does not.
- An error in a header is printed once, with the number of files it affects;
  `--all-errors` prints them all instead of the first 20.
- A C++ file with more than 20 errors is still read to its end.
- `path` and `impact` go through shader loads, from C++ into shader code.
- Commands in response files (`@file`) are read; `build_dir` may name the file
  listing the commands. Folders named `Intermediate` are skipped.
- New settings: `shaders` (same as `glsl`, which still works) and `shader_paths`,
  the folders behind an engine's virtual `#include` paths.
- `.h` and `.inc` files in a shader folder are read only when a shader includes
  them.
- The first build after updating parses every file again.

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
