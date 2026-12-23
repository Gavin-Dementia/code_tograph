import io
import json
from pathlib import Path

from code_tograph.__main__ import main
from code_tograph.cpp_extract import _bindings, load_compile_commands
from code_tograph.init_cmd import main as init
from code_tograph.query import main as query

ENGINE = """\
#pragma once
#define TEXT(x) L##x
enum EShaderFrequency { SF_Vertex, SF_Pixel, SF_Compute };
struct FShader {};
struct FGlobalShader : FShader {};
template<typename T> struct TShaderMapRef { TShaderMapRef(int) {} };
struct FMap { template<typename T> T* GetShader() { return nullptr; } };
void Register(const char*, const char*, int);
#define IMPLEMENT_GLOBAL_SHADER(C, File, Entry, Stage) static int C##Bound = (Register(File, Entry, Stage), 0)
"""

FX = """\
#include "Engine.h"
class FBlurCS : public FGlobalShader { public: struct FParameters { int X; }; static bool Ok() { return true; } };
class FQuadPS : public FGlobalShader {}; class FGonePS : public FGlobalShader {};
struct FPlain {};
// IMPLEMENT_GLOBAL_SHADER(FOld, "/Plugin/Fx/Private/Blur.usf", "Old", SF_Compute);
IMPLEMENT_GLOBAL_SHADER(FBlurCS, "/Plugin/Fx/Private/Blur.usf", "MainCS", SF_Compute);
IMPLEMENT_GLOBAL_SHADER(FQuadPS, "/Plugin/Fx/Private/Quad.usf",
                        "MainPS", SF_Pixel);
IMPLEMENT_GLOBAL_SHADER(FGonePS, "/Plugin/Fx/Private/Gone.usf", "MainPS", SF_Pixel);
void AddBlur(FMap* Map) { TShaderMapRef<FBlurCS> Shader(0); FPlain P; }
void DrawQuad(FMap* Map) { Map->GetShader<FQuadPS>(); }
"""

BLUR = """\
#include "/Engine/Public/Platform.ush"
#include "/Plugin/Fx/Public/Common.ush"
void MainCS(uint3 Id : SV_DispatchThreadID) { Weight(1); }
void OtherCS() {}
RAY_TRACING_ENTRY_RAYGEN(TraceRGS)
{ Weight(2); }
"""


def _project(root: Path) -> None:
    for rel, text in {
        "Engine/Engine.h": ENGINE,
        "Game/Plugins/Fx/Source/Fx.cpp": FX,
        "Game/Plugins/Fx/Shaders/Private/Blur.usf": BLUR,
        "Game/Plugins/Fx/Shaders/Private/Quad.usf": "float4 MainPS() : SV_Target { return 0; }\n",
        "Game/Plugins/Fx/Shaders/Public/Common.ush": "float Weight(float x) { return x; }\n",
        "Game/Plugins/Other/Shaders/Public/Common.ush": "float Other(float x) { return 2; }\n",
        # as UnrealBuildTool writes it: the arguments are in response files
        "Engine/Shared.rsp": f'-I"{(root / "Engine").as_posix()}"\n',
        "Engine/Fx.cpp.rsp": f'@"{(root / "Engine/Shared.rsp").as_posix()}"\n-std=c++17\n',
    }.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    cpp = (root / "Game/Plugins/Fx/Source/Fx.cpp").as_posix()
    (root / "Engine/compile_commands.json").write_text(json.dumps([
        {"directory": (root / "Engine").as_posix(), "file": cpp, "arguments": ["clang++", cpp, "@Fx.cpp.rsp"]},
        {"directory": (root / "Engine").as_posix(), "file": (root / "Engine/Engine.h").as_posix(),
         "arguments": ["clang++", "@Fx.cpp.rsp"]}]), encoding="utf-8")
    (root / "Game/.code_tograph.toml").write_text(
        'build_dir = "../Engine/compile_commands.json"\nvault = "../vault"\nshaders = ["Plugins"]\n', encoding="utf-8")


def test_response_files_and_listed_headers(tmp_path: Path):
    _project(tmp_path)
    (job,) = load_compile_commands(tmp_path / "Engine")
    assert job.args == [f"-I{(tmp_path / 'Engine').as_posix()}", "-std=c++17"]


