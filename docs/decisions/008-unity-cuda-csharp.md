# 008. Unity, CUDA and C#

> [index](README.md) · previous: [007](007-readme-and-docs.md) · next: [009](009-not-now.md) · Status: Unity planned, CUDA and C# open · checked against 0.3.5

**Where it stands.** HLSL and Unreal were released in 0.3.5; Unreal was checked
on 5.7 with the NanoGS plugin. The graph format is the same for all languages,
so a new language is mainly one more reader that fills the graph. A new kind
of edge, as for CUDA, also has to be added to the queries, viewer and vault.

**Decision.** Three stages, each released on its own. Which engine is used next
decides when Unity is done.

| Stage | Content | Effort |
|---|---|---|
| Unity | read the HLSL blocks inside `.shader` files, then link the names given in C# strings | about that of the C++ -> shader links in 0.3.5 |
| CUDA | read `.cu` files, mark kernels, record a kernel launch as its own kind of edge | smaller; needs the CUDA SDK to check |
| Full C# call graph | a separate C# program using Roslyn | several times as much |

## Unity

| | Unreal (done) | Unity |
|---|---|---|
| Main program | C++, read by libclang | C#, not read at all today |
| Shader files | `.usf`, `.ush`, plain HLSL | `.hlsl` and `.compute`, read since 0.3.5; `.shader` with HLSL inside, not read yet |
| Binding | a C++ macro names class, file and entry point | `FindKernel("name")` and `Shader.Find("name")` can be linked; materials and shaders assigned in the editor are not in the code |
| Out of reach | code made by the material editor | code made by Shader Graph |
| Preparation | UnrealBuildTool writes `compile_commands.json` | shaders can be read without a build |

- For the binding, tree-sitter finds `FindKernel` and `Shader.Find` in the C#
  files. It knows neither types nor overloads, so it draws no C# calls.
- Unity's public URP and Core packages can serve as the test project. With
  0.3.5, 46 of their 308 shader files still hold lines the parser cannot read.
- Every `#if` branch and shader variant shows together, as for GLSL.

## CUDA

libclang reads CUDA. In a small example both the launch of a kernel from the
CPU side and the kernel's own calls were found. Not tried with the real SDK.
Needed: the `.cu` extension, nvcc's options turned into clang's
([guide](https://www.llvm.org/docs/CompileCudaWithLLVM.html)), kernels marked.
CUDA no longer supports macOS.

## Full C# call graph

Only Roslyn, Microsoft's own compiler library, would be as exact as libclang is
for C++. Every user would then have to install .NET.

## Open questions

- Is there a real CUDA project to check against?
- Is a full C# graph worth asking users to install .NET? Suggested: not now.

**Sources.** [Unity FindKernel](https://docs.unity3d.com/ScriptReference/ComputeShader.FindKernel.html) ·
[tree-sitter-hlsl](https://pypi.org/project/tree-sitter-hlsl/) ·
[HLSL support in clang](https://clang.llvm.org/docs/HLSL/HLSLSupport.html) (still
in development when checked on 2026-12-23, so not used)
