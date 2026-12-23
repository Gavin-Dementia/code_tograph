---
name: code-tograph
description: "Compiler-resolved C++ and GLSL/HLSL shader call facts (code_tograph). Use for /code-tograph and, in a C++ or shader project (Vulkan, OpenGL, DirectX, Unreal) with a .code_tograph.toml, for questions with an exact answer about calls: who calls X, what X calls and in which order, call path from A to B, what a change to X affects, the frame / render-pass call flow, which folder (module) calls which and how often, which functions changed since the last build or a git ref and what calls them, which C++ code loads a shader, which code implements a formula, unused functions. Prefer it over graphify and the Graphify connector for these, even when graphify-out/ exists (it reads the local, unpushed code through the compiler). Not for what a project or subsystem is about, its design or concepts, docs, papers or non-C++ code: leave those to graphify. Also sets a project up (code-tograph init) and drafts @math formula tags."
---

# code_tograph

The graph comes from libclang over the project's `compile_commands.json`
(and tree-sitter for GLSL and HLSL), so C++ calls are resolved by the
compiler: chained calls, overloads, templates and lambdas included. Shader
calls are matched by name and argument count. Prefer it over grep for
call-structure questions.

## What it answers, and what it leaves to graphify

code_tograph answers *where* and *who*, with facts that can be checked;
graphify (skill or connector) answers *what* and *why*, by reading and
summarising. Split by the question, not by the words in it:

| Question | Use |
|---|---|
| who calls X / what X calls, in order / path A -> B / what a change to X affects | code_tograph |
| which folder calls which, how often; a module's interface | code_tograph (`modules`) |
| what changed (since the last build, a branch, a ref) and what calls it | code_tograph (`changes`) |
| which C++ loads a shader; which code implements a formula | code_tograph |
| what this project / subsystem does, its design, concepts, why it is built so | graphify |
| docs, papers, notes, non-C++ code, cross-language concepts | graphify |

For "explain the architecture", let graphify explain; add `CGQ modules`
only when exact folder-to-folder dependencies help. Do not use code_tograph
output to guess at purpose or design beyond what the calls show. If the
project's CLAUDE.md sets its own split, follow it.

## Running it

Both commands come from the `code-tograph` Python package, run through
`uvx` with a pinned version (nothing to install by hand):

```
uvx --from code-tograph==0.3.5 code-tograph ...         # build the graph + vault
uvx --from code-tograph==0.3.5 code-tograph-query ...   # query it
```

Below, `CG` means `uvx --from code-tograph==0.3.5 code-tograph` and `CGQ`
means `uvx --from code-tograph==0.3.5 code-tograph-query`.

