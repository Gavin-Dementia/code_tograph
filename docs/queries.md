# Queries

[← README](../README.md) · [Setup](setup.md) · [Viewer](viewer.md) · **Queries** ·
[Changes](changes.md) · [Modules](modules.md) · [Vault](vault.md) ·
[Formulas](formulas.md) · [Limits](limits.md)

`code-tograph-query <command>` answers from the vault's `graph.json`. It is
what the Claude skill runs (each query takes well under a second), and you can
run it yourself:

```
code-tograph-query --graph ../my-vault callers Renderer::drawFrame
```

With a `.code_tograph.toml` in the project, `--graph` is not needed.

## Commands

| Command | Answers |
|---|---|
| `overview` | entry points, most-called functions, coordinators, classes, shaders |
| `modules` | each module (folder) with its size, what it calls into and what calls it, shader loads apart, and the modules calling each other (`--entry` adds the functions other modules call); see [modules](modules.md) |
| `changes [--since <ref>]` | functions added / modified / removed / moved since the previous build (or a git ref, against the work tree), by folder, and the unchanged functions calling them; see [change tracking](changes.md) |
| `callers <fn>` / `callees <fn>` | who calls it / what it calls in order, with call sites; `callers` of a shader (`mesh.frag`, `shaders/mesh.frag`, `mesh.frag.spv`, `mesh.frag::main`, or an HLSL entry point) lists the C++ that loads it and the shaders that include it |
| `members <Class>` | a class's methods with caller counts |
| `path <a> <b>` | shortest call chains from a to b; a hop marked `defines lambda` is where a lambda is created, not run, and the chains it actually runs through follow (`--calls-only` for just those) |
| `flow <fn> --depth N` | ordered callee tree; getters are hidden like in the notes (`--getters` lists them), `--no-external` hides library calls, and a line says what was hidden |
| `impact <fn>` | transitive callers: what a change can affect (plus, for a `[[dispatch]]` registrar / dispatcher, the callables registered through it / run by it) |
| `unused` | never-called functions: possibly unused vs called implicitly (operators, constructors, functions a library's macro made) |
| `find <text>` | functions, classes and shaders whose name contains the text |
| `math` | formulas and the functions implementing / using them; see [formulas](formulas.md) |
| `status` | have the C++ / shader sources the graph was built from changed? (other edits do not count) Also which files did not parse, and how many calls have no target |

`--help` after any command lists its options (`--limit`, `--top`, `--depth`, ...).

## Examples

```text
$ code-tograph-query callers VulkanPipeline::create
VulkanPipeline::create  src/vulkan/pipeline/VulkanPipeline.cpp:10
  <- VulkanContext::initCore  src/vulkan/VulkanContext.cpp L191, L205, L222
  <- VulkanContext::resizeSceneTarget  src/vulkan/VulkanContext.cpp L309, L316, L324

$ code-tograph-query flow FrameRenderer::drawFrame --depth 1 --no-external
FrameRenderer::drawFrame  src/vulkan/frame/FrameRenderer.cpp:1170
  5. FrameRenderer::recreateSwapchainResources  L1196, L1244
  6. DebugPanels::takeResizeRequest  L1209
  7. VulkanContext::resizeSceneTarget  L1211
  ...
  24. FrameRenderer::recordUIPass  L1303
  (8 getter calls (--getters), 10 external calls not shown; numbers keep the call order)

$ code-tograph-query path main FrameRenderer::recordRayTracingPass
main -> Application::run (L6) -> Application::mainLoop (L21) -> FrameRenderer::drawFrame (L204) -> FrameRenderer::recordRayTracingPass (L1283)

$ code-tograph-query impact RenderSettings::lightDirection
RenderSettings::lightDirection: 26 transitive callers
  distance 1 (5):
    DebugPanels::draw
    FrameRenderer::init / addPass(GeometryPass)
    ...
```

## Naming functions

| Write | For |
|---|---|
| `Class::method` or `Class.method` | a method (`::` and `.` both work) |
| `Class.method(int)` | one overload |
| `Class::get() const` | the const one of an accessor pair |
| `Class::fn/addPass(Name)` | a lambda, by where it is registered |
| `mesh.frag::main` | a shader stage's `main` |

An ambiguous name is not guessed: the query lists the candidates and exits 2.

## Call numbers

Call numbers are the same everywhere (CLI, notes, viewer); filtering never
renumbers, it says how many calls it hid. Calls are numbered in evaluation
order (arguments before the call that receives them), so line numbers in a
list are not always increasing: a call spread over several lines comes after
the calls in its arguments. A call site in another file than the function
(a default argument declared in a header) is written `path:line` instead of
`L<line>`.

## Incomplete graphs

A C++ file that did not parse cleanly (often a missing header) may lack calls.
Every answer about calls then ends with a line like

```text
warning: incomplete graph: 2 of 40 C++ files had parse errors, so calls may be missing (`status` lists them)
```

and "no callers in the project" becomes "no callers found". Fix the errors
`status` shows and build again.

Some calls have no target even in code that parses: in a template, what
`t.draw()` calls depends on the type. `callers Renderer::draw` lists such calls
using the same name, without claiming they reach it:

```text
  ? maybe also at src/scene/visit.h:42  [same name, target not resolved]
```

## Exit codes

The same for every command:

| Code | Meaning |
|---|---|
| 0 | answered |
| 1 | answered, but empty (no matches, no callers / callees, no path, no formulas, no changes) |
| 2 | could not answer (unknown or ambiguous name, no graph, bad settings) |
