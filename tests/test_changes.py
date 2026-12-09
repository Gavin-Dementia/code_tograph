import json
import subprocess
from pathlib import Path

from code_tograph.__main__ import main as cli
from code_tograph.changes import _diff_ranges, build_changes, diff_graphs, git_changes
from code_tograph.model import Edge, Graph, Node
from code_tograph.query import main as query


def _g(funcs: dict[str, tuple[int, int, str]], calls: list[tuple[str, str]], meta=None) -> Graph:
    g = Graph(meta=meta or {"generated_at": "T0"})
    for nid, (line, end, h) in funcs.items():
        g.add_node(Node(nid, "function", nid, "src/a.cpp", line, end,
                        attrs={"qualified": nid, "params": [], "body_hash": h}))
    for a, b in calls:
        g.add_edge(Edge(a, "calls", b, [1]))
    return g.finalize()


def test_diff_added_removed_modified_and_moved():
    old = _g({"f": (1, 5, "h1"), "g": (7, 9, "h2"), "gone": (11, 12, "h3"), "moved": (14, 15, "h4")},
             [("f", "g")])
    new = _g({"f": (1, 5, "h1"), "g": (7, 10, "h2b"), "fresh": (20, 22, "h5"), "moved": (30, 31, "h4")},
             [("f", "fresh")])
    rec = diff_graphs(old, new)
    got = {i["id"]: i["status"] for i in rec["items"]}
    assert got == {"f": "modified", "g": "modified", "fresh": "added", "gone": "removed"}  # moved: same body
    f = next(i for i in rec["items"] if i["id"] == "f")
    assert f["calls_added"] == ["fresh"] and f["calls_removed"] == ["g"]
    assert rec["mode"] == "build" and "T0" in rec["base"]


def test_no_change_keeps_the_previous_record_or_none():
    a = _g({"f": (1, 2, "h")}, [])
    assert build_changes(None, a) is None
    assert build_changes(a, _g({"f": (1, 2, "h")}, [])) is None  # nothing to report yet
    b = _g({"f": (1, 2, "h2")}, [])
    rec = build_changes(a, b)
    b.meta["changes"] = rec
    assert build_changes(b, _g({"f": (1, 2, "h2")}, [])) is rec  # highlights stay


def test_diff_ranges():
    text = ("diff --git a/src/a.cpp b/src/a.cpp\n--- a/src/a.cpp\n+++ b/src/a.cpp\n"
            "@@ -3 +3,2 @@\n-x\n+y\n+z\n@@ -10,2 +11,0 @@\n-gone\n-gone\n"
            "diff --git a/src/n.cpp b/src/n.cpp\nnew file mode 100644\n--- /dev/null\n+++ b/src/n.cpp\n"
            "@@ -0,0 +1,3 @@\n+a\n+b\n+c\n")
    ranges, new = _diff_ranges(text)
    assert ranges["src/a.cpp"] == [(3, 4, "mod"), (11, 11, "del")]
    assert new == {"src/n.cpp"}


def _build(cpp_project: Path, vault: Path, *extra: str) -> int:
    return cli(["--build-dir", str(cpp_project / "build"), "--root", str(cpp_project), "--vault", str(vault),
                "-j", "1", *extra])


def _q(capsys, vault: Path, *args: str) -> tuple[int, str]:
    capsys.readouterr()
    rc = query(["--graph", str(vault), *args])
    return rc, capsys.readouterr().out


def test_rebuild_after_an_edit_marks_the_function_everywhere(cpp_project: Path, tmp_path: Path, capsys):
    vault = tmp_path / "v"
    assert _build(cpp_project, vault) == 0
    assert not (vault / "changes.md").exists()
    rc, out = _q(capsys, vault, "changes")
    assert rc == 1 and "no change record yet" in out

    src = cpp_project / "src" / "context.cpp"
    text = src.read_text(encoding="utf-8")
    src.write_text(text.replace("    rt().buildBlas(settings().samples());",
                                "    rt().buildBlas(settings().samples());\n    rt().buildBlas(1);"),
                   encoding="utf-8")
    capsys.readouterr()
    assert _build(cpp_project, vault) == 0
    assert "changes: 1 modified in 1 folder since previous build" in capsys.readouterr().out

    rc, out = _q(capsys, vault, "changes")
    assert rc == 0
    assert "src/  (1)" in out and "~ VulkanContext::buildAll" in out
    assert "calling a changed function" not in out or "VulkanContext::buildAll" in out

    note = next(vault.rglob("VulkanContext.buildAll.md")).read_text(encoding="utf-8")
    assert "VulkanContext, changed]" in note and "> [!warning] Modified since previous build" in note
    changes = (vault / "changes.md").read_text(encoding="utf-8")
    assert "## src/ (1)" in changes and "**modified** [[VulkanContext.buildAll]]" in changes
    assert "See [[changes]]" in note and "[[changes]]" in (vault / "index.md").read_text(encoding="utf-8")
    obs = json.loads((vault / ".obsidian" / "graph.json").read_text(encoding="utf-8"))
    assert obs["colorGroups"][0]["query"] == "tag:#changed"

    html = (vault / "code_tograph.html").read_text(encoding="utf-8")
    assert '"changes":{"' in html and '"m"' in html

    # an unchanged rebuild keeps the record (and writes nothing)
    capsys.readouterr()
    assert _build(cpp_project, vault) == 0
    out = capsys.readouterr().out
    assert " 0 written" in out and "changes: 1 modified" in out