def test_the_file_unreal_writes_for_vs_code(tmp_path: Path):
    """As UE 5.3 writes it: headers and Build.cs listed, "/I <dir>" as two
    arguments, no C++ standard."""
    vs = tmp_path / ".vscode"
    (vs / "compileCommands_Game").mkdir(parents=True)
    rsp = vs / "compileCommands_Game/Game.1.rsp"
    rsp.write_text('/FI "C:\\Game\\Definitions.Game.h" \n/I "C:\\Program Files\\UE_5.3\\Engine\\Source" \n', encoding="utf-8")
    entry = {"arguments": ["C:\\VC\\cl.exe", f"@{rsp}"], "directory": str(tmp_path)}
    (vs / "compileCommands_Game.json").write_text(json.dumps(
        [{"file": str(tmp_path / f), **entry} for f in ("Game.Build.cs", "Game.cpp", "Game.h")]), encoding="utf-8")
    (job,) = load_compile_commands(vs / "compileCommands_Game.json")
    assert job.args[:5] == ["--driver-mode=cl", "/FI", "C:\\Game\\Definitions.Game.h", "/I",
                            "C:\\Program Files\\UE_5.3\\Engine\\Source"] and job.args[-1] == "/std:c++20"
    (vs / "c_cpp_properties.json").write_text('{"cppStandard": "c++17"}', encoding="utf-8")
    assert load_compile_commands(vs / "compileCommands_Game.json")[0].args[-1] == "/std:c++17"


def test_init_in_an_unreal_project(tmp_path: Path, monkeypatch):
    (tmp_path / "Game/Plugins").mkdir(parents=True)
    (tmp_path / "Game/Game.uproject").write_text("{}", encoding="utf-8")
    monkeypatch.chdir(tmp_path / "Game/Plugins")
    out = io.StringIO()
    assert init([], out=out) == 2 and "Refresh Visual Studio Code Project" in out.getvalue()
    (tmp_path / "Game/.vscode").mkdir()
    for name in ("Default", "Game"):
        (tmp_path / f"Game/.vscode/compileCommands_{name}.json").write_text("[]", encoding="utf-8")
    assert init(["--write"], out=out) == 0
    assert (tmp_path / "Game/.code_tograph.toml").read_text(encoding="utf-8") == (
        'build_dir = ".vscode/compileCommands_Game.json"\nvault     = "../Game-vault"\nshaders   = ["Plugins"]\n')


def test_binding_macros():
    assert list(_bindings("""\
IMPLEMENT_SHADER_TYPE(template<>, TFill<true>, TEXT("/Engine/Private/Fill.usf"), TEXT("Main"), SF_Vertex);
#define IMPLEMENT_MY_SHADER(C) IMPLEMENT_GLOBAL_SHADER(C, "/a.usf", "b", SF_Pixel)
/* IMPLEMENT_GLOBAL_SHADER(FNo, "/a.usf", "b", SF_Pixel); */
IMPLEMENT_SHADER_TYPE2(TFill<false>, SF_Vertex);
IMPLEMENT_GLOBAL_SHADER(N::FHit, "/P/Hit.usf", "closesthit=HitCHS anyhit=HitAHS", SF_RayHitGroup);
""")) == [("TFill", "/Engine/Private/Fill.usf", "Main", "vert", 1),
          ("N::FHit", "/P/Hit.usf", "HitCHS", "rchit", 5), ("N::FHit", "/P/Hit.usf", "HitAHS", "rahit", 5)]


def test_from_the_function_using_a_shader_class_to_the_shader_code(tmp_path: Path, capsys, monkeypatch):
    _project(tmp_path)
    monkeypatch.chdir(tmp_path / "Game")
    assert main(["-j", "1"]) == 0
    err = capsys.readouterr().err
    assert '1 #include of "/Engine/..." not followed' in err
    assert 'Fx.cpp:9: "/Plugin/Fx/Private/Gone.usf" matches no shader file' in err

    def ask(*args: str) -> str:
        query(list(args))
        return capsys.readouterr().out

    out = ask("callers", "Blur.usf::MainCS")
    assert "loaded by AddBlur" in out and "[through FBlurCS]" in out and "loaded by FBlurCS" in out
    assert "DrawQuad" not in out and "Ok" not in out
    assert "loaded by DrawQuad" in ask("callers", "Quad.usf")
    # across the border: C++ -> entry function -> the plugin's own Common.ush
    path = ask("path", "AddBlur", "Weight")
    assert "AddBlur -> Blur.usf::MainCS (loads shader" in path and path.rstrip().endswith("-> Weight (L3)")
    assert "AddBlur" in ask("impact", "Weight")
    assert "TraceRGS" in ask("callers", "Weight")
    unused = ask("unused")
    assert "TraceRGS" not in unused and "OtherCS" in unused and "MainCS" not in unused and "MainPS" not in unused
    note = next((tmp_path / "vault").rglob("Blur.usf.MainCS.md")).read_text(encoding="utf-8")
    assert "entry point (comp)" in note and "(through FBlurCS)" in note
    assert "loads [[Blur.usf.MainCS]]" in next((tmp_path / "vault").rglob("FBlurCS.md")).read_text(encoding="utf-8")
