import os
import sys
from collections import Counter
from pathlib import Path

import pytest

from code_tograph.cpp_extract import ExtractOptions, clean_args, extract, load_compile_commands
from code_tograph.model import Graph


def _by_qualified(g: Graph) -> dict[str, str]:
    """display name -> id. Overloads get '(params)'; lambdas are
    '<parent qualified>/<label>'."""
    counts = Counter(n.attrs.get("qualified") for n in g.nodes.values() if n.kind == "function")
    out = {}
    for n in g.nodes.values():
        if n.kind == "lambda":
            parent = g.nodes[n.attrs["parent"]]
            key = f"{parent.attrs['qualified']}/{n.attrs['label']}"
        else:
            key = n.attrs.get("qualified", n.name)
            if n.kind == "function" and counts[key] > 1:
                key = f"{key}({', '.join(n.attrs['params'])})"
        assert key not in out, key
        out[key] = n.id
    return out


def _edges(g: Graph, relation: str) -> set[tuple[str, str]]:
    names = {v: k for k, v in _by_qualified(g).items()}
    return {(names[e.src], names[e.dst]) for e in g.edges.values() if e.relation == relation}


def _run(root: Path, **kw):
    opts = ExtractOptions(root=root, **kw)
    return extract(root / "build", opts, jobs=1)


def test_clean_args_msvc():
    args, cl = clean_args(
        ["cl.exe", "/nologo", "/TP", "-IC:/p/src", "/DX=1", "/FoCMakeFiles\\a.obj",
         "/FdTARGET_COMPILE_PDB", "/FS", "-c", "C:/p/src/a.cpp"],
        "C:/p/src/a.cpp",
    )
    assert cl
    assert args == ["--driver-mode=cl", "/nologo", "/TP", "-IC:/p/src", "/DX=1"]


def test_clean_args_gcc_style():
    args, cl = clean_args(
        ["clang++", "-std=c++17", "-I../src", "-MD", "-MF", "x.d", "-c", "../src/a.cpp", "-o", "a.o"],
        "../src/a.cpp",
    )
    assert not cl
    assert args == ["-std=c++17", "-I../src"]


def test_load_compile_commands(cpp_project: Path):
    jobs = load_compile_commands(cpp_project / "build")
    files = sorted(Path(j.file).name for j in jobs)
    assert files == ["context.cpp", "renderer.cpp"]
    for j in jobs:
        assert Path(j.file).is_absolute()


