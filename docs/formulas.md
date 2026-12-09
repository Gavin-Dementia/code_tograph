# Formulas

[← README](../README.md) · [Setup](setup.md) · [Viewer](viewer.md) · [Queries](queries.md) ·
[Changes](changes.md) · [Modules](modules.md) · [Vault](vault.md) ·
**Formulas** · [Limits](limits.md)

Rendering and simulation code implements formulas. A `// @math` comment
ties a formula to the code, so the LaTeX shows up next to the function that
implements it, and the formula's note lists every function implementing or
using it.

## Syntax

```glsl
// @math[fresnel-schlick] Fresnel (Schlick):
//   F = F_0 + (1 - F_0)(1 - \cos\theta)^5
// @math-var F_0 = F0: reflectance at normal incidence
// @math-var \cos\theta = cosTheta: dot(H, V)
vec3 fresnelSchlick(float cosTheta, vec3 F0) { ... }

    color *= fresnelSchlick(c, F0); // @math-ref[fresnel-schlick]
```

| Tag | Means |
|---|---|
| `@math[<slug>] <title>` | defines formula `<slug>`; the LaTeX is the indented comment lines after it. It attaches to the function right below it (or around it). |
| `@math-var <symbol> = <code name>: <meaning>` | maps a symbol to the variable or function holding it (`= <code name>` is optional) |
| `@math-ref[<slug>]` | this function *uses* the formula (without implementing it) |

Works in C++ and GLSL, in `//` and `/* */` comments. Adding or editing these
comments does not mark the function as changed (see
[change tracking](changes.md)).

## Where formulas show up

| Where | What |
|---|---|
| `formulas/<slug>.md` | the LaTeX, the symbols table, *Implemented by* and *Used by* |
| function notes | a folded `[!math]` callout with the LaTeX and the symbols |
| [viewer](viewer.md) | the LaTeX source in the side panel and the box tooltip |
| `math` query | every formula with the functions implementing / using it |

## Drafting tags with Claude

`/code-tograph math draft <file>` asks Claude to propose tags for a file, as
a diff you accept or edit.
