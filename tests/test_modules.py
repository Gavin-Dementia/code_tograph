import json
from pathlib import Path

from code_tograph.model import Edge, Graph, Node
from code_tograph.modules import build_modules, canvas, change_counts, changed_label, layers, module_of
from code_tograph.query import main as query
from code_tograph.vault_writer import write_vault


def test_module_of():
    assert module_of("src/vulkan/frame/FrameRenderer.cpp") == "vulkan/frame"
    assert module_of("include/vulkan/frame/FrameRenderer.h") == "vulkan/frame"
    assert module_of("src/vulkan/frame/deep/x.cpp") == "vulkan/frame"
    assert module_of("src/vulkan/frame/deep/x.cpp", depth=3) == "vulkan/frame/deep"
    assert module_of("src/main.cpp") == "(root)"
    assert module_of("shaders/common/pbr.glsl") == "shaders/common"
    assert module_of("main.cpp") == "(root)"
    assert module_of("C:/sdk/include/vulkan.h") is None
    assert module_of(None) is None


def _graph() -> Graph:
    g = Graph(meta={"project_root": "D:/P"})

    def fn(nid, q, file):
        g.add_node(Node(nid, "function", q.split("::")[-1], file, 1, 3, attrs={"qualified": q, "params": []}))

    fn("app", "App::run", "src/core/App.cpp")
    fn("draw", "Renderer::draw", "src/vulkan/frame/Renderer.cpp")
    fn("dev", "Device::get", "src/vulkan/device/Device.cpp")
    fn("dev2", "Device::create", "src/vulkan/device/Device.cpp")
    g.add_node(Node("shader:shaders/a.frag", "shader", "a.frag", "shaders/a.frag", 1))
    g.add_edge(Edge("app", "calls", "draw", [2]))
    g.add_edge(Edge("draw", "calls", "dev", [2]))
    g.add_edge(Edge("draw", "calls", "dev2", [3]))
    g.add_edge(Edge("app", "calls", "dev", [3]))
    g.add_edge(Edge("draw", "loads_shader", "shader:shaders/a.frag", [2]))
    return g.finalize()


def test_dependencies_and_layers():
    mods, of = build_modules(_graph())
    assert set(mods) == {"core", "vulkan/frame", "vulkan/device", "shaders"}
    assert mods["vulkan/frame"].uses == {"vulkan/device": 2, "shaders": 1}
    assert mods["vulkan/device"].used_by == {"vulkan/frame": 2, "core": 1}
    assert mods["vulkan/device"].entry == {"dev": 2, "dev2": 1}
    assert layers(mods) == [["core"], ["vulkan/frame"], ["shaders", "vulkan/device"]]
    board = json.loads(canvas(mods))
    assert len(board["nodes"]) == 4 and {e["label"] for e in board["edges"]} == {"1", "2"}
    assert any("[[vulkan.frame (module)|vulkan/frame]]" in n["text"] for n in board["nodes"])


def test_module_notes_and_query(tmp_path: Path, capsys):
    g = _graph()
    write_vault(g, tmp_path / "v")
    note = (tmp_path / "v" / "modules" / "vulkan.device (module).md").read_text(encoding="utf-8")
    assert "## Used by\n- [[vulkan.frame (module)|vulkan/frame]] - 2 calls\n- [[core (module)|core]] - 1 call" in note
    assert "## Called from other modules\n- [[Device.get]] - 2" in note
    assert "`src/vulkan/device/Device.cpp`" in note
    assert (tmp_path / "v" / "overview" / "Modules.canvas").is_file()
    fn = next((tmp_path / "v").rglob("Device.get.md")).read_text(encoding="utf-8")
    assert "module [[vulkan.device (module)|vulkan/device]]" in fn
    index = (tmp_path / "v" / "index.md").read_text(encoding="utf-8")
    assert "## Modules (folders)" in index

    capsys.readouterr()
    assert query(["--graph", str(tmp_path / "v"), "modules", "--entry"]) == 0
    out = capsys.readouterr().out
    assert "4 modules" in out
    assert "vulkan/frame  (1 fn)\n  -> vulkan/device 2\n  loads: shaders 1\n  <- core 1" in out
    assert "called from outside: Device::get 2, Device::create 1" in out