def test_fixture_graph(cpp_project: Path):
    g, report = _run(cpp_project)
    assert report.errors == {}, report.errors

    calls = _edges(g, "calls")
    expected = {
        ("RayTracingResources::buildBlas", "twice"),
        ("VulkanContext::buildAll", "VulkanContext::rt"),
        ("VulkanContext::buildAll", "RayTracingResources::buildBlas"),  # chained call
        ("VulkanContext::buildAll", "VulkanContext::settings"),
        ("VulkanContext::buildAll", "RenderSettings::samples"),
        ("Buffer::create(int)", "twice"),
        ("Buffer::create(float)", "clampv"),  # template -> one node
        ("FrameRenderer::drawShadows", "vkCmdDraw"),  # external, vulkan
        ("FrameRenderer::init", "Buffer::create(int)"),  # overloads resolved
        ("FrameRenderer::init", "Buffer::create(float)"),
        ("FrameRenderer::init", "FrameGraph::addPass"),
        ("FrameRenderer::init", "VulkanContext::buildAll"),
        ("FrameRenderer::init/addPass(ShadowPass)", "FrameRenderer::drawShadows"),
        ("FrameRenderer::init/addPass(RtPass)", "VulkanContext::rt"),
        ("FrameRenderer::init/addPass(RtPass)", "RayTracingResources::buildBlas"),
        ("FrameRenderer::init/addPass(RtPass)", "clampv"),
        ("applyTwice", "applyTwice/lambda@18"),  # call through a local lambda
        ("applyTwice/lambda@18", "twice"),
        ("traceFrame", "vkCmdTraceRaysKHR"),  # through a PFN_vk* member
        ("copyPair", "hidden"),  # anonymous namespace; implicit operator= skipped
    }
    assert calls == expected

    assert _edges(g, "defines_lambda") == {
        ("applyTwice", "applyTwice/lambda@18"),
        ("FrameRenderer::init", "FrameRenderer::init/addPass(ShadowPass)"),
        ("FrameRenderer::init", "FrameRenderer::init/addPass(RtPass)"),
    }

    ids = _by_qualified(g)
    vk = g.nodes[ids["vkCmdDraw"]]
    assert vk.kind == "external" and vk.attrs["origin"] == "vulkan"

    # header-defined function seen from both TUs -> one node, defined once
    twice = g.nodes[ids["twice"]]
    assert twice.file == "src/util.h" and twice.defined

    init = g.nodes[ids["FrameRenderer::init"]]
    assert (init.file, init.line, init.end_line) == ("src/renderer.cpp", 12, 22)
    assert init.attrs["is_method"] and g.nodes[init.attrs["class"]].name == "FrameRenderer"

    # call order inside FrameRenderer::init follows the source
    order = sorted(g.out_edges(init.id, ["calls", "defines_lambda"]), key=lambda e: e.attrs["order"])
    names = {v: k for k, v in ids.items()}
    assert [names[e.dst] for e in order] == [
        "Buffer::create(int)",
        "Buffer::create(float)",
        "FrameRenderer::init/addPass(ShadowPass)",  # lambda, then the call it is passed to
        "FrameGraph::addPass",
        "FrameRenderer::init/addPass(RtPass)",
        "VulkanContext::buildAll",
    ]
    # several calls on one line: evaluation order, not textual start
    build_all = ids["VulkanContext::buildAll"]
    order = sorted(g.out_edges(build_all, ["calls"]), key=lambda e: e.attrs["order"])
    assert [names[e.dst] for e in order] == [
        "VulkanContext::rt",
        "VulkanContext::settings",
        "RenderSettings::samples",
        "RayTracingResources::buildBlas",
    ]
    add_pass = g.edges[(init.id, "calls", ids["FrameGraph::addPass"])]
    assert add_pass.sites == [15, 18]

    # classes list their methods
    fr = g.nodes[init.attrs["class"]]
    assert set(fr.attrs["methods"]) == {ids["FrameRenderer::init"], ids["FrameRenderer::drawShadows"]}


def test_externals_none(cpp_project: Path):
    g, _ = _run(cpp_project, externals="none")
    assert not [n for n in g.nodes.values() if n.kind == "external"]


def test_only_filter(cpp_project: Path):
    g, report = _run(cpp_project, only=["src/context.cpp"])
    assert report.parsed == 1
    defined = {n.attrs["qualified"] for n in g.nodes.values() if n.kind == "function" and n.defined}
    assert "FrameRenderer::init" not in defined
    assert "VulkanContext::buildAll" in defined


def test_cache_reparses_only_changed_tu(cpp_project: Path, tmp_path: Path):
    cache = tmp_path / "cache"
    opts = ExtractOptions(root=cpp_project)
    g1, r1 = extract(cpp_project / "build", opts, jobs=1, cache_dir=cache)
    assert r1.parsed == 2
    g2, r2 = extract(cpp_project / "build", opts, jobs=1, cache_dir=cache)
    assert r2.parsed == 0 and r2.cached == 2
    assert g1 == g2
    src = cpp_project / "src" / "context.cpp"
    src.write_text(src.read_text() + "\n// touched\n")
    _, r3 = extract(cpp_project / "build", opts, jobs=1, cache_dir=cache)
    assert r3.parsed == 1
    # a header change invalidates every TU that includes it
    h = cpp_project / "src" / "util.h"
    h.write_text(h.read_text() + "\n// touched\n")
    _, r4 = extract(cpp_project / "build", opts, jobs=1, cache_dir=cache)
    assert r4.parsed == 2


def test_parallel_matches_serial(cpp_project: Path):
    opts = ExtractOptions(root=cpp_project)
    g1, _ = extract(cpp_project / "build", opts, jobs=1)
    g2, _ = extract(cpp_project / "build", opts, jobs=2)
    assert g1 == g2


def test_declaration_only_methods_keep_their_class(cpp_project: Path):
    # only renderer.cpp parsed: VulkanContext's methods are seen as declarations
    g, _ = _run(cpp_project, only=["src/renderer.cpp"])
    ids = _by_qualified(g)
    build_all = g.nodes[ids["VulkanContext::buildAll"]]
    assert not build_all.defined
    cls = g.nodes[build_all.attrs["class"]]
    assert cls.kind == "class" and cls.name == "VulkanContext"
    assert build_all.id in cls.attrs["methods"]


