# The viewer

[← README](../README.md) · [Setup](setup.md) · **Viewer** · [Queries](queries.md) ·
[Changes](changes.md) · [Modules](modules.md) · [Vault](vault.md) ·
[Formulas](formulas.md) · [Limits](limits.md)

`code_tograph.html` in the vault is one self-contained page: it opens in any
browser, offline, with no server. (`code-tograph serve` serves the vault on
127.0.0.1 for browser tools that cannot open `file://` pages.)

When some C++ files did not parse, a line above the search box says the graph
is incomplete; hover over it for the files (see
[incomplete graphs](queries.md#incomplete-graphs)).

## Opening page: where the changes are

![Viewer opening on the changes](images/viewer-changes.png)

When a change record exists (see [change tracking](changes.md)), the page
opens on the entry point (`main`) with the paths to the changed functions
open, and only those branches: other calls fold into "+N more".

- **Changed (N)** on the left lists the changed functions (`added`,
  `modified`, `moved`; removed ones struck through); click one to open it.
- **Next change** (`N`) steps through them, with their callers and callees.
- **Changes: on/off** (`C`) turns the red off; this is remembered until the
  next change record.
- A red `+` on a box means there are changes further in: click it to open.
- **Modules** on the left marks the folders holding changes
  (`vulkan/frame 3 modified`).

## One function's flow

![Call flow of one function](images/viewer-function.png)

The function in focus is in the middle; **what it calls is on the right,
numbered in the order the calls run**, and **who calls it is on the left**.

- Click `+` / `-` on a box to open or close one level; **Open +1 level** and
  **Close all** do it for the whole view.
- Click a box to show it in the side panel (right): signature, file and line
  (with **VS Code** and **Obsidian** links), its calls in order, callers,
  module and class. Double-click a box to make it the focus.
- **Back** (or the browser's back) returns to the previous focus.
- **Show getters**: getters (no calls, at most 5 lines) are hidden by
  default; numbers keep the call order, so hidden calls leave gaps.
- **Show library calls**: calls outside the project (Vulkan, the standard
  library).
- The search box finds functions, classes and shaders.

## Modules

![Module view](images/viewer-modules.png)

**Modules** (`M`) shows the same view for folders (see [modules](modules.md)):
callers left, callees right, `N×` = calls between them, `↻` = a module already
on this path (modules calling each other). The side panel lists the modules
it calls into, the functions other modules call in it (its interface), and
everything it contains.

## Colours and lines

**Colour key** opens a movable panel (drag its title; double-click the title
to put it back in the corner) explaining everything:

| | Meaning |
|---|---|
| box colours | function, lambda, class, shader, formula, module, library |
| red box | added or modified since the change base |
| solid line | calls |
| dashed grey line | loads a shader, includes, implements a formula, member of |
| dashed yellow line | may run via a registry (inferred from a `[[dispatch]]` rule) |
| `3.` | call order inside the function |
| `5×` | number of calls between modules |

**Light** switches to the light theme. Both side panels can be dragged wider.

## Keys

| Key | Does |
|---|---|
| `N` | next change |
| `C` | changes on / off |
| `M` | module view |
| `F` | fit to the screen |
| `/` | search |
| `Alt+Left` | back (the browser's own back) |

## Links into the viewer

The URL hash is the note path of the function in focus, e.g.
`code_tograph.html#code/cpp/FrameRenderer/FrameRenderer.drawFrame`: links
from Obsidian or elsewhere open that function. The page only lays out what is
on screen, so an idle page uses no CPU.