_REC = {"mode": "build", "base": "previous build", "items": [
    {"id": "dev", "status": "modified", "name": "Device::get", "file": "src/vulkan/device/Device.cpp", "line": 1},
    {"id": "old", "status": "removed", "name": "Device::reset", "file": "src/vulkan/device/Device.cpp", "line": 9},
    {"id": "draw", "status": "added", "name": "Renderer::draw", "file": "src/vulkan/frame/Renderer.cpp", "line": 1},
]}


def test_change_counts_and_label():
    mods, of = build_modules(_graph())
    c = change_counts(_REC, of)
    assert c == {"vulkan/device": {"modified": 1, "removed": 1}, "vulkan/frame": {"added": 1}}
    assert changed_label(c["vulkan/device"]) == "2 changed (1 modified, 1 removed)"
    assert changed_label(c["vulkan/frame"]) == "1 added"
    assert changed_label(change_counts({"items": [_REC["items"][0]]}, of)["vulkan/device"]) == "1 modified"
    assert changed_label(None) == ""
    board = json.loads(canvas(mods, changed=c))
    red = [n for n in board["nodes"] if n.get("color") == "1"]
    assert len(red) == 2 and any("**2 changed (1 modified, 1 removed)**" in n["text"] for n in red)


def test_changed_modules_in_vault_and_query(tmp_path: Path, capsys):
    g = _graph()
    g.meta["changes"] = _REC
    write_vault(g, tmp_path / "v")
    note = (tmp_path / "v" / "modules" / "vulkan.device (module).md").read_text(encoding="utf-8")
    assert "tags: [module, changed]" in note
    assert "> [!warning] 2 changed (1 modified, 1 removed) since previous build" in note
    assert "- `Device::reset` (removed, was in `src/vulkan/device/Device.cpp`)" in note
    core = (tmp_path / "v" / "modules" / "core (module).md").read_text(encoding="utf-8")
    assert "changed" not in core
    index = (tmp_path / "v" / "index.md").read_text(encoding="utf-8")
    assert "[[vulkan.device (module)|vulkan/device]] - 2 functions - **2 changed (1 modified, 1 removed)**" in index
    capsys.readouterr()
    assert query(["--graph", str(tmp_path / "v"), "modules"]) == 0
    out = capsys.readouterr().out
    assert "vulkan/device  (2 fn)  [2 changed (1 modified, 1 removed)]" in out
    assert "core  (1 fn)\n" in out


def test_big_module_split_by_file_name():
    g = Graph(meta={"project_root": "D:/P"})
    for k in range(50):
        g.add_node(Node(f"a{k}", "function", f"a{k}", "include/big/Context.h", k + 1, k + 1, attrs={"qualified": f"Ctx::a{k}"}))
    for k in range(5):
        g.add_node(Node(f"c{k}", "function", f"c{k}", "src/big/Context.cpp", k + 1, k + 1, attrs={"qualified": f"Ctx::c{k}"}))
    for k in range(12):
        g.add_node(Node(f"s{k}", "function", f"s{k}", "include/big/Settings.h", k + 1, k + 1, attrs={"qualified": f"S::s{k}"}))
    g.add_node(Node("d", "function", "d", "src/big/sub/Deep.cpp", 1, 1, attrs={"qualified": "d"}))
    g.add_node(Node("small", "function", "small", "src/tiny/A.cpp", 1, 1, attrs={"qualified": "small"}))
    g.add_node(Node("small2", "function", "small2", "src/tiny/B.cpp", 1, 1, attrs={"qualified": "small2"}))
    g.add_edge(Edge("a0", "calls", "s0", [1]))
    mods, of = build_modules(g.finalize())
    assert set(mods) == {"big/Context", "big/Settings", "big/sub", "tiny"}
    assert len(mods["big/Context"].functions) == 55 and mods["big/Context"].uses == {"big/Settings": 1}
    rec = {"items": [{"id": "gone", "status": "removed", "name": "Ctx::z", "file": "src/big/Context.cpp"}]}
    assert change_counts(rec, of, mods) == {"big/Context": {"removed": 1}}


