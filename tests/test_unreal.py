import io
import json
from pathlib import Path

from code_tograph.__main__ import _print_errors, main
from code_tograph.analysis import never_called
from code_tograph.cpp_extract import ExtractOptions, _bindings, extract, load_compile_commands
from code_tograph.glsl_extract import GlslOptions, extract_glsl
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
    assert "/Engine/" not in err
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


def test_functions_made_by_a_library_macro_are_not_the_projects(tmp_path: Path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "game").mkdir()
    (tmp_path / "lib/lib.h").write_text("""\
#define BEGIN_PARAMS(N) struct N { N() {} static int Meta() { return 1; }
#define PARAM(T, X) T X; static void Next##X(int) {}
#define END_PARAMS() };
#define TEST(A, B) struct A##B { void TestBody(); }; void A##B::TestBody()
#define DECLARE_CLASS(C) static int StaticClass();
""", encoding="utf-8")
    (tmp_path / "game/a.cpp").write_text("""\
#include "lib.h"
#define GETTER(T, X) T Get##X() const { return X; }
struct F {
    F(int a) : A(a) {}
    BEGIN_PARAMS(FParameters)
        PARAM(int, Foo)
    END_PARAMS()
    DECLARE_CLASS(F)
    int A;
    GETTER(int, A)
    int Real() { return FParameters::Meta() + GetA() + StaticClass(); }
};
TEST(X, Y) { F f(1); f.Real(); }
""", encoding="utf-8")
    (tmp_path / "compile_commands.json").write_text(json.dumps([
        {"directory": str(tmp_path), "file": "game/a.cpp", "arguments": ["c++", "-Ilib", "-c", "game/a.cpp"]}]), encoding="utf-8")
    for mode in ("vulkan", "all"):
        g, report = extract(tmp_path, ExtractOptions(root=tmp_path / "game", externals=mode), jobs=1)
        assert report.errors == {}
        # its own macro and a test's body are the project's; what lib.h makes is not
        assert {n.attrs["qualified"] for n in g.nodes.values() if n.kind == "function"} == {
            "F::F", "F::Real", "F::GetA", "XY::TestBody"}
        calls = {(g.nodes[e.src].name, g.nodes[e.dst].name) for e in g.edges.values() if e.relation == "calls"}
        ours = {("TestBody", "F"), ("TestBody", "Real"), ("Real", "GetA")}
        assert calls == (ours | {("Real", "Meta"), ("Real", "StaticClass")} if mode == "all" else ours)


def test_an_error_in_a_header_is_printed_once(tmp_path: Path, capsys):
    (tmp_path / "h.h").write_text("int f() { return nope; }\n", encoding="utf-8")
    for n in "abc":
        (tmp_path / f"{n}.cpp").write_text('#include "h.h"\n' + ("int x = missing;\n" if n == "a" else ""), encoding="utf-8")
    (tmp_path / "compile_commands.json").write_text(json.dumps([
        {"directory": str(tmp_path), "file": f"{n}.cpp", "arguments": ["c++", "-c", f"{n}.cpp"]} for n in "abc"]), encoding="utf-8")
    assert main(["--build-dir", str(tmp_path), "--root", str(tmp_path), "--vault", str(tmp_path / "v"), "-j", "1"]) == 6
    err = capsys.readouterr().err
    assert "2 different errors in 3 files" in err
    many = {"a.cpp": [f"e{i}" for i in range(25)]}
    _print_errors(many)
    assert "5 more; --all-errors" in capsys.readouterr().err
    _print_errors(many, None)
    assert "    e24  [a.cpp]" in capsys.readouterr().err
    assert err.count("'nope'") == 1 and "[3 files]" in err and "'missing'  [a.cpp]" in err


def test_engine_shaders_are_followed_when_their_folder_is_given(tmp_path: Path, capsys):
    _project(tmp_path)
    engine = tmp_path / "UE/Engine/Shaders"
    (engine / "Public").mkdir(parents=True)
    (engine / "Public/Platform.ush").write_text("float Pow2(float x) { return x * x; }\n", encoding="utf-8")
    blur = tmp_path / "Game/Plugins/Fx/Shaders/Private/Blur.usf"
    blur.write_text(blur.read_text(encoding="utf-8").replace("Weight(1);", "Weight(1); Pow2(2);"), encoding="utf-8")
    opts = GlslOptions(root=tmp_path / "Game", dirs=[tmp_path / "Game/Plugins"])
    g, report = extract_glsl(opts)
    assert report.unmapped == {} and report.unresolved_includes == []  # not the project's, not worth a line
    opts = GlslOptions(root=tmp_path / "Game", dirs=[tmp_path / "Game/Plugins", engine])
    g, _ = extract_glsl(opts)
    assert "Pow2" in {g.nodes[e.dst].name for e in g.edges.values() if e.relation == "calls"}


def test_sources_in_another_encoding(tmp_path: Path):
    """Comments in Big5 (or Windows-1252) inside a class used in a body."""
    big5 = "註解".encode("big5")
    (tmp_path / "a.cpp").write_bytes(
        b"struct A { /* " + big5 + b" */ int x; };\n#define MAKE(X) void X() {}\nMAKE(g)\n"
        b"template<class T> void t(T v) { v./* " + big5 + b" */draw(); }\nvoid f() { A a; g(); }\n")
    (tmp_path / "compile_commands.json").write_text(json.dumps([
        {"directory": str(tmp_path), "file": "a.cpp", "arguments": ["c++", "-std=c++20", "-c", "a.cpp"]}]), encoding="utf-8")
    g, report = extract(tmp_path, ExtractOptions(root=tmp_path), jobs=1)
    assert {n.name for n in g.nodes.values()} >= {"f", "g", "t"} and report.unresolved == [["draw", "a.cpp:4"]]


