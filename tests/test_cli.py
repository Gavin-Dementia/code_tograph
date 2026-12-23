from pathlib import Path

from code_tograph.__main__ import main
from code_tograph.model import Graph


def test_cli_end_to_end(cpp_project: Path, tmp_path: Path, capsys):
    vault = tmp_path / "vault"
    rc = main(["--build-dir", str(cpp_project / "build"), "--root", str(cpp_project),
               "--vault", str(vault), "-j", "1"])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "2 TUs parsed / 0 cached" in out
    note = vault / "code/cpp/FrameRenderer/FrameRenderer.init.md"
    text = note.read_text(encoding="utf-8")
    assert "[[FrameRenderer.init.addPass(ShadowPass)]] (lambda)" in text
    assert "[[Buffer.create(int)]]" in text
    assert "1 formulas" in out
    formula = (vault / "formulas/double.md").read_text(encoding="utf-8")
    assert "$$\ny = 2x\n$$" in formula and "[[twice]]" in formula
    assert "> [!math]- implements [[double|Doubling]]" in (vault / "code/cpp/_free/twice.md").read_text(encoding="utf-8")
    g = Graph.from_json((vault / "graph.json").read_text(encoding="utf-8"))
    assert g.meta["project_root"] == cpp_project.resolve().as_posix()

    rc = main(["--build-dir", str(cpp_project / "build"), "--root", str(cpp_project),
               "--vault", str(vault), "-j", "1"])
    out = capsys.readouterr().out
    assert rc == 0 and "0 TUs parsed / 2 cached" in out and "0 written" in out


def test_cli_missing_compile_commands(tmp_path: Path, capsys):
    rc = main(["--build-dir", str(tmp_path), "--root", str(tmp_path), "--vault", str(tmp_path / "v")])
    assert rc == 2
    assert "CMAKE_EXPORT_COMPILE_COMMANDS" in capsys.readouterr().err


def test_cli_warn_only_never_fails(tmp_path: Path, capsys):
    rc = main(["--build-dir", str(tmp_path), "--root", str(tmp_path), "--vault", str(tmp_path / "v"),
               "--warn-only"])
    assert rc == 0
    assert "vault not updated (exit code 2)" in capsys.readouterr().err


def test_cli_math_errors_exit_5_but_write_vault(cpp_project: Path, tmp_path: Path, capsys):
    ctx = cpp_project / "src/context.cpp"
    ctx.write_text("// @math[double] Again: y = x + x\n" + ctx.read_text())
    vault = tmp_path / "vault"
    rc = main(["--build-dir", str(cpp_project / "build"), "--root", str(cpp_project),
               "--vault", str(vault), "-j", "1"])
    assert rc == 5
    assert "defined twice" in capsys.readouterr().err
    assert (vault / "formulas/double.md").exists()


def test_cli_reads_code_tograph_toml(cpp_project: Path, tmp_path: Path, capsys, monkeypatch):
    (cpp_project / ".code_tograph.toml").write_text(
        'build_dir = "build"\nvault = "../vault-from-toml"\njobs = 1\nonly = ["src/context.cpp"]\n',
        encoding="utf-8")
    monkeypatch.chdir(cpp_project / "src")  # found by walking up
    rc = main([])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "1 TUs parsed" in out
    assert (tmp_path / "vault-from-toml" / "index.md").exists()


def test_cli_without_settings_explains(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main([]) == 2
    assert ".code_tograph.toml" in capsys.readouterr().err


def test_cli_with_glsl(cpp_project: Path, tmp_path: Path, capsys):
    vault = tmp_path / "vault"
    rc = main(["--build-dir", str(cpp_project / "build"), "--root", str(cpp_project),
               "--vault", str(vault), "-j", "1", "--glsl", str(cpp_project / "shaders")])
    cap = capsys.readouterr()
    assert rc == 0, cap.err
    assert "4 shaders" in cap.out and "2 formulas" in cap.out
    assert "quad.vert" not in cap.err  # the array constructor parses
    assert "missing.vert.spv" in cap.err and "src/renderer.cpp:33" in cap.err

    glsl = vault / "code/glsl"
    main_note = (glsl / "mesh.frag/mesh.frag.main.md").read_text(encoding="utf-8")
    assert "lang: glsl" in main_note and "shader [[mesh.frag]]" in main_note
    assert "[[lum(vec3, float)]]" in main_note and "[[lambert]]" in main_note
    hub = (glsl / "mesh.frag/mesh.frag.md").read_text(encoding="utf-8")
    assert "- [[lighting.glsl]]" in hub  # includes
    assert "- [[shaderPath]]" in hub  # loaded by (C++)
    assert "- [[mesh.frag.main]]" in hub
    assert "- loads [[mesh.frag]] - L33" in (vault / "code/cpp/_free/shaderPath.md").read_text(encoding="utf-8")
    assert "[[lambert]]" in (vault / "formulas/lambert-term.md").read_text(encoding="utf-8")


def test_cli_without_glsl_drops_spv_placeholders(cpp_project: Path, tmp_path: Path, capsys):
    vault = tmp_path / "vault"
    assert main(["--build-dir", str(cpp_project / "build"), "--root", str(cpp_project),
                 "--vault", str(vault), "-j", "1"]) == 0
    g = Graph.from_json((vault / "graph.json").read_text(encoding="utf-8"))
    assert not [e for e in g.edges.values() if e.dst.startswith("spv:")]
    assert "3 compiled shader names not linked (no --shaders)" in capsys.readouterr().err


def test_cli_diagram_switches(cpp_project: Path, tmp_path: Path, capsys, monkeypatch):
    (cpp_project / ".code_tograph.toml").write_text(
        'build_dir = "build"\nvault = "../v"\njobs = 1\ndiagrams = false\n', encoding="utf-8")
    monkeypatch.chdir(cpp_project)
    assert main([]) == 0, capsys.readouterr()
    assert not (tmp_path / "v" / "overview").exists()
    # the command line wins over the settings file
    v2 = tmp_path / "v2"
    assert main(["--vault", str(v2), "--diagrams", "--show-trivial"]) == 0
    assert (v2 / "overview" / "Call flow.canvas").exists()
