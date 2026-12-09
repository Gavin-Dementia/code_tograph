# Modules

[← README](../README.md) · [Setup](setup.md) · [Viewer](viewer.md) · [Queries](queries.md) ·
[Changes](changes.md) · **Modules** · [Vault](vault.md) ·
[Formulas](formulas.md) · [Limits](limits.md)

A module is a folder: the skeleton of the code, one level above functions.
It answers "which part depends on which, and how much", and "what does this
part offer the rest" (its interface).

## Folders to modules

- The usual source roots are taken out, so a class's header and source land
  together: `src/vulkan/frame/X.cpp` and `include/vulkan/frame/X.h` are both
  module `vulkan/frame`.
- `module_depth` folder levels are kept (default 2):
  `src/vulkan/frame/deep/x.cpp` is still `vulkan/frame`.
- Files right in `src/`, `include/` or the project root are module `(root)`.
- A module with more than 60 functions whose own folder holds at most 8 file
  names is **split by file name**: `include/vulkan/VulkanContext.h` and
  `src/vulkan/VulkanContext.cpp` become `vulkan/VulkanContext`. The `modules`
  query writes these as `vulkan/VulkanContext.*`, so they are not taken for
  folders. Folders of many small files, like shaders, stay whole.

## Reading the `modules` output

```text
$ code-tograph-query modules --entry
22 modules (folders 2 levels below src/ or include/; (root) = files right in src/ or the project; X.* = files X.h / X.cpp split off a large folder); -> calls into, <- called from
core  (39 fn, 4 classes)
  -> vulkan/VulkanContext.* 10, vulkan/frame 3, vulkan/device 1
  <- vulkan/frame 19, vulkan/VulkanContext.* 11, ui 7, (root) 1
  called from outside: Camera::getProjectionMatrix 4, Camera::getViewMatrix 4, ... 13 more
shaders  (38 fn, 21 shaders)
  -> shaders/common 18
  <- loaded by vulkan/pipeline 14, vulkan/context 11, vulkan/VulkanContext.* 2
  loaded from outside: fullscreenTriangle.vert 5, culling.comp 2, ... 15 more
vulkan/pipeline  (32 fn, 8 classes)
  -> vulkan/resource 8, vulkan/buffer 4
  loads: shaders 14
  <- vulkan/context 19, vulkan/frame 11, vulkan/VulkanContext.* 8
...
cycles (modules calling each other): vulkan/raytracing -> vulkan/device 25, back 1; vulkan/frame -> core 19, back 3; ...
```

| Line | Means |
|---|---|
| `core  (39 fn, 4 classes)` | the module and what it holds (functions and lambdas, classes, shaders) |
| `-> X 10` | 10 calls into module X: pairs of (its function, a function of X); a pair called on several lines counts once |
| `<- X 19` | 19 such calls from module X into it |
| `loads: shaders 14` / `<- loaded by X 14` | C++ loading shaders, counted apart from calls |
| `called from outside: F 4` (`--entry`) | its interface: its functions other modules call, and how often |
| `loaded from outside: S 5` (`--entry`) | its shaders other modules load |
| `[3 modified]` | functions changed in it (see [change tracking](changes.md)) |
| `cycles` | pairs of modules calling each other, the heavier direction first |

Lists are cut at `--top` (default 6) and end with `... N more`.
`--depth N` regroups with another number of folder levels.

## Cycles

`vulkan/raytracing -> vulkan/device 25, back 1` means raytracing calls into
device 25 times, and device calls back into raytracing once. When cleaning up
the architecture, the small "back" side is usually the call to move or remove.
In the [viewer](viewer.md) the same pairs show as `↻` boxes in the module
view.

## Where modules show up

| Where | What |
|---|---|
| `modules` query | the listing above |
| [viewer](viewer.md) | **Modules** (`M`): folders as boxes with call counts, side panel with interface and contents |
| `modules/<module> (module).md` | per module: depends on / used by (calls and shader loads), called from other modules, classes, files, changed functions |
| `overview/Modules.canvas` | all modules, callers left of callees, arrows labelled with call counts, changed modules in red |
| function notes | a link to the function's module |

Dependencies count calls, inferred registry dispatch (`[[dispatch]]` rules)
and shader loads between functions of different modules.
