# code_tograph

**See how your C++ / GLSL / HLSL code calls itself: who calls what, in what order,
which folder depends on which, and what changed.**

code_tograph reads your project through the compiler (libclang over
`compile_commands.json`) and turns it into an interactive viewer, an
[Obsidian](https://obsidian.md) vault, and answers Claude Code can query.

![The viewer, opened on the changes since a git ref](https://raw.githubusercontent.com/Gavin-Dementia/code_tograph/main/docs/images/viewer-changes.png)

<sub>The viewer on a Vulkan renderer: the paths from `main` to everything that
changed since a commit open by themselves, changed functions are red, and a
function moved to another class is shown as *moved*.</sub>

## What you get

| | |
|---|---|
| **Call flow of any function**<br>What it calls, numbered in the order the calls run (right), and who calls it (left). Click `+` to open a level, double-click to follow a call. | ![Call flow of one function](https://raw.githubusercontent.com/Gavin-Dementia/code_tograph/main/docs/images/viewer-function.png) |
| **Which folder calls which**<br>Folders as boxes with call counts; `↻` marks folders that call each other. The side panel lists a folder's interface: what other folders call in it. | ![Module view](https://raw.githubusercontent.com/Gavin-Dementia/code_tograph/main/docs/images/viewer-modules.png) |

- **What changed**: since the last build or a git ref: functions added,
  modified, removed or *moved*, and the code that calls them.
- **One note per function** in Obsidian, with its calls in order, its callers
  and a flowchart; your own notes in them survive regeneration.
- **Shaders and formulas**: which C++ loads each shader, and `// @math`
  comments turned into LaTeX linked to the code that implements them.

Calls are resolved by the compiler, not by matching names: overloads,
templates, chained calls and same-named methods in different classes land on
the right function.

## Ask Claude

With the Claude Code plugin, ask in plain words; Claude runs the query and
answers from the graph:

```text
> who calls VulkanPipeline::create?

VulkanPipeline::create  src/vulkan/pipeline/VulkanPipeline.cpp:10
  <- VulkanContext::initCore  src/vulkan/VulkanContext.cpp L191, L205, L222
  <- VulkanContext::resizeSceneTarget  src/vulkan/VulkanContext.cpp L309, L316, L324

> what changed on this branch?

6 added (2 moved), 3 modified in 3 folders since 1474aef~1 (9bbd46a)
include/vulkan/  (2)
  VulkanContext.h
    + VulkanContext::rtShadowsActive  L268  (likely moved from FrameRenderer::rtShadowsActive)
    + VulkanContext::rtGiActive  L274  (likely moved from FrameRenderer::rtGiActive)
...
```

## Quick start

Needs [uv](https://docs.astral.sh/uv/getting-started/installation/) and a
CMake build directory with `compile_commands.json` (Ninja or Makefiles). On
Linux and macOS, clang or gcc must be installed too.

```
/plugin install code-tograph --marketplace Gavin-Dementia/code_tograph
/code-tograph init       # finds your build directory, suggests settings
/code-tograph build      # writes the vault and the viewer
```

Then open `code_tograph.html` in the vault, or just ask Claude.
Without Claude:

```
uvx --from code-tograph code-tograph --build-dir build --vault ../my-vault --shaders shaders
```

## code_tograph or graphify?

| Question | Use |
|---|---|
| who calls X, what X calls, path A → B, what a change affects, what changed | **code_tograph** |
| what the project does, its design, docs, non-C++ code | **graphify** |

code_tograph answers *where* and *who*, exactly, from the compiler; graphify
answers *what* and *why*. More in [Setup](https://github.com/Gavin-Dementia/code_tograph/blob/main/docs/setup.md#code_tograph-and-graphify).

## Documentation

| Guide | Read it for |
|---|---|
| [Setup](https://github.com/Gavin-Dementia/code_tograph/blob/main/docs/setup.md) | install, update, project settings (`.code_tograph.toml`), CMake hook, use without Claude |
| [The viewer](https://github.com/Gavin-Dementia/code_tograph/blob/main/docs/viewer.md) | everything the interactive page does: views, keys, colours |
| [Queries](https://github.com/Gavin-Dementia/code_tograph/blob/main/docs/queries.md) | every `code-tograph-query` command, naming functions, exit codes |
| [Change tracking](https://github.com/Gavin-Dementia/code_tograph/blob/main/docs/changes.md) | changes since the last build or a git ref, moved functions, what counts as a change |
| [Modules](https://github.com/Gavin-Dementia/code_tograph/blob/main/docs/modules.md) | how folders become modules, reading the `modules` output, cycles |
| [The vault](https://github.com/Gavin-Dementia/code_tograph/blob/main/docs/vault.md) | the Obsidian notes, flowcharts and canvases, keeping your own notes |
| [Formulas](https://github.com/Gavin-Dementia/code_tograph/blob/main/docs/formulas.md) | `@math` comments: syntax and where formulas show up |
| [Known limits](https://github.com/Gavin-Dementia/code_tograph/blob/main/docs/limits.md) | what static analysis cannot see, and workarounds |
| [Design notes](https://github.com/Gavin-Dementia/code_tograph/blob/main/docs/design.md) | how it works inside, for contributors |

## License

MIT
