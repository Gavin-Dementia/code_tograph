# Setup

[← README](../README.md) · **Setup** · [Viewer](viewer.md) · [Queries](queries.md) ·
[Changes](changes.md) · [Modules](modules.md) · [Vault](vault.md) ·
[Formulas](formulas.md) · [Limits](limits.md)

- [Install (Claude Code plugin)](#install-claude-code-plugin)
- [Updating](#updating)
- [Project setup](#project-setup)
- [Settings reference](#settings-reference)
- [Use without Claude](#use-without-claude)
- [Unreal Engine](#unreal-engine)
- [Regenerate after every build (CMake)](#regenerate-after-every-build-cmake)
- [code_tograph and graphify](#code_tograph-and-graphify)
- [Working on code_tograph](#working-on-code_tograph)

## Install (Claude Code plugin)

Requires [uv](https://docs.astral.sh/uv/getting-started/installation/)
(the plugin runs the `code-tograph` Python package with `uvx`).

Names, so they are easy to type: the GitHub repository / marketplace source
is `Gavin-Dementia/code_tograph` (underscore); the plugin, the skill and the
commands are `code-tograph` (hyphen); the Python package is `code_tograph`
(PyPI accepts `code-tograph` too).

```
/plugin install code-tograph --marketplace Gavin-Dementia/code_tograph
```

On Claude Code older than 2.1.275, add the marketplace first:

```
/plugin marketplace add Gavin-Dementia/code_tograph
/plugin install code-tograph@code-tograph
```

Then, in your project: `/code-tograph init` (finds a usable build directory
and suggests settings), `/code-tograph build`, `/code-tograph overview`,
`/code-tograph callers Renderer::drawFrame`, ... or just ask Claude who calls
something.

## Updating

`/plugin update` alone does not see a new release: it compares with the
local copy of the marketplace, which is only refreshed by
`/plugin marketplace update`. To update:

```
/plugin marketplace update code-tograph
/plugin update code-tograph        # or /reload-plugins
```

The installed version is the `code-tograph==x.y.z` pin at the top of the
skill (and the version folder under `~/.claude/plugins/cache/`).

A project's `.code_tograph.toml` is shared by everyone on the project, so from
0.2.1 on a setting the installed version does not know is ignored with a
warning, and `requires = ">=x.y.z"` makes an older version stop with "these
settings need code_tograph >= x.y.z" plus these steps. Versions up to 0.2.0
reject any setting they do not know (including `requires` and `[[dispatch]]`)
with "unknown keys": the fix is the same update.

After an update, the first build may re-parse every file once (the parse
cache is tied to the extractor's code) and compares function bodies only
from the second build on, when the way bodies are hashed changed.

## Project setup

1. Your CMake project must write `compile_commands.json`: add
   `set(CMAKE_EXPORT_COMPILE_COMMANDS ON)` and use a Ninja or Makefiles
   generator (the Visual Studio and Xcode generators do not write it).
   Configuring is enough; you do not have to build first.
   `code-tograph init` lists your build directories with their generators,
   says which ones are usable, explains how to turn the export on, and
   prints the settings below (`--write` creates the file; it never
   overwrites one).
2. On Linux and macOS, have clang (or gcc) installed: libclang from PyPI comes
   without the compiler's own headers (`stddef.h`, ...), so code_tograph
   takes them from there and warns if it finds none. clang is better: gcc's
   SIMD headers (`immintrin.h`) do not parse. On macOS the Xcode command line
   tools (`xcode-select --install`) are enough. MSVC builds need nothing.
3. Optional: a `.code_tograph.toml` at the project root, so commands need no
   arguments (see below).

The tool never modifies your project. Re-runs re-parse only translation
units whose sources or headers changed and rewrite only notes whose text
changed. Parsing uses half the CPU cores at below-normal priority
(`-j N` and `--normal-priority` to change that).

## Settings reference

```toml
build_dir = "build"          # directory with compile_commands.json
vault     = "../my-vault"    # where the Obsidian vault is written
shaders   = ["shaders"]      # optional: GLSL / HLSL source dirs, sub-folders included (also the #include path); "glsl" is the older name
# shader_paths = { "/Engine" = "C:/UE_5.5/Engine/Shaders" } # folders behind an engine's virtual #include paths
# only      = ["src/render"] # optional: restrict to sub-trees
# exclude   = ["third_party", "libs"] # folder names to skip, replacing the default list (below)
# externals = "vulkan"       # none | vulkan | all: which outside calls become notes
# diagrams  = true           # Mermaid flowcharts + overview/ canvases
# hide_trivial = true        # leave getters (no calls, <= 5 lines) out of the flowcharts
# entry_points = ["Engine::tick"]   # roots besides main / shader stages (overview, unused)
# requires  = ">=0.3.1"      # minimum code_tograph version for everyone on the project
# module_depth = 2           # folder levels per module, after src/ or include/
# changes_since = "main"     # mark changes since a git ref instead of since the previous build
```

Skipped by default, at any depth: folders named `third_party`, `external`,
`extern`, `vendor`, `_deps`, `out`, `build` and `Intermediate`. `exclude` replaces that list,
so repeat the names you still want skipped. A CMake build
directory is always skipped, whatever it is called, unless it also holds the
sources.

### Registry dispatch (`[[dispatch]]`)

Callables registered now and run later (render-graph passes, event
handlers) are invisible to the compiler: it sees the lambda being *passed*
to `addPass`, not being *run* by `execute`. A rule adds inferred "may run"
edges from the dispatchers to every lambda passed to the registrar; they are
marked as inferred everywhere (dashed yellow in the viewer).

```toml
[[dispatch]]
registrar  = "FrameGraph::addPass"
dispatcher = ["FrameGraph::execute"]
```

When each dispatcher runs only the registrations naming a given enum
constant (for example a pass's stage) in the registration call:

```toml
[[dispatch]]
registrar = "FrameGraph::addPass"
untagged  = "PassStage::Graphics"     # for calls that rely on the default
[dispatch.dispatcher]
"FrameGraph::executeGraphics" = "PassStage::Graphics"
"FrameGraph::executeCompute"  = "PassStage::Compute"
```

Rules naming nothing in the graph are warnings, not errors.

## Use without Claude

```
uvx --from code-tograph code-tograph --build-dir build --vault ../my-vault --shaders shaders
uvx --from code-tograph code-tograph-query --graph ../my-vault callers Renderer::drawFrame
```

(or `pip install code_tograph` and run `code-tograph` / `code-tograph-query`).
Useful build options:

| Option | Does |
|---|---|
| `--changes-since <ref>` | mark changes since a git ref instead of since the previous build |
| `--graph-only <file>` | write only the graph JSON (no vault), e.g. for a scratch comparison |
| `--no-diagrams` | no Mermaid flowcharts or canvases |
| `--show-trivial` | draw getters in the flowcharts too |
| `-j N`, `--normal-priority` | parse with N processes / at normal priority |
| `--no-cache` | re-parse every translation unit |
| `--extra-arg <arg>` | an extra compiler argument for libclang (repeatable), e.g. `-DSOME_DEFINE` |
| `--all-errors` | print every C++ parse error, not the first 20 |
| `--warn-only` | always exit 0 (for build hooks) |

A build exits 0 when the graph was written, 2 for bad settings or no
`compile_commands.json`, 3 when nothing could be parsed, 4 when the vault could
not be written, 5 when it was written but `@math` tags have errors, and 6 when
it was written but more than half of the C++ files had parse errors. With
fewer broken files it exits 0, and [queries](queries.md#incomplete-graphs) and
the viewer say what is missing.

`code-tograph serve` serves the vault on 127.0.0.1 for browser tools that
cannot open `file://` pages.

## Unreal Engine

Build the project once (the editor target), so that the headers Unreal
generates exist. Then let Unreal list its compile commands: in the editor
**Tools > Refresh Visual Studio Code Project**, or from a command prompt

```
"<engine folder>\Engine\Build\BatchFiles\Build.bat" -projectfiles "-project=<project folder>\<Project>.uproject" -game -rocket -progress -VSCode
```

VS Code itself is not needed. In the project folder, `code-tograph init --write`
finds the list (`.vscode/compileCommands_<Project>.json`; `build_dir` may name a
file) and writes the settings. A `compile_commands.json` from UnrealBuildTool's
`-mode=GenerateClangDatabase` works as well.

What is linked:

- `IMPLEMENT_GLOBAL_SHADER(FBlurCS, "/Plugin/Fx/Private/Blur.usf", "MainCS", SF_Compute)`
  and its relatives: the class loads `MainCS` in that file. This is read from
  the text, so it does not depend on the engine headers.
- C++ functions using the class (`TShaderMapRef<FBlurCS>`,
  `FBlurCS::FParameters`): `callers MainCS` shows them "through FBlurCS", and
  `path` goes from C++ into the shader code.
- `/Plugin/<Name>/...` includes, by the plugin's folder. `/Engine/...` is left
  out like the engine's C++; to read engine shaders too, add
  `<engine folder>/Engine/Shaders` to `shaders`.

Not linked: materials and the shader code Unreal generates from them, and
Blueprint calls. Folders named `Intermediate` are skipped.

## Regenerate after every build (CMake)

```cmake
if(CODE_TOGRAPH_DIR)   # path to a checkout of this repo
    include(${CODE_TOGRAPH_DIR}/cmake/code_tograph.cmake)
    code_tograph_add_target(VAULT ${CODE_TOGRAPH_VAULT} TARGETS app
                            GLSL_DIRS ${CMAKE_SOURCE_DIR}/shaders)
endif()
```

`cmake --build build --target code_tograph`, or `AUTO ON` to refresh on every
build (a failure there is only a warning, never a failed build). Without
`CODE_TOGRAPH_DIR` the project builds exactly as before.

## code_tograph and graphify

If you also use graphify (the skill or its connector), the two overlap on
"questions about the code". The split code_tograph's skill follows:

| Question | Use |
|---|---|
| who calls X, what X calls (in order), path A -> B, what a change to X affects | code_tograph |
| which folder calls which and how often, a module's interface | code_tograph |
| what changed since the last build / a branch, and what calls it | code_tograph |
| which C++ loads a shader, which code implements a formula | code_tograph |
| what the project or a subsystem does, its design, why it is built so | graphify |
| docs, papers, non-C++ code, concepts | graphify |

code_tograph answers *where* and *who* from the compiler and your local,
unpushed code; graphify answers *what* and *why*. graphify's own skill says
to prefer it whenever `graphify-out/` exists, so put the split in the
project's `CLAUDE.md` (it overrides both skills); when Claude sets a
project up with `/code-tograph init`, it offers to add a ready-made paragraph.

## Working on code_tograph

```
python -m venv .venv
.venv/Scripts/pip install -e ".[test]"     # .venv/bin/pip on Linux / macOS
.venv/Scripts/python -m pytest              # CMake hook tests need CMake + Ninja + a compiler
claude --plugin-dir .                       # try the plugin from this checkout
claude plugin validate --strict .
```

How it works inside: [design notes](design.md).