# --- S5 -----------------------------------------------------------------------

def test_files_at_the_top_of_a_source_root_are_the_root_module():
    assert module_of("src/main.cpp") == "(root)"
    assert module_of("include/config.h") == "(root)"


def test_shader_loads_are_counted_apart_from_calls():
    mods, _ = build_modules(_graph())
    assert mods["vulkan/frame"].loads == {"shaders": 1}
    assert mods["shaders"].loaded_by == {"vulkan/frame": 1}
    assert mods["vulkan/device"].loads == {}


def test_modules_query_separates_loads_and_marks_file_modules(tmp_path: Path, capsys):
    from code_tograph.modules import edge_words
    assert edge_words(2, 0) == "2 calls" and edge_words(0, 1) == "1 shader load"
    assert edge_words(1, 3) == "1 call, 3 shader loads"
    g = _graph()
    write_vault(g, tmp_path / "v")
    capsys.readouterr()
    assert query(["--graph", str(tmp_path / "v"), "modules", "--entry"]) == 0
    out = capsys.readouterr().out
    assert "vulkan/frame  (1 fn)\n  -> vulkan/device 2\n  loads: shaders 1\n  <- core 1" in out
    assert "shaders  (1 shader)\n  <- loaded by vulkan/frame 1\n  loaded from outside: a.frag 1" in out
    note = (tmp_path / "v" / "modules" / "vulkan.frame (module).md").read_text(encoding="utf-8")
    assert "[[shaders (module)|shaders]] - 1 shader load" in note


def _cycle_graph() -> Graph:
    g = _graph()
    g.add_node(Node("back", "function", "back", "src/vulkan/device/Device.cpp", 5, 6, attrs={"qualified": "Device::back"}))
    g.add_edge(Edge("back", "calls", "app", [5]))
    return g.finalize()


def test_modules_query_lists_cycles_and_truncation(tmp_path: Path, capsys):
    write_vault(_cycle_graph(), tmp_path / "v")
    capsys.readouterr()
    assert query(["--graph", str(tmp_path / "v"), "modules", "--entry", "--top", "1"]) == 0
    out = capsys.readouterr().out
    assert "called from outside: Device::get 2, ... 1 more" in out
    assert "cycles (modules calling each other): core -> vulkan/device 1, back 1" in out


def test_modules_query_marks_split_file_modules(tmp_path: Path, capsys):
    g = Graph(meta={"project_root": "D:/P"})
    for k in range(61):
        g.add_node(Node(f"a{k}", "function", f"a{k}", "include/big/Context.h", k + 1, k + 1, attrs={"qualified": f"C::a{k}"}))
    g.add_node(Node("s", "function", "s", "include/big/Settings.h", 1, 1, attrs={"qualified": "S::s"}))
    g.add_edge(Edge("a0", "calls", "s", [1]))
    write_vault(g.finalize(), tmp_path / "v")
    capsys.readouterr()
    assert query(["--graph", str(tmp_path / "v"), "modules"]) == 0
    out = capsys.readouterr().out
    assert "big/Context.*  (61 fn)\n  -> big/Settings.* 1" in out
    assert "X.* = files X.h / X.cpp split off a large folder" in out


def test_cycles_put_the_heavier_direction_first():
    from code_tograph.modules import cycles
    g = _graph()
    g.add_node(Node("b", "function", "b", "src/vulkan/device/Device.cpp", 10, 10, attrs={"qualified": "Device::b"}))
    g.add_edge(Edge("b", "calls", "draw", [10]))
    mods, _ = build_modules(g.finalize())
    # frame -> device 2 calls, device -> frame 1: the heavier one first, whatever the names' order
    assert cycles(mods) == [("vulkan/frame", "vulkan/device", 2, 1)]
