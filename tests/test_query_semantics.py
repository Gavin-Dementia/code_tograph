"""Query output semantics: path through lambda definitions, impact of a
registrar, exit codes, and settings written for another version."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

from code_tograph import __version__
from code_tograph.config import load_config
from code_tograph.html_view import render_html
from code_tograph.model import Edge, Node
from code_tograph.query import main as query
from code_tograph.vault_writer import write_vault
from tests.test_html_view import _data
from tests.test_vault_writer import _graph


def _registry_graph():
    """main -> init defines a pass lambda (registered with FrameGraph::addPass);
    main -> loop -> execute runs it (inferred dispatch)."""
    g = _graph()
    for nid, q, line in (("F:add", "FrameGraph::addPass", 60), ("F:exec", "FrameGraph::execute", 70),
                         ("F:loop", "loop", 80)):
        g.add_node(Node(nid, "function", q.split("::")[-1], "src/fg.cpp", line, line + 5,
                        attrs={"qualified": q, "signature": f"void {q}()", "lang": "cpp"}))
    g.nodes["L:1"].attrs["registered_by"] = "FrameGraph::addPass"
    g.add_edge(Edge("F:init", "calls", "F:add", [29]))
    g.add_edge(Edge("F:main", "calls", "F:loop", [6]))
    g.add_edge(Edge("F:loop", "calls", "F:exec", [82]))
    g.add_edge(Edge("F:exec", "dispatches", "L:1", attrs={"via": "FrameGraph::addPass"}))
    return g.finalize()


def _q(capsys, vault: Path, *args: str) -> tuple[int, str]:
    capsys.readouterr()
    rc = query(["--graph", str(vault), *args])
    return rc, capsys.readouterr().out


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    write_vault(_registry_graph(), tmp_path)
    return tmp_path


def test_path_marks_lambda_definitions_and_shows_how_it_runs(capsys, vault):
    rc, out = _q(capsys, vault, "path", "main", "FrameRenderer::init/addPass(Shadow)")
    assert rc == 0
    lines = out.splitlines()
    assert lines[0] == ("main -> FrameRenderer::init (L4) -> FrameRenderer::init / addPass(Shadow) "
                        "(defines lambda, L30)")
    assert lines[1] == "runs through (calls and inferred dispatch only):"
    assert lines[2] == ("  main -> loop (L6) -> FrameGraph::execute (L82) -> "
                        "FrameRenderer::init / addPass(Shadow) (via registry)")
    rc, out = _q(capsys, vault, "path", "main", "FrameRenderer::init/addPass(Shadow)", "--calls-only")
    assert rc == 0 and "defines lambda" not in out and "runs through" not in out
    assert out.startswith("main -> loop (L6)")


def test_path_without_a_run_chain_says_so(capsys, vault):
    rc, out = _q(capsys, vault, "path", "FrameRenderer::init", "FrameRenderer::draw")
    assert rc == 0
    assert "(defines lambda, L30)" in out and "created there, not run there" in out
    rc, out = _q(capsys, vault, "path", "FrameRenderer::init", "FrameRenderer::draw", "--calls-only")
    assert rc == 1 and "no path through calls / inferred dispatch" in out


def test_impact_of_registrar_and_dispatcher(capsys, vault):
    rc, out = _q(capsys, vault, "impact", "FrameGraph::addPass")
    assert rc == 0
    assert "registered through it (1;" in out
    assert "FrameRenderer::init / addPass(Shadow)  src/fr.cpp:30  [run by FrameGraph::execute, inferred]" in out
    rc, out = _q(capsys, vault, "impact", "FrameGraph::execute")
    assert "runs through the registry (1, inferred):" in out and "addPass(Shadow)" in out


def test_exit_codes_for_empty_answers(capsys, vault):
    assert _q(capsys, vault, "callers", "main")[0] == 1          # nobody calls main
    assert _q(capsys, vault, "callees", "Buffer.create(int)")[0] == 1
    assert _q(capsys, vault, "flow", "Buffer.create(int)")[0] == 1
    assert _q(capsys, vault, "impact", "main")[0] == 1
    assert _q(capsys, vault, "math")[0] == 1
    assert _q(capsys, vault, "find", "zzz")[0] == 1
    assert _q(capsys, vault, "callers", "FrameRenderer::init")[0] == 0
    assert _q(capsys, vault, "callers", "nope")[0] == 2
    assert _q(capsys, vault, "unused")[0] == 0


def test_members_singular(capsys, vault):
    rc, out = _q(capsys, vault, "members", "FrameRenderer")
    assert "FrameRenderer::init  src/fr.cpp:21  (1 caller)" in out


def _toml(d: Path, extra: str) -> Path:
    p = d / ".code_tograph.toml"
    p.write_text(f'build_dir = "build"\nvault = "v"\n{extra}', encoding="utf-8")
    return p


def test_unknown_keys_are_ignored_with_a_warning(tmp_path):
    cfg = load_config(_toml(tmp_path, 'foo = 1\n[[dispatch]]\nregistrar = "A::r"\ndispatcher = "A::x"\nbar = 2\n'))
    assert cfg.vault == (tmp_path / "v").resolve()
    assert len(cfg.dispatch) == 1
    text = " ".join(cfg.warnings)
    assert "ignoring unknown keys ['foo']" in text and "/plugin marketplace update code-tograph" in text
    assert "dispatch rule 1: unknown keys ['bar'] ignored" in text


def test_requires(tmp_path):
    assert load_config(_toml(tmp_path, f'requires = ">={__version__}"\n')).warnings == []
    with pytest.raises(ValueError, match=r"need code_tograph >= 99\.0, this is .*marketplace update"):
        load_config(_toml(tmp_path, 'requires = ">=99.0"\n'))
    with pytest.raises(ValueError, match="expected a version"):
        load_config(_toml(tmp_path, 'requires = "latest"\n'))


def _run(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", *args], cwd=cwd, capture_output=True, text=True,
                          env={"PYTHONPATH": str(Path(__file__).resolve().parent.parent), "SYSTEMROOT": "C:\\Windows",
                               "PATH": ""})


def test_query_and_build_report_settings_errors_alike(tmp_path):
    _toml(tmp_path, 'requires = ">=99.0"\n')
    q = _run(tmp_path, "code_tograph.query", "status")
    b = _run(tmp_path, "code_tograph")
    for r in (q, b):
        assert r.returncode == 2, r.stderr
        assert "Traceback" not in r.stderr
        assert r.stderr.startswith("code_tograph: ") and "need code_tograph >= 99.0" in r.stderr


def test_query_warns_on_unknown_keys_and_still_answers(tmp_path):
    write_vault(_registry_graph(), tmp_path / "v")
    _toml(tmp_path, "foo = 1\n")
    r = _run(tmp_path, "code_tograph.query", "callers", "FrameRenderer::init")
    assert r.returncode == 0 and "<- main" in r.stdout
    assert "code_tograph: warning:" in r.stderr and "'foo'" in r.stderr


def test_viewer_sidebar_items_get_no_stray_label():
    # Array.map passes (item, index): itemHtml must not get the index as its
    # "why" argument, or entry points / classes are labelled implicit / unused?
    js = re.findall(r"<script>(.*?)</script>", render_html(_data(_graph())), re.S)[-1]
    assert not re.search(r"\.map\(itemHtml\)", js)
    assert "ids.map(i => itemHtml(i))" in js

