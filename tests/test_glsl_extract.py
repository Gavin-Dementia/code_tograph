import json
from pathlib import Path

from code_tograph.cpp_extract import ExtractOptions, extract
from code_tograph.glsl_extract import GlslOptions, extract_glsl, link_shader_loads
from code_tograph.model import Graph


def _glsl(root: Path, **kw):
    return extract_glsl(GlslOptions(root=root, dirs=[root / "shaders"], **kw))


def _edges(g: Graph, relation: str) -> set[tuple[str, str]]:
    def name(i):
        n = g.nodes[i]
        return n.attrs.get("qualified", n.name) if n.kind == "function" else n.id
    return {(name(e.src), name(e.dst)) for e in g.edges.values() if e.relation == relation}


def test_shader_nodes_and_includes(cpp_project: Path):
    g, report = _glsl(cpp_project)
    shaders = {n.id: n for n in g.nodes.values() if n.kind == "shader"}
    assert set(shaders) == {"shader:shaders/common/lighting.glsl", "shader:shaders/mesh.frag",
                            "shader:shaders/cull.comp", "shader:shaders/quad.vert"}
    assert shaders["shader:shaders/mesh.frag"].attrs["stage"] == "frag"
    assert shaders["shader:shaders/cull.comp"].attrs["stage"] == "comp"
    assert "stage" not in shaders["shader:shaders/common/lighting.glsl"].attrs
    assert _edges(g, "includes") == {("shader:shaders/mesh.frag", "shader:shaders/common/lighting.glsl")}


def test_functions_calls_and_overloads(cpp_project: Path):
    g, report = _glsl(cpp_project)
    fns = {n.attrs["qualified"]: n for n in g.nodes.values() if n.kind == "function"}
    # stage-local functions are prefixed with the stage file; shared ones are not
    assert set(fns) >= {"mesh.frag::main", "mesh.frag::tonemap", "cull.comp::main", "cull.comp::visible",
                        "quad.vert::main", "lambert"}
    lums = [n for n in g.nodes.values() if n.kind == "function" and n.name == "lum"]
    assert sorted(n.id for n in lums) == ["glsl:shaders/common/lighting.glsl#lum(vec3)",
                                          "glsl:shaders/common/lighting.glsl#lum(vec3,float)"]
    main = fns["mesh.frag::main"]
    assert (main.file, main.line, main.end_line, main.attrs["lang"]) == ("shaders/mesh.frag", 13, 16, "glsl")

    calls = {(g.nodes[e.src].id, g.nodes[e.dst].id) for e in g.edges.values() if e.relation == "calls"}
    assert (main.id, "glsl:shaders/common/lighting.glsl#lum(vec3,float)") in calls  # through #include, by arity
    assert (main.id, "glsl:shaders/common/lighting.glsl#lum(vec3)") not in calls
    assert ("glsl:shaders/common/lighting.glsl#lum(vec3,float)", "glsl:shaders/common/lighting.glsl#lum(vec3)") in calls
    order = sorted(g.out_edges(main.id, ["calls"]), key=lambda e: e.attrs["order"])
    assert [g.nodes[e.dst].name for e in order] == ["lambert", "tonemap", "lum"]
    # built-ins and constructors are not nodes by default
    assert not [n for n in g.nodes.values() if n.kind == "external"]
    assert ("cull.comp::main", "cull.comp::visible") in _edges(g, "calls")


def test_builtins_as_externals_with_all(cpp_project: Path):
    g, _ = _glsl(cpp_project, externals="all")
    ext = {n.name for n in g.nodes.values() if n.kind == "external"}
    assert {"dot", "normalize", "max"} <= ext
    assert not ext & {"vec3", "vec4", "vec2"}  # constructors are never calls


def test_grammar_gaps_are_handled(cpp_project: Path):
    # compute "layout(...) in;" and the array constructor "vec2[](...)" in
    # quad.vert (line 6) both parse without errors
    g, report = _glsl(cpp_project)
    assert report.parse_errors == {}
    assert "quad.vert::main" in {n.attrs["qualified"] for n in g.nodes.values() if n.kind == "function"}
    assert report.missed_functions == {}


def test_parse_problems_are_reported_not_hidden(cpp_project: Path):
    bad = cpp_project / "shaders" / "broken.frag"
    bad.write_text("#version 450\nvoid helper() { }\nvoid main() {\n    int x = = 3;\n    helper();\n}\n",
                   encoding="utf-8")
    g, report = _glsl(cpp_project)
    assert report.parse_errors == {"shaders/broken.frag": [4]}
    assert "broken.frag::main" in {n.attrs["qualified"] for n in g.nodes.values() if n.kind == "function"}


