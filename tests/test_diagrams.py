import json
from pathlib import Path

from code_tograph.diagrams import DiagramOptions, Diagrams
from code_tograph.model import Edge, Graph, Node
from code_tograph.vault_writer import note_paths, write_vault
from tests.test_vault_writer import _graph


def _note(vault: Path, rel: str) -> str:
    return (vault / rel).read_text(encoding="utf-8")


def _mermaid(text: str, section: str) -> str:
    start = text.index(f"## {section}\n```mermaid")
    return text[start:text.index("```\n", start + 20)]


def test_trivial_functions_hidden_and_counted(tmp_path: Path):
    # Buffer::create(int/float) are 2-line functions that call nothing
    write_vault(_graph(), tmp_path)
    init = _note(tmp_path, "code/cpp/FrameRenderer/FrameRenderer.init.md")
    flow = _mermaid(init, "Flow")
    assert '["FrameRenderer.init"]:::cg_root' in flow
    assert '(["FrameRenderer.init.addPass(Shadow)"]):::cg_lambda' in flow
    assert "Buffer.create" not in flow
    assert "-->|3| n1" in flow  # numbering matches "Calls (in order)"
    assert "_2 trivial calls (getters etc.) not drawn" in init
    assert init.index("## Flow") < init.index("## Calls (in order)")


def test_show_trivial_draws_everything(tmp_path: Path):
    write_vault(_graph(), tmp_path, diagrams=DiagramOptions(hide_trivial=False))
    flow = _mermaid(_note(tmp_path, "code/cpp/FrameRenderer/FrameRenderer.init.md"), "Flow")
    assert '["Buffer.create(int)"]:::cg_fn' in flow and "-->|1|" in flow
    assert "internal-link" in flow


def test_externals_and_node_cap(tmp_path: Path):
    g = Graph(meta={"project_root": "/p"})
    g.add_node(Node("F", "function", "big", "a.cpp", 1, 100, attrs={"qualified": "big"}))
    for i in range(30):
        g.add_node(Node(f"G{i}", "function", f"g{i}", "a.cpp", 200 + i * 20, 215 + i * 20,
                        attrs={"qualified": f"g{i}"}))
        g.add_edge(Edge("F", "calls", f"G{i}", [2 + i]))
        g.add_edge(Edge(f"G{i}", "calls", "X", [201 + i * 20]))
    g.add_node(Node("X", "external", "vkCmdDraw", attrs={"qualified": "vkCmdDraw", "origin": "vulkan"}))
    g.add_edge(Edge("F", "calls", "X", [90]))
    g.finalize()
    d = Diagrams(g, note_paths(g), DiagramOptions(max_nodes=10))
    flow = "\n".join(d.function_flow("F"))
    assert flow.count(":::cg_fn") == 9
    assert "+22 more calls" in flow
    d2 = Diagrams(g, note_paths(g), DiagramOptions(max_nodes=40))
    assert '[["vkCmdDraw"]]:::cg_ext' in "\n".join(d2.function_flow("F"))


def test_class_and_no_empty_diagrams(tmp_path: Path):
    write_vault(_graph(), tmp_path)
    fr = _note(tmp_path, "code/cpp/FrameRenderer/FrameRenderer.md")
    ov = _mermaid(fr, "Overview")
    # init -> draw goes through the lambda init registers: drawn as init -> draw
    assert '["FrameRenderer.init"]:::cg_fn' in ov and "n0 --> n1" in ov
    assert "Buffer" not in ov  # other classes are a line of links, not boxes
    assert "Calls into: [[Buffer]] (1)" in fr
    # Buffer's methods call nothing: no diagram rather than lonely boxes
    assert "```mermaid" not in _note(tmp_path, "code/cpp/Buffer/Buffer.md")
    assert "```mermaid" not in _note(tmp_path, "code/cpp/Buffer/Buffer.create(int).md")


def test_canvases(tmp_path: Path):
    write_vault(_graph(), tmp_path)
    flow = json.loads(_note(tmp_path, "overview/Call flow.canvas"))
    texts = {n["id"]: n["text"] for n in flow["nodes"]}
    assert texts and all(t.startswith("[[") for t in texts.values())
    assert any(t == "[[main]]" for t in texts.values())
    assert all(e["fromNode"] in texts and e["toNode"] in texts for e in flow["edges"])
    passes = json.loads(_note(tmp_path, "overview/Lambdas by owner.canvas"))
    ptexts = {n["id"]: n["text"] for n in passes["nodes"]}
    assert [(ptexts[e["fromNode"]], ptexts[e["toNode"]]) for e in passes["edges"]] == [
        ("[[FrameRenderer.init]]", "[[FrameRenderer.init.addPass(Shadow)]]")]


def test_edited_canvas_is_kept(tmp_path: Path):
    write_vault(_graph(), tmp_path)
    board = tmp_path / "overview/Call flow.canvas"
    # untouched boards are refreshed: regenerating changes nothing
    r = write_vault(_graph(), tmp_path)
    assert (r.canvases_written, r.canvases_kept) == (0, 0)
    data = json.loads(board.read_text(encoding="utf-8"))
    data["nodes"][0]["x"] += 500  # the user drags a box
    board.write_text(json.dumps(data), encoding="utf-8")
    edited = board.read_text(encoding="utf-8")
    g = _graph()
    g.add_node(Node("F:new", "function", "extra", "src/main.cpp", 20, 40, attrs={"qualified": "extra"}))
    g.add_edge(Edge("F:main", "calls", "F:new", [5]))
    r = write_vault(g.finalize(), tmp_path)
    assert r.canvases_kept == 1
    assert board.read_text(encoding="utf-8") == edited
    board.unlink()  # deleting it gets a fresh board
    write_vault(g, tmp_path)
    assert "[[extra]]" in board.read_text(encoding="utf-8")


def test_no_diagrams_option(tmp_path: Path):
    write_vault(_graph(), tmp_path, diagrams=DiagramOptions(enabled=False))
    assert not (tmp_path / "overview").exists()
    assert "```mermaid" not in _note(tmp_path, "code/cpp/FrameRenderer/FrameRenderer.init.md")
