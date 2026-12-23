import json
from pathlib import Path

from code_tograph.__main__ import main
from code_tograph.glsl_extract import GlslOptions, extract_glsl, lang_of
from code_tograph.query import main as query

LIGHT = """\
#pragma once
namespace Brdf { float D(float a, inout float3 n) { return a; } }
float3 Shade(float3 n, float k = 1) { return n * Brdf::D(k, n); }
template<typename T> T Twice(T v) { return v + v; }
"""

MESH = """\
#include "light.hlsli"
cbuffer PerFrame : register(b0) { float4x4 vp; }
Texture2D<float4> Albedo : register(t0);
DECLARE_THINGS(Foo)
struct V { float4 pos : SV_POSITION; };

[shader("vertex")]
V VSMain(uint id : SV_VertexID) { V o = (V)0; return o; }

float4 PSMain(V i) : SV_Target
{
    float weights[4];
    [unroll] for (int k = 0; k < 4; k++) { weights [k] = 0; }
    ENGINE_BRANCH if (i.pos.x > 0) { return 0; }
    return float4(Shade(i.pos.xyz), Twice<float>(weights[1]));
}
"""

CULL = """\
[RootSignature("CBV(b0)")]
[numthreads(8, 8, 1)]
void Cull(uint3 id : SV_DispatchThreadID) { uint n = id.x; }
void Helper() {}
"""


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


def test_functions_calls_and_entry_points(tmp_path: Path):
    _write(tmp_path, {"s/light.hlsli": LIGHT, "s/mesh.hlsl": MESH, "s/cull.compute": CULL})
    g, report = extract_glsl(GlslOptions(root=tmp_path, dirs=[tmp_path / "s"]))
    assert (report.parse_errors, report.missed_functions, report.unresolved_includes) == ({}, {}, [])
    fns = {n.attrs["qualified"]: n for n in g.nodes.values() if n.kind == "function"}
    assert {q: n.attrs.get("entry") for q, n in fns.items()} == {
        "D": None, "Shade": None, "Twice": None, "Helper": None,
        "mesh.hlsl::VSMain": "vert", "mesh.hlsl::PSMain": "frag", "cull.compute::Cull": "comp"}
    assert {n.attrs["lang"] for n in g.nodes.values()} == {"hlsl"}
    assert fns["mesh.hlsl::PSMain"].line == 10  # what is blanked keeps the lines
    calls = {(g.nodes[e.src].name, g.nodes[e.dst].name) for e in g.edges.values() if e.relation == "calls"}
    # through the #include; with a default argument; N::f(); f<T>()
    assert calls == {("PSMain", "Shade"), ("PSMain", "Twice"), ("Shade", "D")}


def test_a_vert_file_is_hlsl_when_its_text_says_so():
    assert lang_of("a.vert", b"float4 main(float3 p : POSITION) : SV_POSITION { return 0; }") == "hlsl"
    assert lang_of("a.vert", b"#version 450\nvoid main() { gl_Position = vec4(0); }") == "glsl"
    assert lang_of("a.vert", b"void main() {}") == "glsl"
    # a leftover of the GLSL it was ported from does not make it GLSL
    assert lang_of("a.frag", b"// layout (binding = 5) ...\nSamplerState s : register(s5);") == "hlsl"
    assert lang_of("a.glsl", b"float4 x;") == "glsl"
    assert lang_of("shared.h", b"", "hlsl") == "hlsl"


def test_virtual_include_paths(tmp_path: Path):
    _write(tmp_path, {
        "Plugins/Fx/Shaders/Private/Fx.usf": '#include "/Plugin/Fx/Public/Fx.ush"\n#include "/Engine/Public/Platform.ush"\n'
                                             "void MainPS() { FxNoise(); }\n",
        "Plugins/Fx/Shaders/Public/Fx.ush": "float FxNoise() { return 0; }\n"})
    dirs = [tmp_path / "Plugins"]
    # a plugin's folder has its name; the engine's are not the project's
    g, report = extract_glsl(GlslOptions(root=tmp_path, dirs=dirs))
    assert report.unmapped == {} and report.unresolved_includes == []
    assert [g.nodes[e.dst].name for e in g.edges.values() if e.relation == "calls"] == ["FxNoise"]


def test_unity_package_paths(tmp_path: Path):
    _write(tmp_path, {
        "Assets/a.hlsl": '#include "Packages/com.unity.core/Lib/Common.hlsl"\nvoid A() { F(); }',
        "Library/PackageCache/com.unity.core@17.0/Lib/Common.hlsl": "void F() {}",
        "Library/PackageCache/com.unity.other@1.0/Lib/Common.hlsl": "void F() {}"})
    g, report = extract_glsl(GlslOptions(root=tmp_path, dirs=[tmp_path]))
    assert report.unmapped == {} and [e.dst for e in g.edges.values() if e.relation == "includes"] == [
        "shader:Library/PackageCache/com.unity.core@17.0/Lib/Common.hlsl"]


def test_cpp_to_hlsl_from_the_settings(tmp_path: Path, capsys, monkeypatch):
    _write(tmp_path, {
        "shaders/light.hlsli": LIGHT, "shaders/mesh.hlsl": MESH, "shaders/quad.vs.hlsl": "float4 main() : SV_Position { return 0; }",
        "shaders/eng/a.ush": "void A() {}", "shaders/b.usf": '#include "/Eng/a.ush"\nvoid B() { A(); }',
        "src/a.cpp": 'void load(const wchar_t*); void load(const char*);\n'
                     'void init() { load(L"shaders/mesh.hlsl"); load("quad.vs.cso"); load("nope.cso"); }\n',
        ".code_tograph.toml": 'build_dir = "b"\nvault = "v"\nshaders = ["shaders"]\n'
                              'shader_paths = { "/Eng" = "shaders/eng" }\n'})
    (tmp_path / "b").mkdir()
    (tmp_path / "b/compile_commands.json").write_text(json.dumps([
        {"directory": str(tmp_path), "file": "src/a.cpp", "arguments": ["c++", "-c", "src/a.cpp"]}]), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert main(["-j", "1"]) == 0
    assert '"nope.cso" matches no shader file' in capsys.readouterr().err
    for name, loaded in (("mesh.hlsl", True), ("PSMain", True), ("quad.vs.cso", True), ("b.usf", False)):
        assert query(["callers", name]) == (0 if loaded else 1), name
        assert ("init" in capsys.readouterr().out) == loaded, name
    assert query(["callers", "A"]) == 0 and "B" in capsys.readouterr().out  # through shader_paths
    note = (tmp_path / "v/code/hlsl/mesh.hlsl/mesh.hlsl.PSMain.md").read_text(encoding="utf-8")
    assert "lang: hlsl" in note and "entry point (frag)" in note
    assert query(["unused"]) in (0, 1)
    assert "PSMain" not in capsys.readouterr().out
