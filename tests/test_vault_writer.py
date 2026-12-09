from pathlib import Path

from code_tograph.model import Edge, Graph, Node
from code_tograph.diagrams import DiagramOptions
from code_tograph.vault_writer import MARKER, write_vault


def _graph() -> Graph:
    g = Graph(meta={"project_root": "D:/Proj", "source_commit": "abc1234", "generated_at": "2026-12-07T10:00:00"})

    def fn(id, q, file, line, end, params=(), cls=None, **kw):
        name = q.split("::")[-1]
        attrs = {"qualified": q, "signature": f"void {q}({', '.join(params)})", "params": list(params),
                 "lang": "cpp", "is_method": cls is not None}
        if cls:
            attrs["class"] = cls
        g.add_node(Node(id, "function", name, file, line, end, attrs=attrs, **kw))
        if cls:
            g.add_edge(Edge(id, "member_of", cls))

    g.add_node(Node("C:FR", "class", "FrameRenderer", "src/fr.h", 3, 20, attrs={"qualified": "FrameRenderer"}))
    g.add_node(Node("C:B", "class", "Buffer", "src/b.h", 1, 9, attrs={"qualified": "Buffer"}))
    fn("F:init", "FrameRenderer::init", "src/fr.cpp", 21, 40, ["VulkanContext *"], cls="C:FR")
    fn("F:draw", "FrameRenderer::draw", "src/fr.cpp", 42, 50, cls="C:FR")
    fn("F:ci", "Buffer::create", "src/b.cpp", 5, 6, ["int"], cls="C:B")
    fn("F:cf", "Buffer::create", "src/b.cpp", 7, 8, ["float"], cls="C:B")
    fn("F:main", "main", "src/main.cpp", 1, 9)
    g.add_node(Node("L:1", "lambda", "addPass(Shadow)", "src/fr.cpp", 30, 32,
                    attrs={"parent": "F:init", "label": "addPass(Shadow)", "lang": "cpp"}))
    g.add_node(Node("X:vk", "external", "vkCmdDraw", attrs={"qualified": "vkCmdDraw", "origin": "vulkan"}))
    g.add_edge(Edge("F:main", "calls", "F:init", [4]))
    g.add_edge(Edge("F:init", "calls", "F:ci", [25, 27]))
    g.add_edge(Edge("F:init", "calls", "F:cf", [26]))
    g.add_edge(Edge("F:init", "defines_lambda", "L:1", [30]))
    g.add_edge(Edge("L:1", "calls", "F:draw", [31]))
    g.add_edge(Edge("F:draw", "calls", "X:vk", [45]))
    return g.finalize()


def _tree(vault: Path) -> set[str]:
    return {p.relative_to(vault).as_posix() for p in vault.rglob("*") if p.is_file()}


def test_layout(tmp_path: Path):
    write_vault(_graph(), tmp_path)
    assert _tree(tmp_path) == {
        ".obsidian/graph.json",
        ".code_tograph/canvas.json",
        "overview/Call flow.canvas",
        "overview/Lambdas by owner.canvas",
        "code_tograph.html",
        "graph.json",
        "index.md",
        "code/cpp/FrameRenderer/FrameRenderer.md",
        "code/cpp/FrameRenderer/FrameRenderer.init.md",
        "code/cpp/FrameRenderer/FrameRenderer.draw.md",
        "code/cpp/FrameRenderer/FrameRenderer.init.addPass(Shadow).md",
        "code/cpp/Buffer/Buffer.md",
        "code/cpp/Buffer/Buffer.create(int).md",
        "code/cpp/Buffer/Buffer.create(float).md",
        "code/cpp/_free/main.md",
        "code/external/vulkan/vkCmdDraw.md",
        "modules/(root) (module).md",  # src/fr.cpp, src/b.cpp, src/main.cpp: right under src/
    }


