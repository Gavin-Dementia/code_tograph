# Known limits

[← README](../README.md) · [Setup](setup.md) · [Viewer](viewer.md) · [Queries](queries.md) ·
[Changes](changes.md) · [Modules](modules.md) · [Vault](vault.md) ·
[Formulas](formulas.md) · **Limits**

code_tograph reads the code as the compiler sees it, without running it.
What is decided at run time is not in the graph.

| Limit | What you see | Workaround |
|---|---|---|
| Calls through `std::function` and function pointers are not resolved (except Vulkan `PFN_vk*`) | a lambda note shows where it is registered, not when it runs; `callees` of a dispatcher ends with a note that such calls are not recorded | a [`[[dispatch]]` rule](setup.md#registry-dispatch-dispatch) adds inferred "may run" edges, marked as inferred everywhere |
| Virtual calls point at the declared method, not every override | `callers` of an override can miss calls made through the base class | query the base method too |
| Calls produced by macros are attributed to the expansion site | the call sits in the function using the macro | — |
| MSVC projects before C++20: a template no file instantiates is left out | clang reads its body only on use there, as MSVC does | build with `/std:c++20`, or set `extra_args = ["-fno-delayed-template-parsing"]` |
| Functions made by a library's macro are left out | `GENERATED_BODY()`, `SHADER_PARAMETER(...)` or `Q_OBJECT` add no functions to the graph; those of the project's own macros are kept, and those that call the project's code | — |
| Calls in a template that depend on its type (`t.draw()`) have no target | `callers` lists the places using the same name as "maybe also at"; `status` counts them | — |
| A file with parse errors may lack calls | every answer, the viewer and the vault index say the graph is incomplete; `status` lists the files | fix the errors, usually a missing header, and build again |
| Shader calls (GLSL, HLSL) are resolved by name and argument count (no type inference), through `#include`s | overloads with the same argument count may be confused; methods (`light.shade()`) are not linked | — |
| Shader macros are not expanded, and every `#if` branch is read | functions made by a macro are missing, code of all variants shows together; the build lists lines it could not read | — |
| C++ -> shader links come from string literals naming the file | a name put together at run time (`name + ".frag.spv"`) is not linked; one that several shaders share equally is listed by the build and not linked | write the folder in the literal (`"pbr/cube.vert.spv"`) |
| Functions with the same signature in several programs of one project (each demo's `main`) are one function | its note shows one of the files, with the calls of all | build one program at a time with `--only` |
| A file compiled by several targets is read once | code under another target's `#ifdef` is missing | — |
| Needs `compile_commands.json` | the Visual Studio and Xcode generators do not write it | configure a second build directory with Ninja (see [setup](setup.md#project-setup)) |
| The PyPI `libclang` wheel is clang 18 | for MSVC command lines the tool adds two defines so recent MSVC STL headers accept it | `--extra-arg` for more; details in the [design notes](design.md) |
| The wheel has no compiler headers of its own (`stddef.h`, ...) | outside MSVC they are taken from the clang or gcc on `PATH`; a warning says so when there is none | install clang, or `--extra-arg=-resource-dir=<dir>` |
| Change tracking since a git ref reads removed functions from the diff | a method in a class body whose parameters span several lines is not seen as removed | use the default, build-to-build baseline ([details](changes.md#limits-of-the-git-mode)) |
| A moved function is paired by name | when two functions with the same name are added in one change, neither is paired | the plain added / removed entries are still listed |
