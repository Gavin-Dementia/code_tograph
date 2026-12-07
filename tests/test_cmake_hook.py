"""The CMake hook, on a real configure + build (Ninja + MSVC on
Windows). Skipped when no toolchain is available."""
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from .conftest import FIXTURES

REPO = Path(__file__).resolve().parent.parent


def _msvc_env() -> dict[str, str] | None:
    vswhere = Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / \
        "Microsoft Visual Studio/Installer/vswhere.exe"
    if not vswhere.exists():
        return None
    inst = subprocess.run([str(vswhere), "-latest", "-prerelease", "-products", "*",
                           "-property", "installationPath"],
                          capture_output=True, text=True).stdout.strip()
    vcvars = Path(inst) / "VC/Auxiliary/Build/vcvars64.bat"
    if not inst or not vcvars.exists():
        return None
    out = subprocess.run(f'cmd /c ""{vcvars}" >nul && set"', capture_output=True, text=True, shell=True).stdout
    env = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    return env if "INCLUDE" in env else None


@pytest.fixture(scope="session")
def toolchain_env() -> dict[str, str]:
    env = _msvc_env() if os.name == "nt" else dict(os.environ)
    if env is None:
        pytest.skip("no MSVC developer environment")
    path = env.get("PATH") or env.get("Path", "")
    for tool in ("cmake", "ninja"):
        if shutil.which(tool, path=path) is None:
            pytest.skip(f"{tool} not found")
    return env


def _configure(src: Path, build: Path, env, *defs: str) -> subprocess.CompletedProcess:
    return subprocess.run(["cmake", "-S", str(src), "-B", str(build), "-G", "Ninja", *defs],
                          capture_output=True, text=True, env=env)


def _build(build: Path, env, target: str | None = None) -> subprocess.CompletedProcess:
    cmd = ["cmake", "--build", str(build)] + (["--target", target] if target else [])
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


@pytest.fixture
def cmake_src(tmp_path: Path) -> Path:
    src = tmp_path / "proj"
    shutil.copytree(FIXTURES / "cmake_proj", src)
    return src


def test_without_code_tograph_dir_builds_as_before(cmake_src: Path, tmp_path: Path, toolchain_env):
    build = tmp_path / "b"
    r = _configure(cmake_src, build, toolchain_env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "code_tograph: target" not in r.stdout
    assert _build(build, toolchain_env).returncode == 0
    r = _build(build, toolchain_env, "code_tograph")
    assert r.returncode != 0  # no such target


def test_code_tograph_target_writes_vault_and_reuses_cache(cmake_src: Path, tmp_path: Path, toolchain_env):
    build, vault = tmp_path / "b", tmp_path / "vault"
    r = _configure(cmake_src, build, toolchain_env,
                   f"-DCODE_TOGRAPH_DIR={REPO.as_posix()}", f"-DCODE_TOGRAPH_VAULT={vault.as_posix()}")
    assert r.returncode == 0, r.stdout + r.stderr
    r = _build(build, toolchain_env, "code_tograph")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "2 TUs parsed / 0 cached" in r.stdout
    assert (build / "app.exe").exists() or (build / "app").exists()  # TARGETS app built first
    main_note = (vault / "code/cpp/_free/main.md").read_text(encoding="utf-8")
    assert "[[helper]]" in main_note

    # touch one .cpp, rebuild: only that TU is parsed again
    time.sleep(0.05)
    lib = cmake_src / "src/lib.cpp"
    lib.write_text(lib.read_text() + "\n// touched\n")
    r = _build(build, toolchain_env, "code_tograph")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1 TUs parsed / 1 cached" in r.stdout


def test_auto_runs_with_every_build(cmake_src: Path, tmp_path: Path, toolchain_env):
    build, vault = tmp_path / "b", tmp_path / "vault"
    r = _configure(cmake_src, build, toolchain_env, f"-DCODE_TOGRAPH_DIR={REPO.as_posix()}",
                   f"-DCODE_TOGRAPH_VAULT={vault.as_posix()}", "-DCODE_TOGRAPH_AUTO=ON")
    assert r.returncode == 0, r.stdout + r.stderr
    r = _build(build, toolchain_env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (vault / "index.md").exists()


def test_export_compile_commands_off_is_explained(cmake_src: Path, tmp_path: Path, toolchain_env):
    r = _configure(cmake_src, tmp_path / "b", toolchain_env, f"-DCODE_TOGRAPH_DIR={REPO.as_posix()}",
                   f"-DCODE_TOGRAPH_VAULT={(tmp_path / 'v').as_posix()}", "-DFIXTURE_NO_EXPORT=ON")
    assert r.returncode != 0
    assert "set(CMAKE_EXPORT_COMPILE_COMMANDS ON)" in r.stderr