def test_function_note_text(tmp_path: Path):
    write_vault(_graph(), tmp_path, diagrams=DiagramOptions(enabled=False))
    text = (tmp_path / "code/cpp/FrameRenderer/FrameRenderer.init.md").read_text(encoding="utf-8")
    assert text == f"""---
code_tograph: generated
id: "F:init"
kind: function
lang: cpp
file: src/fr.cpp
line: 21
signature: "void FrameRenderer::init(VulkanContext *)"
tags: [cpp, FrameRenderer]
---
# FrameRenderer::init

`void FrameRenderer::init(VulkanContext *)`

[open in VS Code](vscode://file/D:/Proj/src/fr.cpp:21) · `src/fr.cpp` L21-40 · module [[(root) (module)|(root)]] · class [[FrameRenderer]]

## Calls (in order)
1. [[Buffer.create(int)]] - L25, L27
2. [[Buffer.create(float)]] - L26
3. [[FrameRenderer.init.addPass(Shadow)]] (lambda) - L30

## Called by
- [[main]] - main.cpp L4

{MARKER}

## My notes

"""


def test_lambda_and_external_notes(tmp_path: Path):
    write_vault(_graph(), tmp_path)
    lam = (tmp_path / "code/cpp/FrameRenderer/FrameRenderer.init.addPass(Shadow).md").read_text(encoding="utf-8")
    assert "Defined in [[FrameRenderer.init]] - L30" in lam
    assert "1. [[FrameRenderer.draw]] - L31" in lam
    ext = (tmp_path / "code/external/vulkan/vkCmdDraw.md").read_text(encoding="utf-8")
    assert "tags: [external, vulkan]" in ext
    assert "- [[FrameRenderer.draw]] - fr.cpp L45" in ext
    cls = (tmp_path / "code/cpp/FrameRenderer/FrameRenderer.md").read_text(encoding="utf-8")
    assert cls.index("[[FrameRenderer.init]]") < cls.index("[[FrameRenderer.draw]]")
    index = (tmp_path / "index.md").read_text(encoding="utf-8")
    assert "abc1234" in index and "[[main]]" in index


def test_user_section_survives_and_orphans(tmp_path: Path):
    g = _graph()
    write_vault(g, tmp_path)
    note = tmp_path / "code/cpp/FrameRenderer/FrameRenderer.draw.md"
    note.write_text(note.read_text(encoding="utf-8") + "draw is called once per frame\n", encoding="utf-8")
    write_vault(g, tmp_path)
    assert note.read_text(encoding="utf-8").endswith("draw is called once per frame\n")

    # function removed -> note with user text goes to _orphaned/, others are deleted
    del g.nodes["F:draw"]
    del g.nodes["F:main"]
    g.edges = {k: e for k, e in g.edges.items() if "F:draw" not in k and "F:main" not in k}
    r = write_vault(g, tmp_path)
    assert not note.exists()
    orphan = tmp_path / "_orphaned/FrameRenderer.draw.md"
    assert orphan.exists() and "draw is called once per frame" in orphan.read_text(encoding="utf-8")
    assert "code_tograph: orphaned" in orphan.read_text(encoding="utf-8")
    assert not (tmp_path / "code/cpp/_free/main.md").exists()
    assert not (tmp_path / "code/cpp/_free").exists()
    assert r.orphaned == 1 and r.deleted == 1


def test_user_section_follows_renamed_note(tmp_path: Path):
    g = _graph()
    write_vault(g, tmp_path)
    note = tmp_path / "code/cpp/Buffer/Buffer.create(int).md"
    note.write_text(note.read_text(encoding="utf-8") + "int overload\n", encoding="utf-8")
    # float overload disappears -> int one is no longer an overload, note renamed
    del g.nodes["F:cf"]
    g.edges = {k: e for k, e in g.edges.items() if "F:cf" not in k}
    write_vault(g, tmp_path)
    renamed = tmp_path / "code/cpp/Buffer/Buffer.create.md"
    assert renamed.read_text(encoding="utf-8").endswith("int overload\n")
    assert not note.exists()
    assert not (tmp_path / "_orphaned").exists()


def test_unchanged_notes_not_rewritten(tmp_path: Path):
    write_vault(_graph(), tmp_path)
    r = write_vault(_graph(), tmp_path)
    assert r.written == 0 and r.unchanged > 0


def test_hand_written_notes_untouched(tmp_path: Path):
    mine = tmp_path / "code/cpp/mine.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("# my own note\n", encoding="utf-8")
    (tmp_path / ".obsidian").mkdir()
    (tmp_path / ".obsidian/graph.json").write_text("{}", encoding="utf-8")
    write_vault(_graph(), tmp_path)
    assert mine.read_text(encoding="utf-8") == "# my own note\n"
    assert (tmp_path / ".obsidian/graph.json").read_text(encoding="utf-8") == "{}"


