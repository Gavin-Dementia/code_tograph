# code_tograph

Turns a C++ / GLSL codebase into an [Obsidian](https://obsidian.md) vault you
can read as a map of the code, and that Claude Code can query:

- **which folder calls which**: functions grouped by folder (`src/vulkan/frame`
  and `include/vulkan/frame` are module `vulkan/frame`), one note per module
  with the modules it calls into and is called from (with call counts) and
  the functions other modules call,
  plus an `overview/Modules.canvas` board of the dependencies; a folder with
  more than 60 functions in a few files is split by file name
  (`vulkan/VulkanContext`, `vulkan/RenderSettings`);
- **what changed**: every build compares itself with the previous one at
  function level (added / modified / removed, calls gained or lost);
  `changes.md` lists them by folder, changed notes are tagged `#changed`
  (coloured in Graph view) and the viewer marks them; or compare with a git
  ref (`changes_since = "main"`) to see what a branch touched;
- **one note per function**, with its callees listed *in the order they run*
  and links to its callers; Obsidian's Graph view draws the calls as arrows;
- **lambdas as their own notes**, labelled by where they are registered
  (`Renderer.init.addPass(ShadowPass)`), so a render-graph setup function
  reads as a list of passes instead of one blob;
- **shaders**: each GLSL file is a note with its `#include`s, its functions,
  and the C++ code that loads its `.spv`;
- **an interactive viewer**: `code_tograph.html` in the vault opens in any
  browser (offline, one file): pick a function and see its callees in call
  order on the right and its callers on the left, click `+` to open a level,
  double-click to follow a call; **Modules** (or `M`) shows the same view
  for modules, with call counts, and a module's panel lists its functions;
  changed functions are red, the paths to them open by themselves (only
  the branches that lead to a change), and
  **Next change** (`N`) steps through them; **Changes: on/off** (`C`) turns
  the highlighting off (remembered until the next change record);
  **Colour key** shows a movable panel explaining the colours;
  both side panels can be dragged wider;
  the page only lays out what is on screen,
  so an idle page uses no CPU;
- **flowcharts in the notes**: every function note has a Mermaid flowchart of
  its calls in order (getters left out), class and shader notes have an
  overview diagram, and `overview/` holds Obsidian Canvas boards of the call
  tree, the lambdas each function registers, and the C++ -> shader links;
- **registry dispatch**: callables registered now and run later (render-graph
  passes, event handlers) can be linked to the functions that run them with a
  `[[dispatch]]` rule; those edges are marked as inferred everywhere;
- **formulas**: `// @math[...]` comments become LaTeX notes linked both ways
  to the functions that implement them;
- **your notes survive**: anything you write below a marker in a generated
  note is kept when the vault is regenerated.

Calls are resolved by the compiler front end (libclang over your
`compile_commands.json`), not by matching names: chained calls
(`ctx->rt().buildBlas()`), overloads, templates, calls through Vulkan
`PFN_vk*` pointers and same-named methods in different classes all land on
the right function.

## Screenshots

The viewer (`code_tograph.html`) on a Vulkan renderer, after comparing with
an earlier commit (`--changes-since`).

**Opening page: where the changes are.** The paths from `main` to the
changed functions open by themselves; changed boxes are red, other calls
fold into "+N more". The Changed list (left) and **Next change** step
through them; **Changes: on/off** turns the red off. The colour key
(bottom right) can be dragged or hidden.

![Viewer opening on the changes since a git ref](docs/images/viewer-changes.png)

**One function's flow.** `FrameRenderer::drawFrame`: what it calls, numbered
in call order (right), who calls it (left), and the same list with file and
signature in the side panel. Red items are the changed callees.

![Call flow of one function](docs/images/viewer-function.png)

**Modules.** The **Modules** button: folders as boxes, callers left,
callees right, `N×` = calls between them; the side panel lists what other
modules call in this one, and everything it contains.

![Module view](docs/images/viewer-modules.png)

## code_tograph and graphify

If you also use graphify (the skill or its connector), the two overlap on "questions about the code". The split
code_tograph's skill follows:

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

### Updating

`/plugin update` alone does not see a new release: it compares with the
local copy of the marketplace, which is only refreshed by
`/plugin marketplace update`. To update:

```
/plugin marketplace update code-tograph
/plugin update code-tograph        # or /reload-plugins
```

The installed version is the `code-tograph==x.y.z` pin at the top of the
skill (and the version folder under `~/.claude/plugins/cache/`). A project's
`.code_tograph.toml` is shared by everyone on the project, so from 0.2.1 on
a setting the installed version does not know is ignored with a warning, and
`requires = ">=x.y.z"` makes an older version stop with "these settings need
code_tograph >= x.y.z" plus these steps. Versions up to 0.2.0 reject any
setting they do not know (including `requires` and `[[dispatch]]`) with
"unknown keys": the fix is the same update.

Then, in your project: `/code-tograph init` (finds a usable build directory
and suggests settings), `/code-tograph build`, `/code-tograph overview`,
`/code-tograph callers Renderer::drawFrame`, ... or just ask Claude who calls
something.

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
   Configuring is enough; you do not have to build first. `code-tograph init`
   lists your build directories with their generators, says which ones are
   usable, explains how to turn the export on, and prints the settings below
   (`--write` creates the file; it never overwrites one).
2. Optional: a `.code_tograph.toml` at the project root, so commands need no
   arguments:

   ```toml
   build_dir = "build"          # directory with compile_commands.json
   vault     = "../my-vault"    # where the Obsidian vault is written
   glsl      = ["shaders"]      # optional: GLSL source dirs (also the #include path)
   # only      = ["src/render"] # optional: restrict to sub-trees
   # externals = "vulkan"       # none | vulkan | all: which outside calls become notes
   # diagrams  = true           # Mermaid flowcharts + overview/ canvases
   # hide_trivial = true        # leave getters (no calls, <= 5 lines) out of the flowcharts
   # entry_points = ["Engine::tick"]   # roots besides main / shader stages (overview, unused)
   # requires  = ">=0.2.1"      # minimum code_tograph version for everyone on the project
   # module_depth = 2           # folder levels per module, after src/ or include/
   # changes_since = "main"     # mark changes since a git ref instead of since the previous build

   # callables registered now and run later (render-graph passes, event
   # handlers) are invisible to the compiler; a rule adds inferred
   # "may run" edges from the dispatchers to every lambda passed to the registrar
   # [[dispatch]]
   # registrar  = "FrameGraph::addPass"
   # dispatcher = ["FrameGraph::execute"]
   #
   # or, when each dispatcher runs only registrations naming a given enum
   # constant (e.g. a pass's stage) in the registration call:
   # [[dispatch]]
   # registrar = "FrameGraph::addPass"
   # untagged  = "PassStage::Graphics"     # for calls that rely on the default
   # [dispatch.dispatcher]
   # "FrameGraph::executeGraphics" = "PassStage::Graphics"
   # "FrameGraph::executeCompute"  = "PassStage::Compute"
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
modules/<module> (module).md             a folder: its dependencies both ways, interface, classes, files
changes.md                               what changed since the previous build (or a git ref), by folder
code_tograph.html                        interactive call-flow viewer (open in a browser)
overview/Call flow.canvas                call tree from main (or the biggest entry point)
overview/Lambdas by owner.canvas         lambdas registered per function, and shaders they reach
overview/Shaders.canvas                  C++ loaders -> shaders -> includes
overview/Modules.canvas                  modules, callers left of callees, arrows labelled with call counts; changed modules in red
index.md                                 viewer link, counts, entry points, never-called functions, classes, source commit
graph.json                               the whole graph, for queries
```

A function note:

```markdown
# Renderer::init

`void Renderer::init(Context &)`

[open in VS Code](vscode://file/...) · `src/renderer.cpp` L21-88 · class [[Renderer]]

## Flow
(Mermaid flowchart: Renderer::init -> each callee, numbered in call order;
boxes are clickable)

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

Diagrams stay readable on big functions: functions that call nothing and
are at most 5 lines long (getters, accessors) are not drawn (the note says
how many were left out, and the "Calls" list still has them; `--show-trivial`
draws them), and a diagram shows at most 25 boxes plus "+N more".

The Canvas boards are regenerated on every run until you edit one: once you
move boxes around, that board is left alone (delete it to get a fresh one).
`--no-diagrams` (or `diagrams = false`) turns all of this off.

Only notes marked `code_tograph: generated` are ever rewritten or removed.
If a function disappears but its note has your text, the note moves to
`_orphaned/` instead of being deleted.

## Queries

`code-tograph-query <command>` (what the Claude skill runs):

| Command | Answers |
|---|---|
| `overview` | entry points, most-called functions, coordinators, classes, shaders |
| `modules` | the skeleton: each module (folder) with its size, what it calls into and what calls it, shader loads apart, and the modules calling each other (`--entry` adds the functions other modules call) |
| `changes [--since <ref>]` | functions added / modified / removed since the previous build (or a git ref, against the work tree), by folder, and the unchanged functions calling them |
| `callers <fn>` / `callees <fn>` | who calls it / what it calls in order, with call sites; `callers` of a shader (`mesh.frag`, `shaders/mesh.frag`, `mesh.frag.spv` or `mesh.frag::main`) lists the C++ that loads it and the shaders that include it |
| `members <Class>` | a class's methods with caller counts |
| `path <a> <b>` | shortest call chains from a to b; a hop marked `defines lambda` is where a lambda is created, not run, and the chains it actually runs through follow (`--calls-only` for just those) |
| `flow <fn> --depth N` | ordered callee tree; getters are hidden like in the notes (`--getters` lists them), `--no-external` hides library calls, and a line says what was hidden |
| `impact <fn>` | transitive callers: what a change can affect (plus, for a `[[dispatch]]` registrar / dispatcher, the callables registered through it / run by it) |
| `unused` | never-called functions: possibly unused vs called implicitly (operators, constructors) |
| `find <text>`, `math` | search; formulas |
| `status` | have the C++/GLSL sources the graph was built from changed? (other edits do not count) |

Exit codes, the same for every command: 0 answered; 1 answered but empty
(no matches, no callers / callees, no path, no formulas); 2 could not answer
(unknown or ambiguous name, no graph, bad settings).

Names: `Class::method`, `Class.method(int)` for one overload,
`Class::get() const` for the const one of an accessor pair,
`Class::fn/addPass(Name)` for a lambda, `mesh.frag::main` for a shader stage.
Call numbers are the same everywhere (CLI, notes, viewer); filtering never
renumbers, it says how many calls it hid. Calls are numbered in evaluation
order (arguments before the call that receives them), so line numbers in a
list are not always increasing: a call spread over several lines comes
after the calls in its arguments. A call site in another file than the function (a
default argument declared in a header) is written `path:line` instead of
`L<line>`.

`code-tograph serve` serves the vault on 127.0.0.1 for browser tools that
cannot open `file://` pages.

## Formulas

```glsl
// @math[fresnel-schlick] Fresnel (Schlick):
//   F = F_0 + (1 - F_0)(1 - \cos\theta)^5
// @math-var F_0 = F0: reflectance at normal incidence
// @math-var \cos\theta = cosTheta: dot(H, V)
vec3 fresnelSchlick(float cosTheta, vec3 F0) { ... }

    color *= fresnelSchlick(c, F0); // @math-ref[fresnel-schlick]
```

A definition attaches to the function right below it (or around it); the
LaTeX is the indented comment lines after the tag. `@math-var <symbol> =
<code name>: <meaning>` maps a symbol to the variable or function holding
it (`= <code name>` is optional). Works in C++ and GLSL, in `//` and `/* */`
comments. The formula shows up where the code is: a folded `[!math]`
callout with the LaTeX and the symbols in each implementing / using
function's note, the LaTeX source in the viewer's side panel and box
tooltip, and `math` in the CLI. `/code-tograph math draft <file>` asks Claude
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
  runs, unless a `[[dispatch]]` rule adds the inferred "may run" edges.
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