def test_cpp_loads_shader(cpp_project: Path):
    cg, _ = extract(cpp_project / "build", ExtractOptions(root=cpp_project), jobs=1)
    sg, _ = _glsl(cpp_project)
    cg.merge(sg)
    unmapped = link_shader_loads(cg)
    loads = [(cg.nodes[e.src].name, e.dst, e.sites, e.attrs.get("spv")) for e in cg.edges.values()
             if e.relation == "loads_shader"]
    assert sorted(loads) == [
        ("shaderPath", "shader:shaders/mesh.frag", [33], "shaders/compiled/mesh.frag.spv"),
        # a default argument from the header: the site keeps its own file
        ("vertexShader", "shader:shaders/quad.vert", ["src/renderer.h:24"], "shaders/compiled/quad.vert.spv"),
    ]
    assert unmapped == [("shaders/compiled/missing.vert.spv", "src/renderer.cpp:33", [])]
    assert not any(i.startswith("spv:") for i in cg.nodes)


def _links(tmp_path: Path, shaders: dict[str, str], cpp: dict[str, str], dirs=("shaders",)):
    """(C++ file, shader file) of every link, and what was left out."""
    for rel, text in {**shaders, **cpp}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    b = tmp_path / "b"
    b.mkdir()
    (b / "compile_commands.json").write_text(json.dumps([
        {"directory": b.as_posix(), "file": (tmp_path / f).as_posix(),
         "arguments": ["c++", "-c", (tmp_path / f).as_posix()]} for f in cpp]), encoding="utf-8")
    g, _ = extract(b, ExtractOptions(root=tmp_path), jobs=1)
    sg, _ = extract_glsl(GlslOptions(root=tmp_path, dirs=[tmp_path / d for d in dirs]))
    g.merge(sg)
    left = link_shader_loads(g)
    return {(e.attrs["spv"], g.nodes[e.dst].file) for e in g.edges.values() if e.relation == "loads_shader"}, left, g


GLSL = "#version 450\nvoid main() {}\n"
LOAD = 'void load(const char*);\nvoid {0}() {{ {1} }}\n'


def _load(fn: str, *names: str) -> str:
    return LOAD.format(fn, " ".join(f'load("{n}");' for n in names))


def test_shaders_sharing_a_name_are_told_apart_by_folder(tmp_path: Path):
    links, left, _ = _links(tmp_path, {"shaders/pbr/cube.vert": GLSL, "shaders/sky/cube.vert": GLSL}, {
        "src/a.cpp": _load("a", "pbr/cube.vert.spv", "bin/sky/cube.vert.spv", "cube.vert.spv")})
    assert links == {("pbr/cube.vert.spv", "shaders/pbr/cube.vert"), ("bin/sky/cube.vert.spv", "shaders/sky/cube.vert")}
    # no folder to go by: named with what it could be, not guessed
    assert left == [("cube.vert.spv", "src/a.cpp:2", ["shaders/pbr/cube.vert", "shaders/sky/cube.vert"])]


def test_an_hlsl_copy_loses_against_the_glsl_shader(tmp_path: Path):
    hlsl = "float4 main(float3 p : POSITION0) : SV_POSITION { return float4(p, 1); }\n"
    links, left, _ = _links(tmp_path, {"shaders/glsl/tri/t.vert": GLSL, "shaders/hlsl/tri/t.vert": hlsl},
                            {"src/a.cpp": _load("a", "tri/t.vert.spv")})
    assert links == {("tri/t.vert.spv", "shaders/glsl/tri/t.vert")} and left == []


def test_opengl_demos_load_the_source_file_next_to_them(tmp_path: Path):
    # two programs: their mains are one node, each literal keeps its own file
    links, left, g = _links(tmp_path, {"src/one/1.box.vs": GLSL, "src/two/1.box.vs": GLSL, "src/two/box.frag.glsl": GLSL}, {
        "src/one/main.cpp": _load("main", "1.box.vs", "notes.fs"),
        "src/two/main.cpp": _load("main", "1.box.vs", "box.frag.glsl")}, dirs=("src",))
    assert links == {("1.box.vs", "src/one/1.box.vs"), ("1.box.vs", "src/two/1.box.vs"),
                     ("box.frag.glsl", "src/two/box.frag.glsl")}
    assert left == []  # "notes.fs" need not be a shader
    stages = {n.file: n.attrs.get("stage") for n in g.nodes.values() if n.kind == "shader"}
    assert stages == {"src/one/1.box.vs": "vert", "src/two/1.box.vs": "vert", "src/two/box.frag.glsl": "frag"}


def test_headers_count_as_shader_code_only_when_a_shader_includes_them(tmp_path: Path):
    (tmp_path / "s").mkdir()
    (tmp_path / "s/a.vert").write_text('#version 450\n#include "shared.h"\nvoid main() { f(); }\n')
    (tmp_path / "s/shared.h").write_text('#include "deep.inc"\nvoid f() { g(); }\n')
    (tmp_path / "s/deep.inc").write_text("void g() {}\n")
    (tmp_path / "s/engine.h").write_text("class Engine {};\n")
    g, report = extract_glsl(GlslOptions(root=tmp_path, dirs=[tmp_path / "s"]))
    assert {n.name for n in g.nodes.values() if n.kind == "shader"} == {"a.vert", "shared.h", "deep.inc"}
    assert report.unresolved_includes == []
