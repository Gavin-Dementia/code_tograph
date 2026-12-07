# code_tograph

Turns a C++ / GLSL codebase into an [Obsidian](https://obsidian.md) vault you
can read as a map of the code, and that Claude Code can query:

- **one note per function**, with its callees listed *in the order they run*
  and links to its callers; Obsidian's Graph view draws the calls as arrows;
- **lambdas as their own notes**, labelled by where they are registered
  (`Renderer.init.addPass(ShadowPass)`), so a render-graph setup function
  reads as a list of passes instead of one blob;
- **shaders**: each GLSL file is a note with its `#include`s, its functions,
  and the C++ code that loads its `.spv`;
- **formulas**: `// @math[...]` comments become LaTeX notes linked both ways
  to the functions that implement them;
- **your notes survive**: anything you write below a marker in a generated
  note is kept when the vault is regenerated.

Calls are resolved by the compiler front end (libclang over your
`compile_commands.json`), not by matching names: chained calls
(`ctx->rt().buildBlas()`), overloads, templates, calls through Vulkan
`PFN_vk*` pointers and same-named methods in different classes all land on
the right function.

## Install (Claude Code plugin)

Requires [uv](https://docs.astral.sh/uv/getting-started/installation/)
(the plugin runs the `code-tograph` Python package with `uvx`).

```
/plugin install code-tograph --marketplace Gavin-Dementia/code_tograph
```

On Claude Code older than 2.1.275, add the marketplace first:

```
/plugin marketplace add Gavin-Dementia/code_tograph
/plugin install code-tograph@code-tograph
```

Then, in your project: `/code-tograph build`, `/code-tograph callers
Renderer::drawFrame`, `/code-tograph flow Renderer::init`, ... or just ask
Claude who calls something.

## Use without Claude

```
uvx --from code-tograph code-tograph --build-dir build --vault ../my-vault --glsl shaders
uvx --from code-tograph code-tograph-query --graph ../my-vault callers Renderer::drawFrame
```

(or `pip install code_tograph` and run `code-tograph` / `code-tograph-query`).

## Project setup

1. Your CMake project must write `compile_commands.json`: add
   `set(CMAKE_EXPORT_COMPILE_COMMANDS ON)` and use a Ninja or Makefiles
   generator (the Visual Studio and Xcode generators do not write it).
   Configuring is enough; you do not have to build first.
2. Optional: a `.code_tograph.toml` at the project root, so commands need no
   arguments:

   ```toml
   build_dir = "build"          # directory with compile_commands.json
   vault     = "../my-vault"    # where the Obsidian vault is written
   glsl      = ["shaders"]      # optional: GLSL source dirs (also the #include path)
   # only      = ["src/render"] # optional: restrict to sub-trees
   # externals = "vulkan"       # none | vulkan | all: which outside calls become notes
   ```

The tool never modifies your project. Re-runs re-parse only translation
units whose sources or headers changed and rewrite only notes whose text
changed. Parsing uses half the CPU cores at below-normal priority
(`-j N` and `--normal-priority` to change that).

## The vault

```
code/cpp/<Class>/<Class>.<method>.md     functions, grouped by class
code/cpp/_free/<function>.md
code/glsl/<shader file>/...              shader hub note + its functions
code/external/vulkan/vkCmdDraw.md        Vulkan calls at the leaves
formulas/<slug>.md
index.md                                 entry points, classes, source commit
graph.json                               the whole graph, for queries
```

A function note:

```markdown
# Renderer::init

`void Renderer::init(Context &)`

[open in VS Code](vscode://file/...) · `src/renderer.cpp` L21-88 · class [[Renderer]]

## Calls (in order)
1. [[Renderer.createSyncObjects]] - L36
2. [[Renderer.init.addPass(ShadowPass)]] (lambda) - L52
3. [[FrameGraph.addPass]] - L49, L61
...

## Called by
- [[Application.init]] - application.cpp L88

<!-- code_tograph:user -->
## My notes
(kept on regeneration)
```

Only notes marked `code_tograph: generated` are ever rewritten or removed.
If a function disappears but its note has your text, the note moves to
`_orphaned/` instead of being deleted.

## Queries

`code-tograph-query <command>` (what the Claude skill runs):

| Command | Answers |
|---|---|
| `callers <fn>` / `callees <fn>` | who calls it / what it calls in order, with call sites |
| `path <a> <b>` | shortest call chains from a to b |
| `flow <fn> --depth N` | ordered callee tree |
| `impact <fn>` | transitive callers: what a change can affect |
| `find <text>`, `math`, `status` | search; formulas; is the graph up to date with git HEAD |

Names: `Class::method`, `Class.method(int)` for one overload,
`Class::fn/addPass(Name)` for a lambda, `mesh.frag::main` for a shader stage.

## Formulas

```glsl
// @math[fresnel-schlick] Fresnel (Schlick):
//   F = F_0 + (1 - F_0)(1 - \cos\theta)^5
// @math-var F_0: reflectance at normal incidence (F0)
vec3 fresnelSchlick(float cosTheta, vec3 F0) { ... }

    color *= fresnelSchlick(c, F0); // @math-ref[fresnel-schlick]
```

A definition attaches to the function right below it (or around it); the
LaTeX is the indented comment lines after the tag. Works in C++ and GLSL,
in `//` and `/* */` comments. `/code-tograph math draft <file>` asks Claude
to propose tags for a file as a diff you accept or edit.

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

## Known limits

- Calls through `std::function` / function pointers are not resolved
  (except `PFN_vk*`); a lambda note shows where it is registered, not when it
  runs.
- Virtual calls point at the declared method, not every override.
- Calls produced by macros are attributed to the expansion site.
- GLSL calls are resolved by name and argument count (no type inference),
  through `#include`s.
- The PyPI `libclang` wheel is clang 18. For MSVC command lines the tool adds
  two defines so recent MSVC STL headers accept it (see
  [docs/design.md](docs/design.md)).

## Development

```
python -m venv .venv
.venv/Scripts/pip install -e ".[test]"     # .venv/bin/pip on Linux / macOS
.venv/Scripts/python -m pytest              # CMake hook tests need CMake + Ninja + a compiler
claude --plugin-dir .                       # try the plugin from this checkout
claude plugin validate --strict .
```

Design notes: [docs/design.md](docs/design.md).

## License

MIT
