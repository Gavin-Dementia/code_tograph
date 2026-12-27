# Design

[← README](../README.md) · How code_tograph works inside, for contributors.
For using it, start with the [guides](../README.md#documentation).
What is planned next, and why: [decisions](decisions/README.md).

```
compile_commands.json ─> cpp_extract (libclang) ─────┐
shader dirs ───────────> glsl_extract (tree-sitter, GLSL and HLSL) ─┴─> Graph ─> dispatch ─> math_tags ─> graph.json
                                                                                               ├─> vault_writer ─> notes, diagrams, viewer
                                                                                               └─> query (Claude skill)
```

Extractors never write notes and the writer never parses code: the graph
(`code_tograph/model.py`, written as `graph.json`) is the only thing between
them, so each side is tested on its own.

## Graph

Nodes have an `id`, a `kind` and fields; edges are `(from, relation, to)`
with call-site lines.

| kind | id | notes |
|---|---|---|
| `function` | libclang USR (C++), `glsl:<file>#<name>(<param types>)` (`hlsl:` for HLSL) | `qualified`, `signature`, `params`, `file`, `line`, `end_line`, `lang`, `class` / `shader`, `entry` (stage, for a shader entry point) |
| `lambda` | `<parent id>#lambda@<line>` | `parent`, `label`, `registered_by` (the call it is passed to), `registered_with` (enum tags in that call) |
| `class` | USR | `methods` |
| `shader` | `shader:<path>` | `lang` (`glsl` / `hlsl`), `stage` (from the extension), `includes` |
| `formula` | `math:<slug>` | `latex`, `title`, `vars`, `var_code`, `defined_at` |
| `external` | USR, or `glsl-builtin:<name>` / `hlsl-builtin:<name>` | `origin` (`vulkan`, `glsl`, ...) |

| relation | from -> to |
|---|---|
| `calls` | function/lambda -> function/lambda/external; `sites`, `order` |
| `defines_lambda` | function -> lambda |
| `member_of` | function -> class |
| `includes` | shader -> shader |
| `loads_shader` | function or Unreal shader class -> shader, or the entry function in it when known; `spv`: the string literal naming it, a `.spv` or a source file |
| `implements` / `uses_formula` | function -> formula |
| `dispatches` | function -> lambda, inferred from a `[[dispatch]]` rule; `via` (registrar), `when` (tag) |

`file` is relative to the project root. A site is a line in the source
node's file, or `"path:line"` when it is elsewhere (a default argument
declared in a header, inline code from another file). `order` ranks a caller's calls by
evaluation position (end of the call expression, so `a.f(b())` gives
`a, b, f`). The same function seen from many translation units is merged;
a definition wins over a declaration. `graph.json` also records the
project's git commit (`-dirty` if modified) for display, and a snapshot of
its inputs for freshness (see below).

## C++ (`cpp_extract.py`)

- Commands come from `compile_commands.json` (`arguments` or `command`,
  tokenized with Windows rules on Windows). Output-only flags are dropped;
  `cl.exe` / `clang-cl` commands are parsed with `--driver-mode=cl`.
- Only cursors in files under the project root and outside excluded dirs
  (`DEFAULT_EXCLUDE`, and a separate CMake build directory) become nodes.
- `CALL_EXPR` -> `cursor.referenced`: chained calls give one edge per link;
  template specializations are mapped back to their template; implicit
  special members (compiler-generated constructors, `operator=`) are
  skipped; a call through a closure links to the lambda node; a call through
  a field/variable typed `PFN_vkX` links to external `vkX`.
- Lambdas passed to a call are labelled `<callee>(<first string literal>)`.
- String literals ending like a shader file (`LITERAL_EXTS`: `.spv`, `.cso`,
  `.dxil`, `.glsl`, `.hlsl`, the stage extensions) become `loads_shader` placeholders holding the
  literal and the file it stands in, resolved by the GLSL step.
- Unreal: `IMPLEMENT_*SHADER*(class, path, function, SF_x)` is read from the
  text of the TU's file, giving `loads_shader` from the class to the function
  (`spv:<file>|<path>|<function>|<stage>` until the shaders are read). A
  `TYPE_REF` to a class deriving from `FShader` in a body gives
  `spvclass:<class>`, replaced by edges to what the class is bound to, with the
  class in the edge's `class`.
- Response files (`@file`) in a command are expanded, since libclang does not.
- One process per translation unit, half the cores by default, below-normal
  priority. Results are cached per TU, keyed on the command, the mtimes of
  the TU and every header it includes, and a hash of the extractor's and the
  model's source. A TU missing a header is not cached (the missing file is
  not among its dependencies). A full build deletes the cache files it did
  not use, so older versions' files do not pile up.