def test_call_through_local_lambda_links_to_lambda_node(cpp_project: Path):
    g, _ = _run(cpp_project)
    ids = _by_qualified(g)
    lam = ids["applyTwice/lambda@18"]
    e = g.edges[(ids["applyTwice"], "calls", lam)]
    assert e.sites == [19]
    assert (lam, "twice") in {(x.src, g.nodes[x.dst].name) for x in g.edges.values()
                              if x.relation == "calls"}
    assert not any("(lambda at" in (n.attrs.get("qualified") or "") for n in g.nodes.values())


def test_call_through_vulkan_pfn_member(cpp_project: Path):
    g, _ = _run(cpp_project)
    ids = _by_qualified(g)
    e = g.edges[(ids["traceFrame"], "calls", ids["vkCmdTraceRaysKHR"])]
    assert e.sites == [29]
    assert g.nodes[ids["vkCmdTraceRaysKHR"]].attrs["origin"] == "vulkan"
    assert g.nodes[ids["vkCmdTraceRaysKHR"]].attrs["via"] == "PFN_vkCmdTraceRaysKHR"


def test_cache_invalidated_when_extractor_changes(cpp_project: Path, tmp_path: Path, monkeypatch):
    import code_tograph.cpp_extract as ce
    cache = tmp_path / "cache"
    opts = ExtractOptions(root=cpp_project)
    extract(cpp_project / "build", opts, jobs=1, cache_dir=cache)
    monkeypatch.setattr(ce, "EXTRACTOR_VERSION", ce.EXTRACTOR_VERSION + "-changed")
    _, r = extract(cpp_project / "build", opts, jobs=1, cache_dir=cache)
    assert r.parsed == 2


def test_implicit_members_skipped_and_anonymous_namespace_dropped(cpp_project: Path):
    g, _ = _run(cpp_project)
    names = {n.attrs.get("qualified") for n in g.nodes.values()}
    assert "hidden" in names
    assert not any("operator=" in (q or "") for q in names)
    assert not any("(anonymous)" in (q or "") for q in names)


def test_default_jobs_is_half_the_cores(monkeypatch):
    import code_tograph.cpp_extract as ce
    monkeypatch.setattr(ce.os, "cpu_count", lambda: 16)
    assert ce.default_jobs() == 8
    monkeypatch.setattr(ce.os, "cpu_count", lambda: 1)
    assert ce.default_jobs() == 1
    monkeypatch.setattr(ce.os, "cpu_count", lambda: None)
    assert ce.default_jobs() == 1


def _report_priority(_):
    import code_tograph.cpp_extract as ce
    return ce.current_priority_is_low()


def _nice(_):
    return os.nice(0)


@pytest.mark.skipif(not hasattr(os, "nice"), reason="Unix only")
def test_workers_are_nicer_than_the_parent():
    from concurrent.futures import ProcessPoolExecutor
    import code_tograph.cpp_extract as ce
    with ProcessPoolExecutor(max_workers=1, initializer=ce.lower_priority) as ex:
        assert list(ex.map(_nice, [0])) == [min(os.nice(0) + 10, 19)]


@pytest.mark.skipif(sys.platform == "darwin", reason="GitHub's macOS runners start above normal priority")
def test_workers_run_at_low_priority():
    from concurrent.futures import ProcessPoolExecutor
    import code_tograph.cpp_extract as ce
    # CI runners may already run tests below normal priority, so only check
    # that the parent's priority is left as it was
    before = ce.current_priority_is_low()
    with ProcessPoolExecutor(max_workers=1, initializer=ce.lower_priority) as ex:
        assert list(ex.map(_report_priority, [0])) == [True]
    assert ce.current_priority_is_low() == before


def test_split_windows_command():
    from code_tograph.cpp_extract import split_windows_command
    cmd = r'C:\PROGRA~1\cl.exe /nologo "-IC:\My Dir\inc" /DMSG=\"hi\" -c C:\p\a.cpp'
    assert split_windows_command(cmd) == [
        r"C:\PROGRA~1\cl.exe", "/nologo", r"-IC:\My Dir\inc", '/DMSG="hi"', "-c", r"C:\p\a.cpp"]


def test_extractor_version_ignores_line_endings():
    # a CRLF checkout (editable install) and an LF wheel must share the parse cache
    from code_tograph.cpp_extract import _source_hash
    assert _source_hash(b"def f():\r\n    return 1\r\n") == _source_hash(b"def f():\n    return 1\n")
    assert _source_hash(b"return 1\n") != _source_hash(b"return 2\n")


