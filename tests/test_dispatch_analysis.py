import contextlib
import io
import json
import re
from pathlib import Path

import pytest

from code_tograph.__main__ import main as build
from code_tograph.analysis import entry_points, never_called
from code_tograph.dispatch import parse_rules
from code_tograph.model import Edge, Graph, Node
from code_tograph.query import main as query
from code_tograph.vault_writer import write_vault
from tests.test_vault_writer import _graph


def _q(vault: Path, *args: str) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        query(["--graph", str(vault), *args])
    return buf.getvalue()


@pytest.fixture
def dispatched(cpp_project: Path, tmp_path: Path, capsys) -> Path:
    (cpp_project / ".code_tograph.toml").write_text(
        'build_dir = "build"\nvault = "../vd"\njobs = 1\nentry_points = ["shaderPath"]\n'
        '[[dispatch]]\nregistrar = "FrameGraph::addPass"\ndispatcher = ["traceFrame"]\n'
        '[[dispatch]]\nregistrar = "Nope::register"\ndispatcher = "traceFrame"\n', encoding="utf-8")
    import os
    old = os.getcwd()
    os.chdir(cpp_project)
    try:
        assert build([]) == 0
    finally:
        os.chdir(old)
    err = capsys.readouterr().err
    assert "no lambda is passed to Nope::register" in err
    return tmp_path / "vd"


def test_lambdas_remember_their_registrar(dispatched: Path):
    g = Graph.from_json((dispatched / "graph.json").read_text(encoding="utf-8"))
    lam = {n.attrs["label"]: n.attrs.get("registered_by") for n in g.nodes.values()
           if n.kind == "lambda" and n.attrs["label"].startswith("addPass")}
    assert lam == {"addPass(ShadowPass)": "FrameGraph::addPass", "addPass(RtPass)": "FrameGraph::addPass"}
    runs = sorted(g.nodes[e.dst].attrs["label"] for e in g.edges.values() if e.relation == "dispatches")
    assert runs == ["addPass(RtPass)", "addPass(ShadowPass)"]


def test_dispatch_in_cli(dispatched: Path):
    out = _q(dispatched, "callees", "traceFrame")
    assert "~ FrameRenderer::init / addPass(ShadowPass)  [via registry FrameGraph::addPass, inferred" in out
    out = _q(dispatched, "callers", "FrameRenderer::init/addPass(ShadowPass)")
    assert "<- traceFrame  [via registry FrameGraph::addPass, inferred]" in out
    out = _q(dispatched, "path", "traceFrame", "FrameRenderer::drawShadows")
    assert "traceFrame -> FrameRenderer::init / addPass(ShadowPass) (via registry) -> FrameRenderer::drawShadows" in out
    out = _q(dispatched, "flow", "traceFrame", "--no-external")
    assert "~ FrameRenderer::init / addPass(ShadowPass)" in out and "FrameRenderer::drawShadows" in out
    assert "(1 external call not shown" in out  # PFN vkCmdTraceRaysKHR
    assert "traceFrame" in _q(dispatched, "impact", "FrameRenderer::drawShadows")


def test_dispatch_in_notes_and_viewer(dispatched: Path):
    tf = (dispatched / "code/cpp/_free/traceFrame.md").read_text(encoding="utf-8")
    assert "## May run (via registry, inferred)" in tf and "[[FrameRenderer.init.addPass(ShadowPass)]]" in tf
    assert "-.->|registry|" in tf
    lam = (dispatched / "code/cpp/FrameRenderer/FrameRenderer.init.addPass(ShadowPass).md").read_text(encoding="utf-8")
    assert "## Run by (via registry, inferred)" in lam and "[[traceFrame]] (via FrameGraph::addPass)" in lam
    html = (dispatched / "code_tograph.html").read_text(encoding="utf-8")
    d = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S).group(1))
    N = d["nodes"]
    tf_i = next(i for i, n in enumerate(N) if n[0] == "traceFrame")
    assert sorted(N[t][0] for t, rel, *_ in d["R"][tf_i] if rel == "d") == [
        "FrameRenderer::init / addPass(RtPass)", "FrameRenderer::init / addPass(ShadowPass)"]
    # entry points: configured extra root; never called excludes dispatched code
    assert [N[i][0] for i in d["entries"]] == ["shaderPath"]


