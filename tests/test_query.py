import subprocess
from pathlib import Path

import pytest

from code_tograph.__main__ import main as cli
from code_tograph.query import main as query, resolve
from code_tograph.model import Graph


@pytest.fixture
def vault(cpp_project: Path, tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    assert cli(["--build-dir", str(cpp_project / "build"), "--root", str(cpp_project),
                "--vault", str(v), "-j", "1"]) == 0
    return v


def _q(capsys, vault: Path, *args: str) -> tuple[int, str]:
    capsys.readouterr()
    rc = query(["--graph", str(vault), *args])
    return rc, capsys.readouterr().out


def test_resolve_names(vault: Path):
    g = Graph.from_json((vault / "graph.json").read_text(encoding="utf-8"))
    assert len(resolve(g, "VulkanContext::buildAll")) == 1
    assert len(resolve(g, "VulkanContext.buildAll")) == 1  # note-name style
    assert len(resolve(g, "buildAll")) == 1  # bare name, unique
    assert len(resolve(g, "Buffer::create")) == 2  # overloads -> ambiguous
    assert len(resolve(g, "Buffer.create(int)")) == 1  # note name picks one
    assert len(resolve(g, "FrameRenderer::init/addPass(ShadowPass)")) == 1
    assert resolve(g, "nope") == []


def test_callers(capsys, vault: Path):
    rc, out = _q(capsys, vault, "callers", "RayTracingResources::buildBlas")
    assert rc == 0
    assert "VulkanContext::buildAll" in out and "src/context.cpp L14" in out
    assert "FrameRenderer::init / addPass(RtPass)" in out


def test_callees_in_order(capsys, vault: Path):
    rc, out = _q(capsys, vault, "callees", "VulkanContext::buildAll")
    lines = [l for l in out.splitlines() if l.lstrip()[:1].isdigit()]
    assert [l.split()[1] for l in lines] == [
        "VulkanContext::rt", "VulkanContext::settings", "RenderSettings::samples", "RayTracingResources::buildBlas"]


def test_ambiguous_name_lists_candidates(capsys, vault: Path):
    rc, out = _q(capsys, vault, "callers", "Buffer::create")
    assert rc == 2
    assert "Buffer::create(int)" in out and "Buffer::create(float)" in out


def test_path(capsys, vault: Path):
    rc, out = _q(capsys, vault, "path", "FrameRenderer::init", "twice")
    assert rc == 0
    # init -> create(int) -> twice is 2 hops; via buildAll -> buildBlas -> twice is 3
    first = out.strip().splitlines()[0]
    assert "FrameRenderer::init" in first and "Buffer::create(int)" in first and first.endswith("twice (L5)")


def test_flow_tree(capsys, vault: Path):
    rc, out = _q(capsys, vault, "flow", "FrameRenderer::init", "--depth", "2")
    assert rc == 0
    lines = out.splitlines()
    i = next(k for k, l in enumerate(lines) if "addPass(ShadowPass)" in l)
    assert "FrameRenderer::drawShadows" in lines[i + 1] and lines[i + 1].startswith("    ")


def test_impact(capsys, vault: Path):
    rc, out = _q(capsys, vault, "impact", "twice")
    assert rc == 0
    for name in ("RayTracingResources::buildBlas", "Buffer::create(int)", "VulkanContext::buildAll",
                 "FrameRenderer::init"):
        assert name in out


def test_math_list(capsys, vault: Path):
    rc, out = _q(capsys, vault, "math")
    assert "double" in out and "Doubling" in out and "twice" in out


def test_find(capsys, vault: Path):
    rc, out = _q(capsys, vault, "find", "samp")
    assert "RenderSettings::samples" in out


def test_status_without_git_uses_the_snapshot(capsys, vault: Path):
    rc, out = _q(capsys, vault, "status")
    assert rc == 0 and "fresh: none of the" in out


def test_status_new_commit_without_source_changes_is_fresh(capsys, vault: Path, cpp_project: Path):
    def git(*a):
        subprocess.run(["git", "-C", str(cpp_project), *a], check=True, capture_output=True)
    git("init", "-q")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "x")
    rc, out = _q(capsys, vault, "status")
    assert "fresh:" in out


def test_status_old_graph_falls_back_to_git(capsys, vault: Path):
    import json
    gj = vault / "graph.json"
    data = json.loads(gj.read_text(encoding="utf-8"))
    del data["inputs"]
    gj.write_text(json.dumps(data), encoding="utf-8")
    rc, out = _q(capsys, vault, "status")
    assert "not a git repository" in out