- The PyPI libclang wheel is clang 18; MSVC STL headers from VS 2026 refuse
  clangs older than 22 (`STL1000`) and use `__builtin_verbose_trap`. For
  `cl` commands the tool adds `-D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH`
  and a macro for `__builtin_verbose_trap` (`MSVC_COMPAT_ARGS`), and macros
  for the type traits clang 18 lacks (`__is_layout_compatible`, ...). Those
  answer approximately, which is enough: only the call graph is read.
- An error is counted only if it can cost calls (`_loses_code`). One that a
  `-W` option turns off is a warning by nature, whether `/WX` or clang made it
  an error; the code was understood. The one other exception is a nested class
  with member initializers used in a default argument, which MSVC accepts.
- A function or lambda whose whole text is one macro use (`GENERATED_BODY()`)
  belongs to the project only if the macro is defined there, the arguments
  hold statements, or its body calls the project's code. A lambda left out
  gives its calls to the function it is in.

- The wheel also lacks the compiler's own headers (`stddef.h`, ...). For
  commands that are not cl-style and do not choose their own, a small probe
  checks whether libclang finds them; if not, `builtin_header_args` takes
  clang's (`-resource-dir`, version 18 first) or else gcc's (`-idirafter`,
  after libc++'s wrappers) and adds them to the commands. On macOS commands
  without `-isysroot` also get the SDK `xcrun` names. Apple's libc++ uses a few builtins
  newer than clang 18; macros stand in for them (`MACOS_COMPAT_ARGS`).
- What the graph misses is kept in it: `meta.parse` (number of TUs, first error
  of each one with errors) and `meta.unresolved_calls` (`[name, "file:line"]` of
  calls without a target, e.g. type-dependent ones in templates).
  `analysis.incomplete()` is the one line every output shows. Only C++ is
  covered; shader parse errors are printed by the build.

## Shaders (`glsl_extract.py`)

- tree-sitter-glsl and tree-sitter-hlsl. The extension tells the language;
  a stage file (`x.vert`) is HLSL when its text is (`SV_...`, `cbuffer`,
  `register(`; or `float4` and no `vec4`, `gl_...`) and it has no `#version`,
  a `.h` / `.inc` what the
  file including it is. Functions in a stage file are named `<file>::<fn>`
  (every stage has a `main`); functions in shared include files keep their
  name.
- Calls resolve against the file and everything it transitively includes;
  overloads are picked by argument count. Built-ins are dropped unless
  `--externals all`; type constructors are never calls.
- HLSL entry points: a stage file's `main`, `[numthreads]`, `[shader("...")]`,
  a function returning `SV_Target`, `#pragma vertex / fragment / kernel <name>`.
- An engine's virtual include paths (`/Engine/...`, `Packages/...`) are
  followed when `shader_paths` names their folder; otherwise the build counts
  them. An `#include` of a file outside the shader folders is not read.
- Grammar gaps, handled visibly: HLSL attributes and macros standing alone
  (`CBUFFER_START(X)`, `UNITY_BRANCH`) are blanked, since macros are not
  expanded; compute `layout(...) in;` lines are blanked
  (same length) before parsing; other parse errors are recovered by
  tree-sitter and reported with their lines on every run; a regex cross-check
  reports any function the parser missed.
- The stage comes from the extension: `.vert`, `.frag`, ..., OpenGL's `.vs`,
  `.fs`, `.gs`, `.tcs`, `.tes`, `.vsh`, `.fsh`, and `x.frag.glsl`, `x.ps.hlsl`. `.h` and
  `.inc` files are read only when a shader includes them, since next to C++
  code they are C++.
- A literal maps to the shader file named like it, without `.spv`
  (`.../mesh.frag.spv` -> `mesh.frag`, the glslc / CMake convention), or, for
  want of one, to `mesh.frag.glsl` / `mesh.frag.hlsl`. When
  several shaders have that name, these decide, in this order: the path ending
  most like the literal (`pbr/cube.vert`), the folder nearest to the C++ file
  the literal stands in, GLSL before an HLSL copy named the same. Still several: the build names them and links none. A compiled name
  without a match is reported too; a source file name is not, since `"x.fs"`
  need not be a shader.

## Registry dispatch (`dispatch.py`)

A `[[dispatch]]` rule names a registrar and its dispatchers; every lambda
whose `registered_by` is the registrar gets a `dispatches` edge from each
dispatcher, or only from the dispatchers whose tag appears in its
`registered_with` (`untagged` covers registrations relying on a default).
Rules naming nothing in the graph are warnings, not errors.

## Change tracking (`changes.py`)

Every function and lambda gets `body_hash` (its source lines without
comments, blank lines and trailing whitespace, so moving it or editing its
comments changes nothing; `meta.hash_scheme` marks this, and a previous graph
hashed another way only has its added / removed functions and calls compared). A build compares the new
graph with the previous `graph.json`: added, removed, modified (body or
callees changed, with the callees gained / lost). Lambda ids hold a line
number, so lambdas are matched by parent, label (line numbers taken out) and
rank instead; otherwise one inserted line would turn every lambda below it
into "removed + added". The record goes to `graph.meta["changes"]`; a build
with no change keeps the previous record, so highlights last until the
code changes again; a kept `--changes-since` record is recomputed with its
ref (stored as `ref`, with `made_at` and `version`), so it follows the work
tree and the running version, and is kept marked `stale` when git can no
longer answer. `changes_since = "<ref>"` (or `--since` on the query) maps
`git diff -U0 <ref>` hunks onto function line ranges instead: inserted lines
covering a whole function make it "added", other overlaps "modified" (a
hunk changing only comments or blank lines counts for nothing), and a removed
line that starts a definition whose name the graph no longer has is
"removed". An indented definition (a method in a class body) must hold its
whole parameter list on the line, and is named after the class enclosing it in
the file as it was at `<ref>`. In both modes, a function removed and one
added with the same bare name in another class or file, that name removed
once and added once, is one move: the added item gets `moved_from` and
`same_body` (true / false when both body hashes are known, else unknown:
shown as "likely moved"), and the removed item is dropped. The line saying
what a record is (`explain()`) comes from its kind when shown, not from text
stored in it. Shown as `changes.md` (by folder, linked), a `#changed` tag and a
callout on the notes, a badge in the viewer, and the `changes` query with the
unchanged callers of what changed.

## Modules (`modules.py`)

A module is a folder with a leading source root (`src`, `include`, ...)
taken out, cut to `module_depth` levels (default 2), so a class's header and
source land in one module; files right in a source root or the project root
are `(root)`. A module with more than 60 functions whose own
folder holds at most 8 file names is split by file name (`vulkan` ->
`vulkan/VulkanContext`, `vulkan/RenderSettings`; the `modules` query shows
them as `vulkan/VulkanContext.*` so they are not taken for folders); folders
of many small files, like shaders, stay whole. The viewer gets modules as extra nodes:
module -> module `M` (count), module -> member `n` and module -> function
called from outside `e` (side panel only). Dependencies count `calls`, `dispatches` and
`loads_shader` edges between modules; shader loads are also counted apart
(`Module.loads` / `loaded_by`), so notes and the `modules` query say "calls"
and "shader loads" separately. "Called from other modules" counts the
functions they reach (a module's interface). The `modules` query ends with
the pairs of modules calling each other, heavier direction first. `overview/Modules.canvas` puts
callers left of callees: a depth-first walk from the entry points' modules
drops the edges that close a cycle, then each module goes one column right of
its rightmost caller. When a change record exists, modules holding changed
functions (removed ones by their old file) are red on the board, tagged
`changed`, and say how many changed in their note, the index and `modules`.

## Formulas (`math_tags.py`)

`@math[slug] Title:` starts a definition; indented comment lines after it are
the LaTeX (or the text after the colon); `@math-var sym: meaning` lines form
a symbol table (`vars`), and `@math-var sym = codeName: meaning` also records
the name in the code (`var_code`; only when the right side is an identifier,
member path or call, so `a = b + c` stays a symbol). Function notes repeat the
LaTeX and symbols in a folded callout; the viewer shows the LaTeX as text
(no TeX renderer is bundled, to keep the page small and offline); `@math-ref[slug]` marks a use. A tag attaches to the function
starting on the first code line after its comment, else to the innermost
function containing it. Duplicate slugs are errors (exit code 5, vault still
written); unattached tags and unknown refs are warnings.

## Vault (`vault_writer.py`)

- Note file names are unique across the vault (Obsidian links by file name):
  `Class.method`, a parameter suffix for overloads, `parent.label` for
  lambdas, capped at 80 characters per path segment with a hash.
- A note is rewritten only if its text changed, and only if it carries
  `code_tograph: generated`. Text after `<!-- code_tograph:user -->` is
  carried over, following the node id if the note is renamed. A removed
  function's note with user text moves to `_orphaned/`, and so does any
  other file found where a note is to be written. A UTF-8 BOM is accepted.
  Files are written to a temporary file and then moved into place.
- `.obsidian/graph.json` (arrows on, colour groups, externals hidden) is
  written once, only if missing.

## Diagrams (`diagrams.py`)

- Mermaid in notes: function / lambda notes get a left-to-right flowchart of
  their callees (numbers match the "Calls (in order)" list, `loads` edges to
  shaders dashed); class notes draw calls between the class's own methods (a
  method's lambdas count as the method) and list the classes they call into;
  shader hub notes draw loaders, includes and the file's functions. Boxes use
  Obsidian's `internal-link` class, so their text is the note name. Style
  classes are prefixed `cg_` because `root` etc. are Mermaid's own SVG
  classes.
- Trivial = a defined function with no outgoing calls / shader loads /
  formulas and a body of at most 5 lines. Hidden unless `--show-trivial`.
  At most 25 boxes per diagram, then "+N more".
- JSON Canvas boards in `overview/` use text nodes holding `[[links]]`, laid
  out as a left-to-right tree. `.code_tograph/canvas.json` keeps the hash of
  what was last written; a board whose content differs from it was edited
  by the user and is not overwritten.

## Viewer (`html_view.py`, `viewer.html`)

One self-contained HTML file: the template plus the graph as compact JSON
(`nodes` rows, per-node `R` / `L` adjacency with the note's call numbers;
`<` escaped as a JSON unicode escape so names cannot end the data block). The page draws
an SVG tree around one function (callees right, callers left), laid out only
when the view changes (select, expand, filter): no force simulation, no
animation loop, no CDN. At most 30 children per box ("+N more") and 600
boxes per view. Every focus is a browser history entry (`pushState`, URL hash
= note path), so back / forward and links into the page (including a changed
hash while it is open) all navigate. Inferred `dispatches` edges are drawn in
their own colour with a tooltip and a legend.

Changes: `DOWN` / `UP` (computed once) are the boxes with a change somewhere
to their right / left. Such a box opens by itself (up to 6 levels, not for
modules) and then shows only the branches that lead to a change, the others
folded into "+N more"; a closed one gets a red `+`. "Changes: on/off" empties
the change sets, so nothing is red and nothing opens by itself; the choice is
stored per change record (base + changed ids), so a new record is shown again.
When a view is too big to fit readably the zoom stays at 0.8 or more, uses
the width, and centres vertically on the function in focus.

## Principles

- One call number everywhere: a caller's calls are numbered once (the
  `order` in the graph) and the CLI, the note lists, the Mermaid edges and
  the viewer all show that number. Filters (externals, getters) never
  renumber; they say how many calls they hid.
- One display name everywhere (`names.py`): qualified name, then the
  parameter list for overloads, then `const` / `&` / `&&` when only those
  differ.
- Compiler-resolved and inferred edges are kept apart: `dispatches` edges
  from `[[dispatch]]` rules are always labelled "via registry, inferred".

## Freshness (`freshness.py`)

The graph stores size, mtime and content hash of every input under the
project root: translation units, the project headers they include (from the
TU cache's dependency lists), shader files, `compile_commands.json`.
`status` re-hashes only files whose size or mtime differ, and reports new
shader files in the shader dirs. Edits anywhere else (build scripts, docs,
settings) do not make the graph stale.

## Settings (`config.py`)

`.code_tograph.toml` is committed and read by whatever version each person
has installed, so unknown keys (also inside `[[dispatch]]`) are warnings and
are ignored; `requires = ">=x.y.z"` turns a too-old version into an error
that says how to update. Settings errors print `code_tograph: ...` and exit
2 in every command (build, query, serve).

## Queries (`query.py`)

Text output kept short for Claude. Exit codes are shared by all commands:
0 answered, 1 answered but empty (no matches / callers / callees / path /
formulas), 2 could not answer (unknown or ambiguous name, no graph, bad
settings). `path`, `flow` and `impact` follow `calls`, `defines_lambda` and
`dispatches`; `path` labels a `defines_lambda` hop "defines lambda" (created
there, not run there) and then also lists the chains over `calls` and
`dispatches` only. `impact` of a registrar / dispatcher also lists the
lambdas registered through it / run by it. `callers` of a shader, or of
its stage's `main`, lists the `loads_shader` and `includes` edges into it.
`flow` hides trivial callees (the diagrams' getter rule) unless `--getters`,
shortens more than 3 sites to `L1, L2, … (+N)`, and says what it hid.
`callees` adds a line on what the graph does not record (library calls
outside the build's `externals` setting, kept in `graph.json`, and calls
through std::function / function pointers) when the answer is empty or
only inferred.

## Setup (`init_cmd.py`) and analysis (`analysis.py`)

`code-tograph init` reads every `CMakeCache.txt` under the project (generator,
`CMAKE_EXPORT_COMPILE_COMMANDS`), marks the Ninja / Makefiles ones usable and
suggests settings. Entry points are `main`, shader stage `main`s and
`entry_points` from the settings; other defined functions nothing calls are
"never called", split into called implicitly (operators, constructors,
destructors, functions a library's macro made) and possibly unused.

## Known limits

Calls through `std::function` and function pointers (other than `PFN_vk*`)
are not resolved, so the static graph shows where a lambda is registered,
not when it runs, unless a `[[dispatch]]` rule adds the inferred edges. Virtual calls point at the declared method. Macro calls are
attributed to the expansion site. Shader resolution has no type inference.

A runtime trace (scoped markers recording the real per-frame call order,
merged as numbered edges) is a possible next step for what the static graph
cannot show.