If `uvx` is not found, tell the user code_tograph needs `uv`
(https://docs.astral.sh/uv/getting-started/installation/) and stop; do not
install it yourself. If a command says the settings need a newer
code_tograph (or warns about unknown keys), tell the user to run
`/plugin marketplace update code-tograph` and then `/plugin update
code-tograph` (`/plugin update` alone does not fetch new releases). The first run downloads the package and libclang
(a few tens of MB); later runs are cached.

## Settings

`.code_tograph.toml` at the target project's root; both commands find it
from the current directory:

```toml
build_dir = "build"          # directory with compile_commands.json
vault     = "../my-vault"    # Obsidian vault to write (created if missing)
shaders   = ["shaders"]      # optional: GLSL / HLSL source dirs (older files say glsl)
# only = ["src/render"]      # optional: restrict to sub-trees
```

If it is missing, run `CG init` in the project: it lists the CMake build
directories, says which can produce `compile_commands.json` (Ninja /
Makefiles yes; Visual Studio / Xcode generators no), explains how to turn it
on, and prints suggested settings. Show those to the user; create the file
(`CG init --write`, never overwrites) only after they agree, since it is a
new file in their project. Do not reconfigure their build without asking.
In an Unreal project `CG init` explains how to get Unreal's list of compile
commands, and sets the shader folders itself; no CMake is involved.

If the project also has `graphify-out/` (or the user uses graphify) and its
`CLAUDE.md` does not already split the two, offer to add this paragraph to
the project's `CLAUDE.md`; write it only after the user agrees:

```
## Code questions: code_tograph vs graphify

- code_tograph (`/code-tograph`, compiler-resolved, local code): who calls X,
  what X calls and in which order, call path A -> B, what a change to X
  affects, which folder calls which (`modules`), what changed since the last
  build or a git ref (`changes`), which C++ loads a shader, which code
  implements a formula, unused functions.
- graphify: what the project or a subsystem does, its design and concepts,
  docs and notes.
```

Optional keys: `entry_points = ["Engine::tick"]` (roots besides `main` and
shader stages, for `overview` / `unused`), `requires = ">=x.y.z"` (minimum
code_tograph version, useful once the file uses newer keys), and `[[dispatch]]` rules for
callables registered now and run later (render-graph passes, event
handlers), which the compiler cannot see:

```toml
[[dispatch]]
registrar  = "FrameGraph::addPass"
dispatcher = ["FrameGraph::execute"]
```

Each lambda passed to the registrar then gets an inferred "may run" edge
from each dispatcher, shown as `[via registry, inferred]`. When several
dispatchers each run only some registrations, selected by an enum value in
the registration call (a pass stage, an event type), map dispatcher to tag:
`[dispatch.dispatcher]` with `"FrameGraph::executeGraphics" =
"PassStage::Graphics"` lines, plus `untagged = "PassStage::Graphics"` for
registrations that rely on a default. Read the dispatcher's code to find the
tag before suggesting such a rule. Suggest a rule
when a flow dead-ends at a function that runs stored callables; say these
edges are inferred, not compiler-resolved.

## Commands

| User says | Run |
|---|---|
| `/code-tograph build` | `CG` (in the target project) |
| `/code-tograph init` | `CG init` (then `CG init --write` once the user agrees) |
| `/code-tograph overview`, "where does the call flow start", "the main loop's calls" | `CGQ overview` |
| `/code-tograph modules`, "which folder calls which", "what does module X expose" | `CGQ modules` (`--entry` for each module's interface) |
| `/code-tograph changes [ref]`, "what changed", "what did this branch touch", "what does this change affect" | `CGQ changes` (since the previous build) or `CGQ changes --since <ref>` |
| `/code-tograph callers <fn>` | `CGQ callers "<fn>"` |
| `/code-tograph callees <fn>` | `CGQ callees "<fn>"` |
| `/code-tograph path <a> <b>` | `CGQ path "<a>" "<b>"` |
| `/code-tograph flow <fn> [depth]` | `CGQ flow "<fn>" --depth <depth> --no-external` |
| `/code-tograph impact <fn>` | `CGQ impact "<fn>"` |
| `/code-tograph find <text>` | `CGQ find "<text>"` |
| `/code-tograph members <Class>` | `CGQ members "<Class>"` |
| `/code-tograph unused` | `CGQ unused` |
| `/code-tograph math list` | `CGQ math` |
| `/code-tograph math draft <file>` | see "Drafting formula tags" |

Names can be `Class::method`, `Class.method` (the note name), a bare name if
unique, `Class.method(int)` for one overload, `Class::get() const` for the
const one of an accessor pair, `Parent::fn/addPass(Name)` for a lambda, or
`file.frag::main` for a shader stage's function. A shader file (`triangle.frag`,
`shaders/triangle.frag`, `triangle.frag.spv`) also works: for "which C++
loads this shader" run `CGQ callers "<shader>"` and read the `loaded by`
lines (`included by` for a shared .glsl or .hlsl). In Unreal, a function in a
`.usf` is loaded by its C++ shader class, and `[through FBlurCS]` marks the
C++ functions using that class. Quote names with spaces. An ambiguous
name prints the candidates (exit code 2): pick one and rerun, or ask which
was meant.

Query exit codes: 0 answered; 1 answered but empty (no matches, no callers
/ callees, no path, no formulas: report that, it is not a failure); 2 could
not answer (unknown or ambiguous name, no graph, bad settings: the message
says which).

A last line `warning: incomplete graph: ...` means some C++ files did not
parse: say so with the answer, never conclude "nothing calls it" or "unused"
from such a graph, and show the errors `CGQ status` lists. `? maybe also at`
lines are calls with the same name whose target is not resolved (templates):
read those places before saying who calls it.

Answer from the command output (it is short on purpose; don't read
`graph.json` directly). Cite call sites as `file:line`; a site already
written `path:line` is in another file than the function (e.g. a default
argument in a header). In `flow` output a gap in the numbering means hidden
getters or external calls (a line says how many; rerun with `--getters` if
an accessor matters), and numbers follow evaluation order, so their lines
need not increase; long site lists are shortened to `L1, L2, … (+N)`
(`callees` gives them all);
`~` lines are inferred registry dispatch. In `path` output a hop marked
`defines lambda` is where the lambda is created / registered, not where it
runs; use the "runs through" chains that follow it to say how it executes.
`changes` without `--since` compares with the previous build, which may be
older or newer than the user's last commit; for "what did this branch / my
edits change" use `--since <ref>` (e.g. `main`, `HEAD`). It lists functions,
not lines: read the diff for the details, and use the "calling a changed
function" list (or `impact`) to say what to re-check.
`unused` lists candidates only:
check function pointers, virtual overrides and other build targets before
calling anything dead. Mention the known limits when they matter: calls through `std::function` / function pointers
are not resolved (lambdas show where they are *registered*, not when they
run; `PFN_vk*` pointers are the exception), virtual calls point at the
declared method, macro calls are attributed to the expansion site.

## Pictures

When the user wants to *see* a flow, point them at the vault rather than
drawing one yourself. Best first: `code_tograph.html` in the vault folder
(open in a browser; offline): search a function, callees in call order on
the right, callers on the left, `+` opens a level, double-click follows a
call. If you (not the user) need to look at the viewer with a browser tool
that cannot open `file://`, run `CG serve` (127.0.0.1 only) and open the
URL it prints; stop it afterwards. Inside Obsidian: every function note has a "Flow" section (Mermaid
flowchart of its calls in order, getters left out, boxes clickable), class
and shader notes have an "Overview" diagram, and `overview/*.canvas` holds
Canvas boards (call tree from `main`, lambdas by owner, C++ -> shader
links). Give the note name to open (e.g. `FrameRenderer.drawFrame`; the
`find` command prints it). If a board was rearranged by the user it is not
regenerated; deleting it brings back a fresh one on the next build.

## Freshness (before answering any query)

Run `CGQ status`. It compares the C++ and shader sources the graph was built
from (and `compile_commands.json`) with their state at build time; edits to
other files do not count. `fresh` -> answer. `stale` lists the changed
files: if any of them could matter for the question, say so in one line and
offer `/code-tograph build` (only changed translation units are re-parsed),
answering from the stale graph only if the user agrees; if they clearly do
not (e.g. the question is about an unrelated subsystem), answer and mention
the graph predates those edits. A build runs parse workers on
half the CPU cores at below-normal priority; mention that it briefly loads
the machine.

## Build output

`CG` prints one summary line (`N functions, ... TUs parsed / cached, notes:
written / unchanged ...`) and exits 0. Other exit codes: 2 bad settings or
no `compile_commands.json`, 3 nothing could be parsed, 4 vault not
writable, 5 vault written but `@math` tags have errors, 6 vault written but more
than half of the C++ files had parse errors (fix those before using the
graph). Report errors and
parse errors as printed (each once; `--all-errors` prints more than 20); do
not retry blindly.

## Drafting formula tags (`/code-tograph math draft <file>`)

Tags are comments in the user's own source: propose, never write without
approval.

1. Read the file, and run `CGQ math` to see existing slugs (slugs must be
   unique across the project).
2. For each function that implements a known formula, draft:

   ```
   // @math[<slug>] <Title>:
   //   <LaTeX, one or more indented lines>
   // @math-var <symbol> = <variable / parameter / function in the code>: <meaning>
   ```

   Directly above the function (only blank/comment lines between). Use
   `// @math-ref[<slug>]` on a line inside a function that *uses* a formula
   defined elsewhere. Slugs: lowercase, `-` separated (`fresnel-schlick`).
3. Show all proposed tags as one diff with a one-line reason per formula
   (which lines of code correspond to which terms). Flag anything that
   deviates from the textbook form (approximations, constants folded in).
4. Only after the user accepts (or edits), apply the edits. Do not commit
   unless asked. Then offer `/code-tograph build` so the formula notes
   appear in the vault.