def test_long_names_are_capped_and_unique(tmp_path: Path):
    from code_tograph.vault_writer import MAX_NAME, note_paths
    g = Graph()
    long = "very_long_function_name_" * 10
    for i in range(2):
        g.add_node(Node(f"F{i}", "function", long, "src/a.cpp", i + 1,
                        attrs={"qualified": long, "params": [f"Type{i}" * 30], "lang": "cpp"}))
    paths = note_paths(g.finalize())
    names = [p.rsplit("/", 1)[1] for p in paths.values()]
    assert len(set(names)) == 2
    assert all(len(n) <= MAX_NAME for n in names)
    write_vault(g, tmp_path)


def _with_formula() -> Graph:
    g = _graph()
    g.add_node(Node("math:fresnel", "formula", "Fresnel", "src/b.cpp", 3, 5,
                    attrs={"title": "Fresnel (Schlick)", "latex": "F = F_0 + (1 - F_0)(1 - \\cos\\theta)^5",
                           "defined_at": "src/b.cpp:3", "vars": {"F_0": "reflectance", "\\theta": "angle"},
                           "var_code": {"F_0": "F0"}}))
    g.add_edge(Edge("F:ci", "implements", "math:fresnel", [3]))
    g.add_edge(Edge("F:draw", "uses_formula", "math:fresnel", [44]))
    return g.finalize()


def test_function_note_shows_the_formula_inline(tmp_path: Path):
    write_vault(_with_formula(), tmp_path / "v")
    note = next((tmp_path / "v").rglob("Buffer.create(int).md")).read_text(encoding="utf-8")
    assert "> [!math]- implements [[fresnel|Fresnel (Schlick)]]" in note
    assert "> $$\n> F = F_0 + (1 - F_0)(1 - \\cos\\theta)^5\n> $$" in note
    assert "> - $F_0$ (`F0`): reflectance" in note and "> - $\\theta$: angle" in note
    used = next((tmp_path / "v").rglob("FrameRenderer.draw.md")).read_text(encoding="utf-8")
    assert "> [!math]- uses [[fresnel|Fresnel (Schlick)]]" in used
    formula = next((tmp_path / "v").rglob("fresnel.md")).read_text(encoding="utf-8")
    assert "- $F_0$ (`F0`): reflectance" in formula


def test_user_section_survives_a_bom(tmp_path: Path):
    # U3: some Windows editors save with a UTF-8 BOM
    g = _graph()
    write_vault(g, tmp_path)
    note = tmp_path / "code/cpp/FrameRenderer/FrameRenderer.draw.md"
    note.write_text(note.read_text(encoding="utf-8") + "draw is called once per frame\n", encoding="utf-8-sig")
    r = write_vault(g, tmp_path)
    assert note.read_text(encoding="utf-8").endswith("draw is called once per frame\n")
    assert not (tmp_path / "_orphaned").exists()


def test_an_unrecognised_file_in_the_way_is_moved_not_overwritten(tmp_path: Path):
    g = _graph()
    note = tmp_path / "code/cpp/FrameRenderer/FrameRenderer.draw.md"
    note.parent.mkdir(parents=True)
    note.write_text("# my own draw notes\n", encoding="utf-8")
    r = write_vault(g, tmp_path)
    assert MARKER in note.read_text(encoding="utf-8")  # the generated note is written
    kept = tmp_path / "_orphaned/FrameRenderer.draw.md"
    assert kept.read_text(encoding="utf-8") == "# my own draw notes\n"
    assert r.orphaned == 1
    assert write_vault(g, tmp_path).orphaned == 0


def test_an_interrupted_write_leaves_the_old_file(tmp_path: Path, monkeypatch):
    # U9: graph.json cut short by Ctrl-C / power loss broke every query
    import os
    from code_tograph.fileio import write_atomic
    p = tmp_path / "graph.json"
    write_atomic(p, "old")

    def boom(src, dst):
        raise OSError("interrupted")
    monkeypatch.setattr(os, "replace", boom)
    try:
        write_atomic(p, "new")
    except OSError:
        pass
    assert p.read_text(encoding="utf-8") == "old"
    assert [x.name for x in tmp_path.iterdir()] == ["graph.json"]  # no temp file left
