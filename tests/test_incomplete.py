"""A graph that misses something must say so, and a plain Linux machine must
not miss anything: the compiler's own headers, third-party folders, files
that do not parse, calls inside templates."""
import json
import sys
from pathlib import Path

import pytest

from code_tograph import cpp_extract
from code_tograph.__main__ import main as cli
from code_tograph.cpp_extract import CompileJob, ExtractOptions, _add_builtin_headers, extract
from code_tograph.html_view import build_data
from code_tograph.diagrams import Diagrams
from code_tograph.model import Graph
from code_tograph.query import main as query

MESH = """#include <string>
#include <vector>
struct Mesh { void upload(int n); int count() const; };
void logLine(const std::string& s) { (void)s; }
void Mesh::upload(int n) { logLine("upload " + std::to_string(n)); }
int Mesh::count() const { return 3; }
void build(std::vector<Mesh>& meshes) {
    logLine("start");
    for (auto& m : meshes) m.upload(m.count());
}
"""


def _project(root: Path, files: dict[str, str], build: str = "build") -> Path:
    """Write the files, and a compile_commands.json for the .cpp ones."""
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    b = root / build
    b.mkdir(parents=True, exist_ok=True)
    (b / "compile_commands.json").write_text(json.dumps([
        {"directory": b.as_posix(), "file": (root / f).as_posix(),
         "arguments": ["c++", "-std=c++20", "-c", (root / f).as_posix()]} for f in files if f.endswith(".cpp")]))
    return b


def _build(root: Path, vault: Path, build: str = "build") -> int:
    return cli(["--build-dir", str(root / build), "--root", str(root), "--vault", str(vault), "-j", "1"])


def _q(capsys, vault: Path, *args: str) -> tuple[int, str]:
    capsys.readouterr()
    rc = query(["--graph", str(vault), *args])
    return rc, capsys.readouterr().out


def _graph(vault: Path) -> Graph:
    return Graph.from_json((vault / "graph.json").read_text(encoding="utf-8"))


# ---- the compiler's own headers -------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="needs Visual Studio's or MinGW's headers in the environment")
def test_standard_headers_parse_and_no_call_is_lost(tmp_path: Path):
    b = _project(tmp_path / "p", {"src/mesh.cpp": MESH})
    g, report = extract(b, ExtractOptions(tmp_path / "p"), jobs=1)
    assert report.errors == {} and report.warnings == []
    q = {n.id: n.attrs.get("qualified") for n in g.nodes.values()}
    assert {(q[e.src], q[e.dst]) for e in g.edges.values() if e.relation == "calls"} == {
        ("Mesh::upload", "logLine"), ("build", "logLine"), ("build", "Mesh::upload"), ("build", "Mesh::count")}


@pytest.mark.skipif(sys.platform == "win32", reason="needs Visual Studio's or MinGW's headers in the environment")
def test_common_standard_headers_parse(tmp_path: Path):
    names = ("algorithm array atomic chrono cmath cstdint filesystem fstream functional iostream map memory mutex "
             "optional span sstream string thread tuple unordered_map utility variant vector").split()
    b = _project(tmp_path / "p", {f"src/{n}.cpp": f"#include <{n}>\n" for n in names})
    _, report = extract(b, ExtractOptions(tmp_path / "p"))
    assert {f: e[:3] for f, e in report.errors.items()} == {}


def _jobs(*args: str) -> list[CompileJob]:
    return [CompileJob("/p/a.cpp", "/p", list(args))]


def test_msvc_commands_and_own_choices_are_left_alone(tmp_path: Path, monkeypatch):
    def fail(*_):
        raise AssertionError("must not look for headers")

    monkeypatch.setattr(cpp_extract, "builtin_header_args", fail)
    monkeypatch.setattr(cpp_extract, "_add_macos_sdk", lambda jobs: None)
    opts = ExtractOptions(tmp_path)
    for args in (["--driver-mode=cl", "/std:c++20"], ["-resource-dir=/x"], ["-nostdinc"]):
        jobs = _jobs(*args)
        assert _add_builtin_headers(jobs, opts) == []
        assert jobs[0].args == args
    jobs = _jobs("-O2")
    assert _add_builtin_headers(jobs, ExtractOptions(tmp_path, extra_args=["-resource-dir=/x"])) == []
    assert jobs[0].args == ["-O2"]


