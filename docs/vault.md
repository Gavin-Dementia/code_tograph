# The vault

[← README](../README.md) · [Setup](setup.md) · [Viewer](viewer.md) · [Queries](queries.md) ·
[Changes](changes.md) · [Modules](modules.md) · **Vault** ·
[Formulas](formulas.md) · [Limits](limits.md)

The build writes an [Obsidian](https://obsidian.md) vault: plain Markdown
notes, one per function, class, shader, formula and module, linked by calls.
Open the folder as a vault in Obsidian, or read the notes in any editor.

## Layout

```
code/cpp/<Class>/<Class>.<method>.md     functions, grouped by class
code/cpp/_free/<function>.md
code/glsl/ or code/hlsl/<shader file>/... shader hub note + its functions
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

## A function note

```markdown
# Renderer::init

`void Renderer::init(Context &)`

[open in VS Code](vscode://file/...) · `src/renderer.cpp` L21-88 · module [[render (module)|render]] · class [[Renderer]]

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

- **Lambdas are their own notes**, labelled by where they are registered
  (`Renderer.init.addPass(ShadowPass)`), so a render-graph setup function
  reads as a list of passes instead of one blob.
- **Shader notes** list their `#include`s, their functions, and the C++ code
  that loads them, by source or compiled (`.spv`, `.cso`) file name.
- **Class notes** list the methods; **module notes** are described in
  [modules](modules.md).
- A changed function gets a `#changed` tag and a callout saying what changed
  (see [change tracking](changes.md)); a formula it implements shows as a
  `[!math]` callout (see [formulas](formulas.md)).

## Flowcharts and canvases

Every function note has a Mermaid flowchart of its calls in order; class and
shader notes have an overview diagram; `overview/` holds Obsidian Canvas
boards.

Diagrams stay readable on big functions: functions that call nothing and are
at most 5 lines long (getters, accessors) are not drawn (the note says how
many were left out, and the "Calls" list still has them; `--show-trivial`
draws them), and a diagram shows at most 25 boxes plus "+N more".

The Canvas boards are regenerated on every run until you edit one: once you
move boxes around, that board is left alone (delete it to get a fresh one).
`--no-diagrams` (or `diagrams = false`) turns all of this off.

## Your notes survive

Anything you write below the `<!-- code_tograph:user -->` marker in a
generated note is kept when the vault is regenerated. Only notes marked
`code_tograph: generated` are ever rewritten or removed. If a function
disappears but its note has your text, the note moves to `_orphaned/` instead
of being deleted. A file of yours found where a note is to be written also
moves to `_orphaned/`, unchanged, instead of being overwritten.