def test_entry_points_and_never_called():
    g = _graph()
    g.add_node(Node("F:dead", "function", "dead", "src/x.cpp", 1, 30, attrs={"qualified": "Util::dead"}))
    g.add_node(Node("C:H", "class", "Hash", "src/h.h", 1, 5, attrs={"qualified": "Hash"}))
    g.add_node(Node("F:op", "function", "operator()", "src/h.h", 2, 3,
                    attrs={"qualified": "Hash::operator()", "class": "C:H", "is_method": True}))
    g.add_node(Node("F:ctor", "function", "Hash", "src/h.h", 4, 4,
                    attrs={"qualified": "Hash::Hash", "class": "C:H", "is_method": True}))
    g.add_node(Node("F:tick", "function", "tick", "src/e.cpp", 1, 9, attrs={"qualified": "Engine::tick"}))
    g.meta["entry_points"] = ["Engine.tick"]
    g.finalize()
    assert [g.nodes[i].name for i in entry_points(g)] == ["main", "tick"]
    nc = dict(never_called(g))
    assert nc["F:dead"] is None
    assert "operator" in nc["F:op"] and nc["F:ctor"] == "constructor"
    assert "F:init" not in nc and "F:tick" not in nc


def test_overview_unused_members(tmp_path: Path):
    g = _graph()
    g.add_node(Node("F:dead", "function", "dead", "src/x.cpp", 1, 30, attrs={"qualified": "Util::dead"}))
    g.finalize()
    write_vault(g, tmp_path)
    out = _q(tmp_path, "overview")
    assert "entry points:\n  main  src/main.cpp:1" in out
    assert "never called: 1 (1 possibly unused, 0 called implicitly)" in out
    assert "most called (distinct callers):" in out and "classes by size (2):" in out
    out = _q(tmp_path, "unused")
    assert "possibly unused (1)" in out and "Util::dead  src/x.cpp:1" in out
    out = _q(tmp_path, "members", "Buffer")
    assert "Buffer  src/b.h:1: 2 methods" in out and "Buffer::create(int)  src/b.cpp:5  (1 callers)" in out
    index = (tmp_path / "index.md").read_text(encoding="utf-8")
    assert "## Never called: possibly unused\n- [[Util.dead]]" in index


def test_tagged_dispatch():
    from code_tograph.dispatch import apply_dispatch
    g = Graph()
    g.add_node(Node("init", "function", "init", "a.cpp", 1, 50, attrs={"qualified": "R::init"}))
    for nid, tags in (("L:geo", ["PassStage::Graphics"]), ("L:cull", ["PassStage::Compute"]), ("L:post", None)):
        attrs = {"parent": "init", "label": nid, "registered_by": "FG::addPass"}
        if tags:
            attrs["registered_with"] = tags
        g.add_node(Node(nid, "lambda", nid, "a.cpp", 2, 3, attrs=attrs))
    for d in ("FG::executeGraphics", "FG::executeCompute"):
        g.add_node(Node(d, "function", d, "fg.cpp", 1, 9, attrs={"qualified": d}))
    rules = parse_rules([{"registrar": "FG::addPass", "untagged": "PassStage::Graphics",
                          "dispatcher": {"FG::executeGraphics": "PassStage::Graphics",
                                         "FG::executeCompute": "Compute"}}])
    rep = apply_dispatch(g, rules)
    runs = sorted((e.src, e.dst) for e in g.edges.values() if e.relation == "dispatches")
    assert runs == [("FG::executeCompute", "L:cull"), ("FG::executeGraphics", "L:geo"),
                    ("FG::executeGraphics", "L:post")]
    assert rep.edges == 3 and rep.warnings == []


def test_dispatch_rule_validation():
    assert parse_rules([{"registrar": "A.add", "dispatcher": "A.run"}])[0].dispatcher == ["A::run"]
    with pytest.raises(ValueError):
        parse_rules([{"dispatcher": ["x"]}])
    with pytest.raises(ValueError):
        parse_rules([{"registrar": "a", "dispatcher": ["x"], "typo": 1}])


def test_renamed_board_removed_only_if_untouched(tmp_path: Path):
    write_vault(_graph(), tmp_path)
    state_p = tmp_path / ".code_tograph/canvas.json"
    state = json.loads(state_p.read_text(encoding="utf-8"))
    import hashlib
    for name, body in (("Old untouched", "{}\n"), ("Old edited", "{}\n")):
        (tmp_path / f"overview/{name}.canvas").write_text(body, encoding="utf-8")
        state[f"overview/{name}.canvas"] = hashlib.sha1(body.encode()).hexdigest()
    state_p.write_text(json.dumps(state), encoding="utf-8")
    (tmp_path / "overview/Old edited.canvas").write_text('{"nodes": [1]}\n', encoding="utf-8")
    write_vault(_graph(), tmp_path)
    assert not (tmp_path / "overview/Old untouched.canvas").exists()
    assert (tmp_path / "overview/Old edited.canvas").exists()