def test_const_overloads_have_distinct_names(tmp_path):
    from code_tograph.model import Edge, Graph, Node
    from code_tograph.names import Names
    from code_tograph.query import main
    from code_tograph.vault_writer import note_paths
    g = Graph(meta={"project_root": "/p"})
    for nid, sig, line in (("A", "RenderSettings & Ctx::settings()", 202),
                           ("B", "const RenderSettings & Ctx::settings() const", 203)):
        g.add_node(Node(nid, "function", "settings", "ctx.h", line, line,
                        attrs={"qualified": "Ctx::settings", "params": [], "signature": sig}))
    g.add_node(Node("U", "function", "use", "u.cpp", 1, 9, attrs={"qualified": "use", "params": []}))
    g.add_edge(Edge("U", "calls", "B", [3]))
    g.finalize()
    names = Names(g)
    assert (names("A"), names("B")) == ("Ctx::settings()", "Ctx::settings() const")
    assert sorted(p.rsplit("/", 1)[1] for k, p in note_paths(g).items() if k in "AB") == [
        "Ctx.settings()", "Ctx.settings() const"]
    f = tmp_path / "graph.json"
    f.write_text(g.to_json(), encoding="utf-8")
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert main(["--graph", str(f), "callers", "Ctx::settings() const"]) == 0
    assert "<- use" in buf.getvalue()


def test_status_tracks_source_files_not_the_work_tree(cpp_project, tmp_path):
    import io, contextlib, os, time
    from code_tograph.__main__ import main as build
    from code_tograph.query import main as query
    vault = tmp_path / "v"
    assert build(["--build-dir", str(cpp_project / "build"), "--root", str(cpp_project), "--vault", str(vault),
                  "-j", "1", "--glsl", str(cpp_project / "shaders")]) == 0

    def status() -> str:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert query(["--graph", str(vault), "status"]) == 0
        return buf.getvalue()

    assert "fresh: none of the" in status()
    (cpp_project / "CMakeLists.txt").write_text("# unrelated edit\n", encoding="utf-8")
    (cpp_project / "notes.md").write_text("hi\n", encoding="utf-8")
    assert "fresh:" in status()
    # touching a file without changing it is not a change
    os.utime(cpp_project / "src" / "context.cpp", (time.time() + 5, time.time() + 5))
    assert "fresh:" in status()
    with open(cpp_project / "src" / "context.h", "a", encoding="utf-8") as f:
        f.write("// edit\n")
    (cpp_project / "shaders" / "extra.frag").write_text("void main() {}\n", encoding="utf-8")
    out = status()
    assert "stale:" in out and "changed: src/context.h" in out and "new shader: shaders/extra.frag" in out


@pytest.fixture
def glsl_vault(cpp_project: Path, tmp_path: Path) -> Path:
    v = tmp_path / "gv"
    assert cli(["--build-dir", str(cpp_project / "build"), "--root", str(cpp_project), "--vault", str(v),
                "-j", "1", "--glsl", str(cpp_project / "shaders")]) == 0
    return v


def test_callers_of_a_shader_lists_its_cpp_loaders(capsys, glsl_vault: Path):
    for name in ("mesh.frag", "shaders/mesh.frag", "mesh.frag.spv", "mesh.frag::main"):
        rc, out = _q(capsys, glsl_vault, "callers", name)
        assert rc == 0, (name, out)
        assert "<- loaded by shaderPath  src/renderer.cpp:33" in out, (name, out)
    # a site outside the loader's own file is shown with its file
    rc, out = _q(capsys, glsl_vault, "callers", "quad.vert")
    assert "<- loaded by vertexShader  src/renderer.h:24" in out
    rc, out = _q(capsys, glsl_vault, "callers", "lighting.glsl")
    assert rc == 0 and "<- included by" in out and "mesh.frag" in out
    rc, out = _q(capsys, glsl_vault, "callers", "cull.comp")
    assert rc == 1 and "no C++ .spv literal loading" in out


def test_find_lists_shaders_and_says_when_nothing_matches(capsys, glsl_vault: Path):
    rc, out = _q(capsys, glsl_vault, "find", "mesh.fr")
    assert rc == 0 and "mesh.frag  [shader] shaders/mesh.frag:1" in out
    rc, out = _q(capsys, glsl_vault, "find", "zzz_nothing")
    assert rc == 1 and "no matches for 'zzz_nothing'" in out


def test_vault_note_shows_a_site_in_another_file(glsl_vault: Path):
    note = next(glsl_vault.rglob("vertexShader.md")).read_text(encoding="utf-8")
    assert "loads [[" in note and "src/renderer.h:24" in note


def test_flow_hides_getters_unless_asked(capsys, vault: Path):
    rc, out = _q(capsys, vault, "flow", "VulkanContext::buildAll")
    assert rc == 0
    assert "VulkanContext::rt" not in out and "RenderSettings::samples" not in out
    assert "4. RayTracingResources::buildBlas" in out  # numbers keep the call order
    assert "3 getter calls (--getters) not shown" in out
    rc, out = _q(capsys, vault, "flow", "VulkanContext::buildAll", "--getters")
    assert "1. VulkanContext::rt" in out and "getter" not in out


def test_flow_folds_long_site_lists():
    from code_tograph.model import Edge
    from code_tograph.query import _sites
    e = Edge("a", "calls", "b", list(range(10, 30)))
    assert _sites(e, fold=True) == "L10, L11, … (+18)"
    assert _sites(Edge("a", "calls", "b", [1, 2, 3]), fold=True) == "L1, L2, L3"


def test_callees_says_what_is_not_recorded(capsys, vault: Path):
    rc, out = _q(capsys, vault, "callees", "shaderPath")
    assert rc == 1 and "calls nothing that was recorded" in out
    assert "calls into std and other non-Vulkan libraries" in out