def test_macos_commands_get_the_sdk_unless_they_name_one(monkeypatch):
    monkeypatch.setattr(cpp_extract, "_ask", lambda name, flag: "/sdk" if name == "xcrun" else None)
    jobs = _jobs("-O2") + _jobs("-isysroot", "/mine")
    monkeypatch.setattr(cpp_extract, "_lacks", lambda builtin: False)
    cpp_extract._add_macos_sdk(jobs)
    assert [j.args for j in jobs] == [["-O2", "-isysroot", "/sdk"], ["-isysroot", "/mine"]]


def test_clang_headers_come_before_gcc_ones(monkeypatch):
    asked = {"clang": "/clang/18", "gcc": "/gcc/include"}
    monkeypatch.setattr(cpp_extract, "_ask", lambda name, flag: asked.get(name))
    monkeypatch.setattr(cpp_extract, "_finds_builtin_headers", lambda args: bool(args))
    assert cpp_extract.builtin_header_args() == ["-resource-dir=/clang/18"]
    del asked["clang"]
    assert cpp_extract.builtin_header_args() == ["-idirafter", "/gcc/include"]
    del asked["gcc"]
    assert cpp_extract.builtin_header_args() is None


def test_missing_compiler_headers_are_explained(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cpp_extract, "builtin_header_args", lambda: None)
    monkeypatch.setattr(cpp_extract, "_finds_builtin_headers", lambda args: False)
    monkeypatch.setattr(cpp_extract, "_add_macos_sdk", lambda jobs: None)
    jobs = _jobs("-O2")
    warnings = _add_builtin_headers(jobs, ExtractOptions(tmp_path))
    assert len(warnings) == 1 and "install clang" in warnings[0]
    assert jobs[0].args == ["-O2"]


# ---- third-party code -------------------------------------------------------


def test_build_dir_and_third_party_folders_are_not_project_code(tmp_path: Path):
    root = tmp_path / "p"
    src = "int {0}() {{ return 1; }}\n"
    b = _project(root, {"src/a.cpp": src.format("mine"), "external/ui/b.cpp": src.format("theirs"),
                        "my-build/_deps/dep-src/c.cpp": src.format("fetched"),
                        "my-build/gen/d.cpp": src.format("generated"),
                        "my-build2/e.cpp": src.format("alsoMine")}, build="my-build")
    (b / "CMakeCache.txt").write_text("")
    names = lambda **kw: {n.name for n in extract(b, ExtractOptions(root, **kw), jobs=1)[0].nodes.values()}
    assert names(build_dir=b) == {"mine", "alsoMine"}
    # a list of one's own replaces the default names, the build dir stays out
    assert names(build_dir=b, exclude=("src",)) == {"theirs", "alsoMine"}


@pytest.mark.parametrize("build, marks", [(".", ["CMakeCache.txt"]), ("src", ["CMakeCache.txt", "CMakeLists.txt"]),
                                          ("src", [])])
def test_compile_commands_next_to_the_sources_keep_the_project(tmp_path: Path, build: str, marks: list[str]):
    root = tmp_path / "p"
    b = _project(root, {"src/a.cpp": "int mine() { return 1; }\n"}, build=build)
    for m in marks:
        (b / m).write_text("")
    g, _ = extract(b, ExtractOptions(root, build_dir=b), jobs=1)
    assert {n.name for n in g.nodes.values()} == {"mine"}


# ---- saying what is missing -------------------------------------------------

OK = "int helper() { return 1; }\nint user() { return helper(); }\n"
BROKEN = '#include "gone.h"\nint other() { return fromGone(1); }\n'