def test_changes_since_a_git_ref(cpp_project: Path, tmp_path: Path, capsys):
    def git(*a):
        subprocess.run(["git", "-C", str(cpp_project), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       check=True, capture_output=True)
    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    src = cpp_project / "src" / "context.cpp"
    src.write_text(src.read_text(encoding="utf-8").replace("return 4;", "return 8;"), encoding="utf-8")
    vault = tmp_path / "v"
    assert _build(cpp_project, vault) == 0
    rc, out = _q(capsys, vault, "changes", "--since", "HEAD")
    assert rc == 0
    assert "~ RenderSettings::samples" in out and "1 modified" in out
    assert "VulkanContext::buildAll" in out  # calls it, unchanged
    rc, out = _q(capsys, vault, "changes", "--since", "no-such-ref")
    assert rc == 2 and "cannot resolve" in out
    # the build can record git changes for the vault too
    capsys.readouterr()
    assert _build(cpp_project, vault, "--changes-since", "HEAD") == 0
    assert "changes: 1 modified in 1 folder since HEAD" in capsys.readouterr().out
    g = Graph.from_json((vault / "graph.json").read_text(encoding="utf-8"))
    assert git_changes(g, cpp_project, "HEAD")["items"][0]["name"] == "RenderSettings::samples"


def test_removed_definitions_are_read_from_the_diff():
    from code_tograph.changes import _parse_diff, _removed_defs
    assert _removed_defs("void FrameRenderer::drawStats(const Foo& f)") == "FrameRenderer::drawStats"
    assert _removed_defs("VulkanContext::VulkanContext(int a,") == "VulkanContext::VulkanContext"
    assert _removed_defs("vec3 tonemap(vec3 c) {") == "tonemap"
    for not_a_def in ("    foo(1);", "return x(", "if (a)", "x = foo(", "foo(a, b)", "void f(int);"):
        assert _removed_defs(not_a_def) is None, not_a_def
    text = ("diff --git a/src/a.cpp b/src/a.cpp\n--- a/src/a.cpp\n+++ b/src/a.cpp\n@@ -3,3 +2,0 @@\n"
            "-void A::gone()\n-{\n-}\n"
            "diff --git a/src/old.cpp b/src/old.cpp\ndeleted file mode 100644\n--- a/src/old.cpp\n+++ /dev/null\n"
            "@@ -1,2 +0,0 @@\n-int helper(int x)\n-{ return x; }\n")
    ranges, new, removed = _parse_diff(text)
    assert removed == [("src/a.cpp", "A::gone"), ("src/old.cpp", "helper")]
    assert ranges == {"src/a.cpp": [(2, 2, "del")]}


def test_git_mode_lists_a_deleted_function(cpp_project: Path, tmp_path: Path, capsys):
    def git(*a):
        subprocess.run(["git", "-C", str(cpp_project), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       check=True, capture_output=True)
    src = cpp_project / "src" / "context.cpp"
    src.write_text(src.read_text(encoding="utf-8") + "\nint retired(int v)\n{\n    return v;\n}\n", encoding="utf-8")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    src.write_text(src.read_text(encoding="utf-8").replace("\nint retired(int v)\n{\n    return v;\n}\n", ""),
                   encoding="utf-8")
    vault = tmp_path / "v"
    assert _build(cpp_project, vault) == 0
    rc, out = _q(capsys, vault, "changes", "--since", "HEAD")
    assert rc == 0 and "- retired" in out and "1 removed" in out


# --- S2: a git-mode record survives a build that changes nothing -------------

def test_no_change_keeps_a_git_record_too():
    a = _g({"f": (1, 2, "h")}, [])
    a.meta["changes"] = rec = {"mode": "git", "base": "main (abc123)", "items": [
        {"id": "f", "status": "modified", "name": "f", "file": "src/a.cpp", "line": 1}]}
    assert build_changes(a, _g({"f": (1, 2, "h")}, [])) is rec


# --- S3: methods defined inside a class body are indented ---------------------

def test_removed_indented_definitions_in_a_class():
    from code_tograph.changes import _removed_defs
    assert _removed_defs("    bool rtShadowsActive() const") == "rtShadowsActive"
    assert _removed_defs("    void reset() override {") == "reset"
    assert _removed_defs("    explicit Foo(int x)") == "Foo"
    # indented statements are not definitions
    for not_a_def in ("    foo(a, b)", "    Foo bar(a,", "    return x(", "        else if (x)",
                      "    VK_CHECK(vkCreate(a))", "    auto y = make("):
        assert _removed_defs(not_a_def) is None, not_a_def


def test_hunk_class_context_qualifies_an_indented_removed_method():
    from code_tograph.changes import _parse_diff
    text = ("diff --git a/include/F.h b/include/F.h\n--- a/include/F.h\n+++ b/include/F.h\n"
            "@@ -20,4 +19,0 @@ class FrameRenderer\n"
            "-    bool rtShadowsActive() const\n-    {\n-        return on;\n-    }\n")
    _, _, removed = _parse_diff(text)
    assert removed == [("include/F.h", "FrameRenderer::rtShadowsActive")]


def test_git_mode_lists_an_inline_method_moved_out_of_a_class(cpp_project: Path, tmp_path: Path, capsys):
    def git(*a):
        subprocess.run(["git", "-C", str(cpp_project), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       check=True, capture_output=True)
    hdr = cpp_project / "src" / "renderer.h"
    text = hdr.read_text(encoding="utf-8")
    body = "    void drawShadows();\n    int legacyCount() const\n    {\n        return 7;\n    }\n"
    hdr.write_text(text.replace("    void drawShadows();\n", body), encoding="utf-8")
    assert "legacyCount" in hdr.read_text(encoding="utf-8")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    hdr.write_text(text, encoding="utf-8")
    vault = tmp_path / "v"
    assert _build(cpp_project, vault) == 0
    rc, out = _q(capsys, vault, "changes", "--since", "HEAD")
    assert rc == 0 and "- FrameRenderer::legacyCount" in out, out


# --- S4: comment-only edits are not code changes -------------------------------

def test_body_hash_ignores_comments(tmp_path: Path):
    from code_tograph.changes import add_body_hashes

    def hash_of(src: str) -> str:
        (tmp_path / "a.cpp").write_text(src, encoding="utf-8")
        g = _g({"f": (1, src.count("\n"), "")}, [])
        g.nodes["f"].attrs.pop("body_hash")
        g.nodes["f"].file = "a.cpp"
        add_body_hashes(g, tmp_path)
        return g.nodes["f"].attrs["body_hash"]

    base = hash_of("int f()\n{\n    return 1;\n}\n")
    assert hash_of("int f()\n{\n    // @math cook-torrance\n    return 1; /* why */\n}\n") == base
    assert hash_of("int f()\n{\n    /* a\n       b */\n    return 1;\n}\n") == base
    assert hash_of("int f()\n{\n    return 2;\n}\n") != base
    assert hash_of('int f()\n{\n    puts("// not a comment");\n    return 1;\n}\n') != \
        hash_of('int f()\n{\n    puts("");\n    return 1;\n}\n')


def test_comment_only_hunks_are_not_changes():
    from code_tograph.changes import _diff_ranges
    text = ("diff --git a/s/t.frag b/s/t.frag\n--- a/s/t.frag\n+++ b/s/t.frag\n"
            "@@ -51,0 +52,1 @@ void main()\n+    // @math cook-torrance\n"
            "@@ -60 +61 @@ void main()\n-    x = 1; // old\n+    x = 1; // new\n"
            "@@ -70 +71 @@ void main()\n-    x = 1;\n+    x = 2;\n")
    ranges, _ = _diff_ranges(text)
    assert ranges == {"s/t.frag": [(71, 71, "mod")]}


def test_hash_scheme_change_does_not_mark_everything_modified():
    old = _g({"f": (1, 5, "old-scheme")}, [])
    new = _g({"f": (1, 5, "new-scheme")}, [], meta={"generated_at": "T1", "hash_scheme": "code"})
    rec = diff_graphs(old, new)
    assert rec["items"] == [] and "hash" in rec.get("note", "")