def test_a_file_with_many_errors_is_read_to_its_end(tmp_path: Path):
    (tmp_path / "a.cpp").write_text(
        "".join(f"int a{i} = missing{i};\n" for i in range(40))
        + "struct A { void go() {} };\ntemplate<class T> struct P { T* operator->(); };\n"
          "void f() { P<A> p; p->go(); }\n", encoding="utf-8")
    (tmp_path / "compile_commands.json").write_text(json.dumps([
        {"directory": str(tmp_path), "file": "a.cpp", "arguments": ["cl.exe", "/c", "a.cpp"]}]), encoding="utf-8")
    g, report = extract(tmp_path, ExtractOptions(root=tmp_path), jobs=1)
    assert len(report.errors["a.cpp"]) == 40
    assert ("f", "go") in {(g.nodes[e.src].name, g.nodes[e.dst].name) for e in g.edges.values() if e.relation == "calls"}


NESTED = """\
int limit() { return 1; }
struct R { int get() const { return 1; } };
%s
class B {
public:
    %s
    static bool Build(int& x, const S& s = S());
    static R Make(int x, const S& s = S()) { return R(); }
};
bool B::Build(int& x, const S& s) { S t; return t.size() > 0; }
void a() { int x = 0; B::Build(x); if (B::Build(x)) B::Make(3).get(); auto r = B::Make(4); r.get(); }
void b() { int x = 0; B::S s; B::Build(x, s); s.size(); }
"""
SETTINGS = "struct %s { int A = limit(); bool C = true; int size() const { return A; } S() = default; };"


def test_errors_that_lose_nothing_do_not_make_the_graph_incomplete(tmp_path: Path):
    """What MSVC accepts and clang does not, as in Unreal 5.7 and its plugins."""
    def graph(text: str, *args: str):
        (tmp_path / "a.cpp").write_text(text, encoding="utf-8")
        (tmp_path / "compile_commands.json").write_text(json.dumps([
            {"directory": str(tmp_path), "file": "a.cpp", "arguments": [*args, "/c", "a.cpp"]}]), encoding="utf-8")
        g, report = extract(tmp_path, ExtractOptions(root=tmp_path), jobs=1)
        names = {n.id: n.name for n in g.nodes.values()}
        return {(names[e.src], names[e.dst]) for e in g.edges.values() if e.relation == "calls"}, report.errors

    cl = ("cl.exe", "/std:c++20")
    nested, errors = graph(NESTED % ("", SETTINGS % "S"), *cl)
    assert errors == {}
    apart, errors = graph(NESTED % (SETTINGS % "S", "using S = ::S;"), *cl)
    assert errors == {} and nested == apart and {("a", "Build"), ("a", "Make"), ("a", "get"), ("Build", "size")} <= nested

    constant = "int g() { return 1; }\nconstexpr int f(int x) { return g(); }\nvoid h(int unused) { f(1); }\n"
    for args in (cl, (*cl, "/WX", "/W4"), (*cl, "-Wfatal-errors")):
        assert graph(constant, *args) == ({("f", "g"), ("h", "f")}, {})
    # what does lose code is still reported, warnings as errors or not
    for args in (cl, (*cl, "/WX", "/W4")):
        assert len(graph(constant + "void k() { nope(); }\n", *args)[1]["a.cpp"]) == 1
    assert graph('#include "missing.h"\n', *cl)[1]


def test_code_given_to_a_library_macro_is_kept(tmp_path: Path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "game").mkdir()
    (tmp_path / "lib/lib.h").write_text("#define TASK(N, BODY) void N() BODY\n#define GET(N, E) int N() { E }\n#define MAKE(N) void N() {}\n"
                                        "#define ALL(...) __VA_ARGS__\n#define WRAPPED(N) ALL(void N() {})\n#define WITH(N, E) int N() { return E; }\n"
                                        "#define SCOPE(E) ALL([]{ struct Q { static int q() { return 2; } }; return Q::q() + E; })()\n", encoding="utf-8")
    (tmp_path / "game/a.cpp").write_text(
        '#include "lib.h"\nvoid real() {}\nTASK(Task, { real(); })\nGET(Got, real(); return 1;)\nMAKE(Made)\nWRAPPED(Made2)\n'
        'int value() { return 1; }\nWITH(Uses, value())\nWITH(Made3, 1)\nvoid scoped() { SCOPE(value()); Made2(); auto l = ALL([]{ real(); }); l(); }\n', encoding="utf-8")
    (tmp_path / "compile_commands.json").write_text(json.dumps([
        {"directory": str(tmp_path), "file": "game/a.cpp", "arguments": ["c++", "-Ilib", "-c", "game/a.cpp"]}]), encoding="utf-8")
    g, _ = extract(tmp_path, ExtractOptions(root=tmp_path / "game"), jobs=1)
    assert {n.name for n in g.nodes.values() if n.kind == "function"} == {
        "real", "Task", "Got", "value", "Uses", "scoped"}
    assert {n.name: n.attrs["macro"] for n in g.nodes.values() if "macro" in n.attrs} == {"Uses": "WITH"}
    assert {g.nodes[i].name for i, why in never_called(g) if why is None} == {"scoped", "Task", "Got"}
    calls = {(g.nodes[e.src].name.split("@")[0], g.nodes[e.dst].name.split("@")[0]) for e in g.edges.values() if e.relation == "calls"}
    assert calls == {("Task", "real"), ("Got", "real"), ("Uses", "value"), ("scoped", "value"),
                     ("scoped", "lambda"), ("lambda", "real")}