def test_one_broken_file_is_named_in_every_answer(tmp_path: Path, capsys):
    v = tmp_path / "v"
    _project(tmp_path / "p", {"src/a.cpp": OK, "src/b.cpp": BROKEN})
    assert _build(tmp_path / "p", v) == 0  # half of them, not more
    rc, out = _q(capsys, v, "status")
    assert rc == 0 and "1 of 2 C++ files had parse errors" in out
    assert "src/b.cpp: " in out and "'gone.h' file not found" in out
    rc, out = _q(capsys, v, "callers", "user")
    assert rc == 1 and "(no callers found)" in out and "in the project" not in out
    for cmd in (["callers", "user"], ["callers", "helper"], ["callees", "user"], ["unused"], ["impact", "helper"],
                ["overview"], ["modules"]):
        assert "warning: incomplete graph: 1 of 2" in _q(capsys, v, *cmd)[1], cmd
    assert "incomplete graph" not in _q(capsys, v, "find", "user")[1]
    assert "[!warning] incomplete graph" in (v / "index.md").read_text(encoding="utf-8")
    d = build_data(_graph(v), {}, Diagrams(_graph(v), {}))
    assert d["warn"].startswith("incomplete graph: 1 of 2") and d["warnFiles"][0].startswith("src/b.cpp: ")


def test_mostly_broken_build_fails_but_writes_the_vault(tmp_path: Path, capsys):
    v = tmp_path / "v"
    b = _project(tmp_path / "p", {"src/a.cpp": BROKEN})
    assert _build(tmp_path / "p", v) == 6
    assert "1 of 1 C++ files had parse errors" in capsys.readouterr().err
    assert (v / "graph.json").is_file()
    assert cli(["--build-dir", str(b), "--root", str(tmp_path / "p"), "--vault", str(v), "--warn-only"]) == 0
    assert "vault written" in capsys.readouterr().err


def test_complete_graph_says_nothing_new(tmp_path: Path, capsys):
    v = tmp_path / "v"
    _project(tmp_path / "p", {"src/a.cpp": OK})
    assert _build(tmp_path / "p", v) == 0
    assert "(no callers in the project)" in _q(capsys, v, "callers", "user")[1]
    for cmd in (["status"], ["callers", "helper"], ["unused"]):
        out = _q(capsys, v, *cmd)[1]
        assert "incomplete" not in out and "without a target" not in out
    assert "[!warning]" not in (v / "index.md").read_text(encoding="utf-8")


def test_graph_from_an_older_version_still_answers(tmp_path: Path, capsys):
    v = tmp_path / "v"
    _project(tmp_path / "p", {"src/a.cpp": OK})
    _build(tmp_path / "p", v)
    g = _graph(v)
    del g.meta["parse"], g.meta["unresolved_calls"]
    (v / "graph.json").write_text(g.to_json(), encoding="utf-8")
    assert _q(capsys, v, "status")[0] == 0
    assert _q(capsys, v, "callers", "helper")[0] == 0


def test_template_calls_without_a_target_are_kept(tmp_path: Path, capsys):
    v = tmp_path / "v"
    header = ("#pragma once\nstruct Vk { void draw() {} void idle() {} };\n"
              "template <typename T> void run(T& t) {\n    t.draw();\n}\n")
    use = '#include "run.h"\nvoid {0}() {{ Vk v; run(v); }}\n'
    _project(tmp_path / "p", {"src/run.h": header, "src/a.cpp": use.format("a"), "src/b.cpp": use.format("b")})
    assert _build(tmp_path / "p", v) == 0
    assert _graph(v).meta["unresolved_calls"] == [["draw", "src/run.h:4"]]  # once, though two files see it
    out = _q(capsys, v, "callers", "Vk::draw")[1]
    assert "maybe also at src/run.h:4" in out and "(no callers found)" in out
    assert "(no callers in the project)" in _q(capsys, v, "callers", "Vk::idle")[1]
    assert "1 call without a target" in _q(capsys, v, "status")[1]
