import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from code_tograph.diagrams import DiagramOptions, Diagrams
from code_tograph.html_view import build_data, render_html
from code_tograph.model import Edge, Node
from code_tograph.vault_writer import note_paths, write_vault
from tests.test_vault_writer import _graph


def _data(g):
    return build_data(g, note_paths(g), Diagrams(g, note_paths(g), DiagramOptions()), "my-vault")


def _embedded(html: str) -> dict:
    m = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(m.group(1))


def test_data_matches_graph():
    g = _graph()
    d = _data(g)
    N = d["nodes"]
    ix = {row[0]: i for i, row in enumerate(N)}
    init = ix["FrameRenderer::init"]
    # callees numbered like the note: Buffer.create(int), (float), then the lambda
    assert [(N[t][0], rel, k) for t, rel, k in d["R"][init]] == [
        ("Buffer::create(int)", "c", 1), ("Buffer::create(float)", "c", 2),
        ("FrameRenderer::init / addPass(Shadow)", "l", 3)]
    assert [N[t][0] for t, _ in d["L"][init] if _ == "c"] == ["main"]
    assert N[ix["FrameRenderer::init"]][6] == 0 and N[d["R"][init][0][0]][6] == 1  # getter flag
    assert N[d["start"]][0] == "main"
    assert d["vault"] == "my-vault" and d["root"] == "D:/Proj"
    fr = ix["FrameRenderer"]
    assert [N[t][0] for t, rel in d["R"][fr]] == ["FrameRenderer::init", "FrameRenderer::draw"]


def test_names_cannot_break_out_of_the_data_block():
    g = _graph()
    g.add_node(Node("F:evil", "function", "x", "src/x.cpp", 1, 2,
                    attrs={"qualified": "evil</script><script>alert(1)</script><!--"}))
    html = render_html(_data(g))
    assert "</script><script>alert" not in html
    assert any(row[0].startswith("evil</script>") for row in _embedded(html)["nodes"])


def test_vault_gets_viewer_and_index_link(tmp_path: Path):
    write_vault(_graph(), tmp_path)
    html = (tmp_path / "code_tograph.html").read_text(encoding="utf-8")
    assert "<script src=" not in html and "https://" not in html  # offline, no CDN
    assert _embedded(html)["nodes"]
    assert "[code_tograph.html](code_tograph.html)" in (tmp_path / "index.md").read_text(encoding="utf-8")
    r = write_vault(_graph(), tmp_path)
    assert r.written == 0  # viewer and notes unchanged on a second run


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_viewer_script_parses(tmp_path: Path):
    html = render_html(_data(_graph()))
    js = re.findall(r"<script>(.*?)</script>", html, re.S)[-1]
    f = tmp_path / "viewer.js"
    f.write_text(js, encoding="utf-8")
    r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_formula_latex_reaches_the_viewer():
    from tests.test_vault_writer import _with_formula
    d = _data(_with_formula())
    i = next(k for k, row in enumerate(d["nodes"]) if row[1] == "formula")
    latex, syms = d["math"][i]
    assert latex.startswith("F = F_0")
    assert ["F_0", "F0", "reflectance"] in syms and ["\\theta", "", "angle"] in syms
    assert "mathHtml" in render_html(d)


def test_modules_reach_the_viewer():
    from tests.test_modules import _REC, _graph as mod_graph
    g = mod_graph()
    g.meta["changes"] = _REC
    d = _data(g)
    mods = {d["nodes"][i][0]: i for i in d["modules"]}
    assert list(mods) == ["core", "vulkan/frame", "shaders", "vulkan/device"]
    assert all(d["nodes"][i][1] == "module" for i in mods.values())
    assert d["nodes"][mods["vulkan/device"]][5] == "modules/vulkan.device (module)"
    frame, dev = mods["vulkan/frame"], mods["vulkan/device"]
    assert [dev, "M", 2] in d["R"][frame] and [frame, "M", 2] in d["L"][dev]
    entry = {d["nodes"][e[0]][0]: e[2] for e in d["R"][dev] if e[1] == "e"}
    assert entry == {"Device::get": 2, "Device::create": 1}
    assert any(e[1] == "n" for e in d["R"][dev])
    get = next(i for i, n in enumerate(d["nodes"]) if n[0] == "Device::get")
    assert [dev, "n"] in d["L"][get]
    assert d["modChanges"][dev] == "2 changed (1 modified, 1 removed)"
    assert d["startModule"] in (None, mods["core"])


def test_moved_functions_reach_the_viewer():
    from tests.test_modules import _graph as mod_graph
    g = mod_graph()
    g.meta["changes"] = {"mode": "git", "ref": "HEAD", "base": "HEAD (abc)", "items": [
        {"id": "draw", "status": "added", "name": "Renderer::draw", "file": "src/vulkan/frame/Renderer.cpp",
         "line": 1, "moved_from": "Old::draw", "moved_from_file": "src/old.cpp", "same_body": None}]}
    d = _data(g)
    draw = next(i for i, n in enumerate(d["nodes"]) if n[0] == "Renderer::draw")
    assert d["changes"][draw] == "a"
    moved = {int(k): v for k, v in d["moved"].items()}
    assert moved == {draw: "likely moved from Old::draw"}
    html = (Path(__file__).parents[1] / "code_tograph" / "viewer.html").read_text(encoding="utf-8")
    assert "D.moved" in html
    assert "(D.moved || {})[i] ? \"moved\" : \"added\"" in html  # the Changed list says moved
