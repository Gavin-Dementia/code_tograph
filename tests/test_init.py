import io
from pathlib import Path

from code_tograph.init_cmd import main


def _cache(d: Path, generator: str, export: str = "OFF", db: bool = False) -> None:
    d.mkdir(parents=True)
    (d / "CMakeCache.txt").write_text(
        f"CMAKE_GENERATOR:INTERNAL={generator}\nCMAKE_EXPORT_COMPILE_COMMANDS:BOOL={export}\n", encoding="utf-8")
    if db:
        (d / "compile_commands.json").write_text("[]", encoding="utf-8")


def _run(root: Path, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    return main(["--root", str(root), *args], out=out), out.getvalue()


def test_only_visual_studio_build(tmp_path: Path):
    _cache(tmp_path / "build", "Visual Studio 17 2022")
    rc, out = _run(tmp_path)
    assert rc == 2
    assert "generator cannot export" in out and "cmake -S . -B build-ninja -G Ninja" in out


def test_ninja_without_export_lists_the_ways(tmp_path: Path):
    _cache(tmp_path / "build", "Visual Studio 17 2022")
    _cache(tmp_path / "out" / "build" / "x64-Debug", "Ninja")
    rc, out = _run(tmp_path)
    assert rc == 2 and "export off" in out
    assert "set(CMAKE_EXPORT_COMPILE_COMMANDS ON)" in out and "CMakePresets.json" in out
    assert "-B out/build/x64-Debug" in out


def test_ready_build_suggests_and_writes_settings(tmp_path: Path):
    _cache(tmp_path / "build", "Visual Studio 17 2022")
    _cache(tmp_path / "out" / "build" / "x64-Debug", "Ninja", "ON", db=True)
    (tmp_path / "shaders" / "common").mkdir(parents=True)
    (tmp_path / "shaders" / "mesh.frag").write_text("void main(){}", encoding="utf-8")
    (tmp_path / "shaders" / "common" / "l.glsl").write_text("", encoding="utf-8")
    rc, out = _run(tmp_path)
    assert rc == 0 and "ready" in out
    assert 'build_dir = "out/build/x64-Debug"' in out and 'glsl      = ["shaders"]' in out
    assert not (tmp_path / ".code_tograph.toml").exists()  # only with --write
    rc, out = _run(tmp_path, "--write")
    text = (tmp_path / ".code_tograph.toml").read_text(encoding="utf-8")
    assert 'build_dir = "out/build/x64-Debug"' in text and f'vault     = "../{tmp_path.name}-vault"' in text
    rc, out = _run(tmp_path, "--write")
    assert "already exists" in out  # never overwritten


def test_a_shader_folder_per_demo_becomes_their_common_folders(tmp_path: Path):
    _cache(tmp_path / "build", "Ninja", "ON", db=True)
    for i in range(6):
        d = tmp_path / "src" / f"demo{i}"
        d.mkdir(parents=True)
        (d / "box.vs").write_text("void main(){}", encoding="utf-8")
    (tmp_path / "extra").mkdir()
    (tmp_path / "extra" / "a.frag").write_text("void main(){}", encoding="utf-8")
    rc, out = _run(tmp_path)
    assert rc == 0 and 'glsl      = ["extra", "src"]' in out
