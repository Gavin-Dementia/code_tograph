# Design

```
compile_commands.json ─> cpp_extract (libclang) ──┐
shader dirs ───────────> glsl_extract (tree-sitter)┼─> Graph ─> math_tags ─> graph.json ─> vault_writer ─> Obsidian vault
                                                   │                             └─> query (Claude skill)
```

Extractors never write notes and the writer never parses code: the graph
(`code_tograph/model.py`, written as `graph.json`) is the only thing between
them, so each side is tested on its own.

## Graph

Nodes have an `id`, a `kind` and fields; edges are `(from, relation, to)`
with call-site lines.

| kind | id | notes |
|---|---|---|
| `function` | libclang USR (C++), `glsl:<file>#<name>(<param types>)` | `qualified`, `signature`, `params`, `file`, `line`, `end_line`, `lang`, `class` / `shader` |
| `lambda` | `<parent id>#lambda@<line>` | `parent`, `label` |
| `class` | USR | `methods` |
| `shader` | `shader:<path>` | `stage` (from the extension), `includes` |
| `formula` | `math:<slug>` | `latex`, `title`, `vars`, `defined_at` |
| `external` | USR, or `glsl-builtin:<name>` | `origin` (`vulkan`, `glsl`, ...) |

| relation | from -> to |
|---|---|
| `calls` | function/lambda -> function/lambda/external; `sites`, `order` |
| `defines_lambda` | function -> lambda |
| `member_of` | function -> class |
| `includes` | shader -> shader |
| `loads_shader` | function -> shader; `spv` literal |
| `implements` / `uses_formula` | function -> formula |

`file` is relative to the project root. `order` ranks a caller's calls by
evaluation position (end of the call expression, so `a.f(b())` gives
`a, b, f`). The same function seen from many translation units is merged;
a definition wins over a declaration. `graph.json` also records the
project's git commit (`-dirty` if modified) so queries can say whether the
graph is stale.

## C++ (`cpp_extract.py`)

- Commands come from `compile_commands.json` (`arguments` or `command`,
  tokenized with Windows rules on Windows). Output-only flags are dropped;
  `cl.exe` / `clang-cl` commands are parsed with `--driver-mode=cl`.
- Only cursors in files under the project root and outside excluded dirs
  (`third_party`, `out`, `build` by default) become nodes.
- `CALL_EXPR` -> `cursor.referenced`: chained calls give one edge per link;
  template specializations are mapped back to their template; implicit
  special members (compiler-generated constructors, `operator=`) are
  skipped; a call through a closure links to the lambda node; a call through
  a field/variable typed `PFN_vkX` links to external `vkX`.
- Lambdas passed to a call are labelled `<callee>(<first string literal>)`.
- String literals ending in `.spv` become `loads_shader` placeholders,
  resolved by the GLSL step.
- One process per translation unit, half the cores by default, below-normal
  priority. Results are cached per TU, keyed on the command, the mtimes of
  the TU and every header it includes, and a hash of the extractor's source.
- The PyPI libclang wheel is clang 18; MSVC STL headers from VS 2026 refuse
  clangs older than 22 (`STL1000`) and use `__builtin_verbose_trap`. For
  `cl` commands the tool adds `-D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH`
  and a macro for `__builtin_verbose_trap` (`MSVC_COMPAT_ARGS`).

## GLSL (`glsl_extract.py`)

- tree-sitter-glsl. Functions in a stage file are named `<file>::<fn>`
  (every stage has a `main`); functions in shared include files keep their
  name.
- Calls resolve against the file and everything it transitively includes;
  overloads are picked by argument count. Built-ins are dropped unless
  `--externals all`; type constructors are never calls.
- Grammar gaps, handled visibly: compute `layout(...) in;` lines are blanked
  (same length) before parsing; other parse errors are recovered by
  tree-sitter and reported with their lines on every run; a regex cross-check
  reports any function the parser missed.
- `.spv` literals map to the shader file named like the literal without
  `.spv` (`.../mesh.frag.spv` -> `mesh.frag`, the glslc / CMake convention).
  Unmatched literals are reported.

## Formulas (`math_tags.py`)

`@math[slug] Title:` starts a definition; indented comment lines after it are
the LaTeX (or the text after the colon); `@math-var sym: meaning` lines form
a symbol table; `@math-ref[slug]` marks a use. A tag attaches to the function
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
  function's note with user text moves to `_orphaned/`.
- `.obsidian/graph.json` (arrows on, colour groups, externals hidden) is
  written once, only if missing.

## Known limits

Calls through `std::function` and function pointers (other than `PFN_vk*`)
are not resolved, so the static graph shows where a lambda is registered,
not when it runs. Virtual calls point at the declared method. Macro calls are
attributed to the expansion site. GLSL resolution has no type inference.

A runtime trace (scoped markers recording the real per-frame call order,
merged as numbered edges) is a possible next step for what the static graph
cannot show.
