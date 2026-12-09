# Change tracking

[← README](../README.md) · [Setup](setup.md) · [Viewer](viewer.md) · [Queries](queries.md) ·
**Changes** · [Modules](modules.md) · [Vault](vault.md) ·
[Formulas](formulas.md) · [Limits](limits.md)

code_tograph tells you which **functions** changed, not which lines: added,
modified, removed or moved, the calls each one gained or lost, and the
unchanged code calling them (what to re-check).

```text
$ code-tograph-query changes
6 added (2 moved), 3 modified in 3 folders since 1474aef~1 (9bbd46a)
(since 1474aef~1, recomputed at each build (last: 2026-12-09 11:32); removed functions are read from the diff's removed lines)
include/vulkan/  (2)
  VulkanContext.h
    + VulkanContext::rtShadowsActive  L268  (likely moved from FrameRenderer::rtShadowsActive)
    + VulkanContext::rtGiActive  L274  (likely moved from FrameRenderer::rtGiActive)
src/ui/  (4)
  DebugPanels.cpp
    + DebugPanels::init  L11
    ...
src/vulkan/frame/  (3)
  FrameRenderer.cpp
    ~ FrameRenderer::init  L21
    ~ FrameRenderer::recordRayTracingPass  L878
    ~ FrameRenderer::drawFrame  L1170
calling a changed function, unchanged themselves (2; `impact <fn>` goes further):
  Application::init  src/core/Application.cpp:57
  Application::mainLoop  src/core/Application.cpp:93
```

`+` added, `~` modified, `-` removed.

## Two baselines

| | Since the previous build (default) | Since a git ref |
|---|---|---|
| Turn on | nothing to do | `changes_since = "main"` in `.code_tograph.toml`, `--changes-since main` on the build, or `changes --since main` on the query |
| Compares | the new graph with the previous `graph.json` | `git diff <ref>` against the work tree (uncommitted edits included) |
| Good for | "what did my last edit touch?" | "what does this branch change?" |
| Removed functions | found from the graph | read from the diff's removed lines (see below) |
| Body changed? | known exactly (hash of the code) | the diff touched the function's lines |

`changes --since <ref>` on the query computes a git record on the spot,
without building or storing anything.

## What counts as a change

- **Comments and blank lines do not count.** Adding a `// @math` tag or
  fixing a typo in a comment is not a modification, in either mode.
- **Moving a function inside its file does not count** (the code's hash does
  not hold line numbers).
- **Calls gained or lost do count**, even when the body text looks the same
  (for example a different overload got picked): the record lists them as
  `calls +X; -Y`.
- **Lambdas** are matched by where they are registered, so inserting a line
  above them does not make them "removed + added". A lambda inside a changed
  function is part of that function's change.

## Moved functions

A function removed in one class (or file) and one with the same name added in
another is shown as one move:

```text
+ VulkanContext::rtGiActive  L274  (likely moved from FrameRenderer::rtGiActive)
```

- **"moved from X, same body"**: since the previous build, and the code is
  identical.
- **"likely moved from X, body changed"**: the code changed on the way.
- **"likely moved from X"**: since a git ref, where the old body is not
  compared.

Pairing only happens when that name was removed once and added once: if two
`init()` functions are added in one change, neither is paired, and you see the
plain removed / added entries. A different signature in the same class and
file is a change of signature, not a move.

## How long a record lasts

- A build with **no code change keeps the previous record**, so the red in the
  viewer stays until the code changes again.
- A kept **git record is recomputed with its ref at every build**: it follows
  your uncommitted edits and the installed code_tograph version. If the ref
  is gone (a deleted branch), the old record is kept and the explanation line
  says it could not be recomputed.
- A build that **does change code** replaces a git record with a
  build-to-build one, unless `changes_since` is set in the settings (then every
  build compares with the ref). The build says so when it does.

## Where changes show up

| Where | What |
|---|---|
| `changes` query | the list above, by folder, with the callers to re-check |
| [viewer](viewer.md) | red boxes, the Changed list, **Next change** (`N`), paths opened to the changes |
| `changes.md` in the vault | the same list, linked to the notes |
| function notes | a `#changed` tag (coloured in Obsidian's Graph view) and an *Added* / *Modified* callout with the calls gained or lost |
| module notes, `modules` query, `Modules.canvas` | how many functions changed per folder; changed modules in red |

## Limits of the git mode

Removed functions are read from the diff's removed lines: a line that starts
a definition whose name the graph no longer has. That finds free functions and
out-of-class methods (`void Foo::bar(...)`), and methods defined inside a class
body when their whole parameter list is on one line (named after the class
around them in the file as it was at the ref). A method in a class body whose
parameters span several lines is not seen as removed. The build-to-build
baseline has no such limit.
