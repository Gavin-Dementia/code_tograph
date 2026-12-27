# 004. Measure missed calls on real projects

> [index](README.md) · next: [005](005-viewer.md) · Status: planned · checked against 0.3.5

**Problem.** Nothing says how many calls the graph misses.

- The 19 "never called" functions checked by hand in the
  [renderer](https://github.com/Gavin-Dementia/vulkan-gpu-pipeline/blob/main/docs/decisions/052-code-tograph-cleanup.md)
  were all correct. That shows few false reports, not how much is missing.
- The automated tests use small examples written for them, no real project.
- The docs give no build times, and a build prints no progress while parsing,
  so a large project looks frozen.

**Decision.** Use three fixed projects, each pinned to a commit: the renderer,
[Sascha Willems' Vulkan examples](https://github.com/SaschaWillems/Vulkan) and
[LearnOpenGL](https://github.com/JoeyDeVries/LearnOpenGL). In each, pick 50
calls at random from the source, check by hand whether the graph has them, and
record files, time and share missed. Print progress (`120/500`) while parsing.

**Done when**

- a table in the docs lists project, commit, files, build time and calls missed;
- it is rerun before every release, and a worse number holds the release.

**Known before starting.** Functions with the same signature in several
programs of one project (each demo's `main`) are one function in the graph
([limits](../limits.md)). The two demo collections will show this.

Strings in C++ that name a shader, linked with 0.3.5: renderer 33 of 33, Vulkan
examples 350 of 354, LearnOpenGL 307 of 337. Of the 30 missing there, 28 are in
old code that does not compile and 2 name files that do not exist. 8 strings
link only once missing headers are supplied.
