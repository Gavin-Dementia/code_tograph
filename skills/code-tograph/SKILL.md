---
name: code-tograph
description: Compiler-resolved call graph of a C++/GLSL project, kept as an Obsidian vault (function notes with call arrows, shader notes, formula notes). Use for /code-tograph, and for questions about who calls a function, what it calls and in what order, call paths between functions, what a change can affect, which C++ code loads a shader, or which code implements a formula - in a project with a .code_tograph.toml or a code_tograph vault. Also drafts `@math` formula tags for a source file.
---

# code_tograph

The graph comes from libclang over the project's `compile_commands.json`
(and tree-sitter for GLSL), so calls are resolved by the compiler: chained
calls, overloads, templates and lambdas included. Prefer it over grep for
call-structure questions.

## Running it

Both commands come from the `code-tograph` Python package, run through
`uvx` with a pinned version (nothing to install by hand):

```
uvx --from code-tograph==0.1.0 code-tograph ...         # build the graph + vault
uvx --from code-tograph==0.1.0 code-tograph-query ...   # query it
```

Below, `CG` means `uvx --from code-tograph==0.1.0 code-tograph` and `CGQ`
means `uvx --from code-tograph==0.1.0 code-tograph-query`.

If `uvx` is not found, tell the user code_tograph needs `uv`
(https://docs.astral.sh/uv/getting-started/installation/) and stop; do not
install it yourself. The first run downloads the package and libclang
(a few tens of MB); later runs are cached.

## Settings

`.code_tograph.toml` at the target project's root; both commands find it
from the current directory:

```toml
build_dir = "build"          # directory with compile_commands.json
vault     = "../my-vault"    # Obsidian vault to write (created if missing)
glsl      = ["shaders"]      # optional: GLSL source dirs
# only = ["src/render"]      # optional: restrict to sub-trees
```

If it is missing, ask for the build dir and the vault location, then show
the file and write it only after the user agrees (it is a new file in their
project). The target must be configured with `CMAKE_EXPORT_COMPILE_COMMANDS`
on and a Ninja or Makefiles generator; Visual Studio and Xcode generators do
not write `compile_commands.json`.

## Commands

| User says | Run |
|---|---|
| `/code-tograph build` | `CG` (in the target project) |
| `/code-tograph callers <fn>` | `CGQ callers "<fn>"` |
| `/code-tograph callees <fn>` | `CGQ callees "<fn>"` |
| `/code-tograph path <a> <b>` | `CGQ path "<a>" "<b>"` |
| `/code-tograph flow <fn> [depth]` | `CGQ flow "<fn>" --depth <depth> --no-external` |
| `/code-tograph impact <fn>` | `CGQ impact "<fn>"` |
| `/code-tograph find <text>` | `CGQ find "<text>"` |
| `/code-tograph math list` | `CGQ math` |
| `/code-tograph math draft <file>` | see "Drafting formula tags" |

Names can be `Class::method`, `Class.method` (the note name), a bare name if
unique, `Class.method(int)` for one overload, `Parent::fn/addPass(Name)` for
a lambda, or `file.frag::main` for a shader stage's function. An ambiguous
name prints the candidates (exit code 2): pick one and rerun, or ask which
was meant.

Answer from the command output (it is short on purpose; don't read
`graph.json` directly). Cite call sites as `file:line`. Mention the known
limits when they matter: calls through `std::function` / function pointers
are not resolved (lambdas show where they are *registered*, not when they
run; `PFN_vk*` pointers are the exception), virtual calls point at the
declared method, macro calls are attributed to the expansion site.

## Freshness (before answering any query)

Run `CGQ status`. If it says `stale`, say so in one line and offer
`/code-tograph build` (only changed translation units are re-parsed). Answer
from the stale graph only if the user agrees. A build runs parse workers on
half the CPU cores at below-normal priority; mention that it briefly loads
the machine.

## Build output

`CG` prints one summary line (`N functions, ... TUs parsed / cached, notes:
written / unchanged ...`) and exits 0. Other exit codes: 2 bad settings or
no `compile_commands.json`, 3 nothing could be parsed, 4 vault not
writable, 5 vault written but `@math` tags have errors. Report errors and
per-file parse errors as printed; do not retry blindly.

## Drafting formula tags (`/code-tograph math draft <file>`)

Tags are comments in the user's own source: propose, never write without
approval.

1. Read the file, and run `CGQ math` to see existing slugs (slugs must be
   unique across the project).
2. For each function that implements a known formula, draft:

   ```
   // @math[<slug>] <Title>:
   //   <LaTeX, one or more indented lines>
   // @math-var <symbol>: <meaning> (<parameter or variable in the code>)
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
