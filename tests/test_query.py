import subprocess
from pathlib import Path

import pytest

from code_tograph.__main__ import main as cli
from code_tograph.query import main as query, resolve
from code_tograph.model import Graph


@pytest.fixture
def vault(cpp_project: Path, tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    assert cli(["--build-dir", str(cpp_project / "build"), "--root", str(cpp_project),
                "--vault", str(v), "-j", "1"]) == 0
    return v


def _q(capsys, vault: Path, *args: str) -> tuple[int, str]:
    capsys.readouterr()
    rc = query(["--graph", str(vault), *args])
    return rc, capsys.readouterr().out


def test_resolve_names(vault: Path):
    g = Graph.from_json((vault / "graph.json").read_text(encoding="utf-8"))
    assert len(resolve(g, "VulkanContext::buildAll")) == 1
    assert len(resolve(g, "VulkanContext.buildAll")) == 1  # note-name style
    assert len(resolve(g, "buildAll")) == 1  # bare name, unique
    assert len(resolve(g, "Buffer::create")) == 2  # overloads -> ambiguous
    assert len(resolve(g, "Buffer.create(int)")) == 1  # note name picks one
    assert len(resolve(g, "FrameRenderer::init/addPass(ShadowPass)")) == 1
    assert resolve(g, "nope") == []


def test_callers(capsys, vault: Path):
    rc, out = _q(capsys, vault, "callers", "RayTracingResources::buildBlas")
    assert rc == 0
    assert "VulkanContext::buildAll" in out and "src/context.cpp L14" in out
    assert "FrameRenderer::init / addPass(RtPass)" in out


def test_callees_in_order(capsys, vault: Path):
    rc, out = _q(capsys, vault, "callees", "VulkanContext::buildAll")
    lines = [l for l in out.splitlines() if l.lstrip()[:1].isdigit()]
    assert [l.split()[1] for l in lines] == [
        "VulkanContext::rt", "VulkanContext::settings", "RenderSettings::samples", "RayTracingResources::buildBlas"]


def test_ambiguous_name_lists_candidates(capsys, vault: Path):
    rc, out = _q(capsys, vault, "callers", "Buffer::create")
    assert rc == 2
    assert "Buffer::create(int)" in out and "Buffer::create(float)" in out


def test_path(capsys, vault: Path):
    rc, out = _q(capsys, vault, "path", "FrameRenderer::init", "twice")
    assert rc == 0
    # init -> create(int) -> twice is 2 hops; via buildAll -> buildBlas -> twice is 3
    first = out.strip().splitlines()[0]
    assert "FrameRenderer::init" in first and "Buffer::create(int)" in first and first.endswith("twice (L5)")


def test_flow_tree(capsys, vault: Path):
    rc, out = _q(capsys, vault, "flow", "FrameRenderer::init", "--depth", "2")
    assert rc == 0
    lines = out.splitlines()
    i = next(k for k, l in enumerate(lines) if "addPass(ShadowPass)" in l)
    assert "FrameRenderer::drawShadows" in lines[i + 1] and lines[i + 1].startswith("    ")


def test_impact(capsys, vault: Path):
    rc, out = _q(capsys, vault, "impact", "twice")
    assert rc == 0
    for name in ("RayTracingResources::buildBlas", "Buffer::create(int)", "VulkanContext::buildAll",
                 "FrameRenderer::init"):
        assert name in out


def test_math_list(capsys, vault: Path):
    rc, out = _q(capsys, vault, "math")
    assert "double" in out and "Doubling" in out and "twice" in out


def test_find(capsys, vault: Path):
    rc, out = _q(capsys, vault, "find", "samp")
    assert "RenderSettings::samples" in out


def test_status_reports_untracked_project(capsys, vault: Path):
    rc, out = _q(capsys, vault, "status")
    assert rc == 0 and "not a git repository" in out


def test_status_stale(capsys, vault: Path, cpp_project: Path):
    def git(*a):
        subprocess.run(["git", "-C", str(cpp_project), *a], check=True, capture_output=True)
    git("init", "-q")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "x")
    rc, out = _q(capsys, vault, "status")
    assert "stale" in out