def test_a_full_build_prunes_cache_files_it_did_not_use(cpp_project: Path, tmp_path: Path):
    # O1: every extractor change left a whole set of cache files behind
    cache = tmp_path / "cache"
    opts = ExtractOptions(root=cpp_project)
    extract(cpp_project / "build", opts, jobs=1, cache_dir=cache)
    (cache / "0123456789abcdef.json").write_text("{}", encoding="utf-8")  # an older version's
    (cache / "notes.txt").write_text("not ours", encoding="utf-8")
    _, r = extract(cpp_project / "build", opts, jobs=1, cache_dir=cache)
    assert r.cached == 2
    assert sorted(p.suffix for p in cache.iterdir()) == [".json", ".json", ".txt"]
    # a partial build (--only) cannot tell what the others still need: keeps them
    (cache / "0123456789abcdef.json").write_text("{}", encoding="utf-8")
    extract(cpp_project / "build", ExtractOptions(root=cpp_project, only=["src/context.cpp"]), jobs=1,
            cache_dir=cache)
    assert (cache / "0123456789abcdef.json").exists()


def test_extractor_version_covers_the_model_too(tmp_path: Path):
    # U5: the cache stores Graph.to_dict(); a model.py change must invalidate it
    from code_tograph.cpp_extract import _extractor_version
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    a.write_text("x = 1\n")
    b.write_text("y = 1\n")
    v1 = _extractor_version([a, b])
    b.write_text("y = 2\n")
    assert _extractor_version([a, b]) != v1


def test_a_tu_missing_a_header_is_not_cached(cpp_project: Path, tmp_path: Path):
    # U6: the missing header is not among the deps, so adding it later would not
    # invalidate a cached result and the error would stay
    src = cpp_project / "src" / "context.cpp"
    src.write_text('#include "later.h"\n' + src.read_text())
    cache = tmp_path / "cache"
    opts = ExtractOptions(root=cpp_project)
    _, r1 = extract(cpp_project / "build", opts, jobs=1, cache_dir=cache)
    assert any("later.h" in e for errs in r1.errors.values() for e in errs)
    (cpp_project / "src" / "later.h").write_text("// now here\n")
    _, r2 = extract(cpp_project / "build", opts, jobs=1, cache_dir=cache)
    assert r2.parsed == 1 and not r2.errors


def test_a_tu_with_other_errors_is_still_cached(cpp_project: Path, tmp_path: Path):
    # other errors come from the TU or its (tracked) headers: caching is safe
    src = cpp_project / "src" / "context.cpp"
    src.write_text(src.read_text() + "\nint broken = no_such_name;\n")
    cache = tmp_path / "cache"
    opts = ExtractOptions(root=cpp_project)
    _, r1 = extract(cpp_project / "build", opts, jobs=1, cache_dir=cache)
    assert r1.errors
    _, r2 = extract(cpp_project / "build", opts, jobs=1, cache_dir=cache)
    assert r2.parsed == 0 and r2.errors == r1.errors


def test_inside_root_does_not_fail_across_drives():
    # U7: os.path.relpath raises ValueError for paths on another drive
    import os
    from code_tograph.cpp_extract import _rel_inside
    root = os.path.abspath("proj")
    assert _rel_inside(os.path.join(root, "src", "a.cpp"), root) == "src/a.cpp"
    assert _rel_inside(os.path.abspath("other/a.cpp"), root) is None
    assert _rel_inside(root + "2" + os.sep + "a.cpp", root) is None  # "proj2" is not inside "proj"
    if os.name == "nt":
        other = "C:\\vcpkg\\a.cpp" if not root.upper().startswith("C:") else "D:\\vcpkg\\a.cpp"
        assert _rel_inside(other, root) is None


def test_a_compile_command_on_another_drive_is_skipped(cpp_project: Path):
    import json
    import os
    if os.name != "nt":
        return
    cc = cpp_project / "build" / "compile_commands.json"
    entries = json.loads(cc.read_text())
    drive = "C:" if not str(cpp_project).upper().startswith("C:") else "D:"
    entries.append({"directory": drive + "\\elsewhere", "file": drive + "\\elsewhere\\x.cpp",
                    "command": "cl /c " + drive + "\\elsewhere\\x.cpp"})
    cc.write_text(json.dumps(entries))
    _, r = _run(cpp_project)
    assert r.parsed == 2
