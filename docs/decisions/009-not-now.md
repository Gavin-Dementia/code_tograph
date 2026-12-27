# 009. Not now

> [index](README.md) · previous: [008](008-unity-cuda-csharp.md) · Status: not planned · from the plan of 2026-12-23

Considered and left out, with what would change that.

| Idea | Why not now | Look again when |
|---|---|---|
| Visual Studio generator | CMake writes `compile_commands.json` [only for Ninja and Makefiles](https://cmake.org/cmake/help/v4.0/variable/CMAKE_EXPORT_COMPILE_COMMANDS.html); `init` explains the way around. The [CMake File API](https://cmake.org/cmake/help/v4.2/manual/cmake-file-api.7.html) would work but is a larger job | someone is stuck on it |
| Languages outside graphics | other tools already cover many; the strength here is being exact on C++ and shaders. CUDA and C# are in [008](008-unity-cuda-csharp.md) | — |
| Slang | nobody has asked for it | someone does, or the renderer starts using it |
| Cloud version, editor plugin, own chat interface | much to maintain; the offline page and Claude Code are enough | — |
| The whole project as one large picture | looks good, cannot be read; opening the graph step by step from one function works better | — |
