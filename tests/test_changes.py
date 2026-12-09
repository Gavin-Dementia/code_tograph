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


# --- T1 / T4: a kept --since record is recomputed, and described by its kind --

def _git_repo(cpp_project: Path):
    def git(*a):
        subprocess.run(["git", "-C", str(cpp_project), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       check=True, capture_output=True)
    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    return git


def test_git_record_holds_its_ref_and_maker(cpp_project: Path, tmp_path: Path):
    from code_tograph import __version__
    _git_repo(cpp_project)
    vault = tmp_path / "v"
    assert _build(cpp_project, vault) == 0
    g = Graph.from_json((vault / "graph.json").read_text(encoding="utf-8"))
    rec = git_changes(g, cpp_project, "HEAD")
    assert rec["ref"] == "HEAD" and rec["version"] == __version__ and rec["made_at"]
    assert "note" not in rec  # described when shown, from its kind (T4)


def test_a_kept_git_record_is_recomputed_by_the_next_build(cpp_project: Path, tmp_path: Path, capsys):
    _git_repo(cpp_project)
    vault = tmp_path / "v"
    assert _build(cpp_project, vault) == 0
    assert _build(cpp_project, vault, "--changes-since", "HEAD") == 0
    # a stale record, as an older version made it
    path = vault / "graph.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["changes"] = {"mode": "git", "base": "HEAD (0000000)", "note": "old wording", "items": [
        {"id": "x", "status": "removed", "name": "Ghost::fn", "file": "src/ghost.cpp", "line": None}]}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert _build(cpp_project, vault) == 0  # no code change: the record is redone since HEAD
    rc, out = _q(capsys, vault, "changes")
    assert "Ghost" not in out and "old wording" not in out
    assert out.startswith("no changes since HEAD (")
    assert "recomputed at each build" in out


def test_a_kept_git_record_whose_ref_is_gone_says_so(cpp_project: Path, tmp_path: Path, capsys):
    _git_repo(cpp_project)
    vault = tmp_path / "v"
    assert _build(cpp_project, vault) == 0
    path = vault / "graph.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["changes"] = {"mode": "git", "ref": "no-such-branch", "base": "no-such-branch (abc1234)",
                               "made_at": "2026-01-01T00:00:00", "items": [
        {"id": "x", "status": "modified", "name": "Kept::fn", "file": "src/k.cpp", "line": 3}]}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert _build(cpp_project, vault) == 0
    rc, out = _q(capsys, vault, "changes")
    assert "Kept::fn" in out and "could not be recomputed" in out and "2026-01-01" in out


def test_explain_follows_the_record_kind():
    from code_tograph.changes import explain
    assert explain({"mode": "build", "items": []}) is None
    assert explain({"mode": "build", "note": "older graph", "items": []}) == "older graph"
    git = explain({"mode": "git", "ref": "main", "made_at": "2026-12-09T10:00:00", "items": []})
    assert "since main" in git and "recomputed at each build" in git and "2026-12-09 10:00" in git
    assert "removed functions are read from the diff" in git
    assert explain({"mode": "git", "ref": "main", "items": []}, live=True) == \
        "removed functions are read from the diff's removed lines"


# --- T3: a function moved to another class / file -------------------------------

def _fn(g: Graph, nid: str, q: str, file: str, h: str):
    g.add_node(Node(nid, "function", q.split("::")[-1], file, 1, 3, attrs={"qualified": q, "params": [], "body_hash": h}))


def test_build_diff_pairs_a_moved_function():
    old, new = Graph(meta={"generated_at": "T0"}), Graph(meta={"generated_at": "T1"})
    _fn(old, "F:rt", "FrameRenderer::rtGiActive", "include/F.h", "h1")
    _fn(old, "F:sh", "FrameRenderer::rtShadowsActive", "include/F.h", "h2")
    _fn(old, "F:init", "FrameRenderer::init", "src/F.cpp", "h3")
    _fn(new, "V:rt", "VulkanContext::rtGiActive", "include/V.h", "h1")
    _fn(new, "V:sh", "VulkanContext::rtShadowsActive", "include/V.h", "h2-edited")
    _fn(new, "D:init", "DebugPanels::init", "src/D.cpp", "h9")
    _fn(new, "E:init", "Editor::init", "src/E.cpp", "h8")  # two new init(): no pairing
    rec = diff_graphs(old.finalize(), new.finalize())
    by = {i["name"]: i for i in rec["items"]}
    assert by["VulkanContext::rtGiActive"]["moved_from"] == "FrameRenderer::rtGiActive"
    assert by["VulkanContext::rtGiActive"]["same_body"] is True
    assert by["VulkanContext::rtShadowsActive"]["same_body"] is False
    assert "FrameRenderer::rtGiActive" not in by and "FrameRenderer::rtShadowsActive" not in by
    assert by["FrameRenderer::init"]["status"] == "removed" and "moved_from" not in by["DebugPanels::init"]
    from code_tograph.changes import summary
    assert summary(rec).startswith("4 added (2 moved), 1 removed")


def test_same_class_and_file_is_not_a_move():
    from code_tograph.changes import pair_moves
    items = [{"id": "a", "status": "removed", "name": "Buffer::create(int)", "file": "src/b.cpp", "line": 3},
             {"id": "b", "status": "added", "name": "Buffer::create(float)", "file": "src/b.cpp", "line": 3}]
    assert pair_moves(items) == items


def test_git_mode_pairs_a_method_moved_between_classes(cpp_project: Path, tmp_path: Path, capsys):
    git = _git_repo(cpp_project)
    hdr = cpp_project / "src" / "renderer.h"
    text = hdr.read_text(encoding="utf-8")
    method = "    int legacyCount() const\n    {\n        return 7;\n    }\n"
    hdr.write_text(text.replace("    void drawShadows();\n", "    void drawShadows();\n" + method), encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "method in FrameRenderer")
    moved = hdr.read_text(encoding="utf-8").replace(method, "")
    moved = moved.replace("class Buffer {\npublic:\n", "class Buffer {\npublic:\n" + method)
    hdr.write_text(moved, encoding="utf-8")
    vault = tmp_path / "v"
    assert _build(cpp_project, vault) == 0
    rc, out = _q(capsys, vault, "changes", "--since", "HEAD")
    assert "+ Buffer::legacyCount" in out and "(likely moved from FrameRenderer::legacyCount)" in out, out
    assert "- FrameRenderer::legacyCount" not in out


def test_explain_an_old_git_record_without_a_timestamp():
    from code_tograph.changes import explain
    text = explain({"mode": "git", "base": "main (abc)", "items": []})
    assert "made by an older version" in text and "next build recomputes it" in text and "?" not in text


def _plain_repo(root: Path, files: dict[str, str]):
    def git(*a):
        subprocess.run(["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *a], check=True, capture_output=True)
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    return git


def test_git_mode_sees_files_with_non_ascii_paths(tmp_path: Path):
    # U1: git quotes such paths ("b/\346\270\262...") unless told not to
    root = tmp_path / "p"
    _plain_repo(root, {"渲染/a.cpp": "int f()\n{\n    return 1;\n}\n"})
    subprocess.run(["git", "-C", str(root), "config", "core.quotePath", "true"], check=True)  # the default, made explicit
    (root / "渲染/a.cpp").write_text("int f()\n{\n    return 2;\n}\n", encoding="utf-8")
    (root / "渲染/新.cpp").write_text("int g()\n{\n    return 3;\n}\n", encoding="utf-8")
    g = Graph()
    g.add_node(Node("F:f", "function", "f", "渲染/a.cpp", 1, 4, attrs={"qualified": "f"}))
    g.add_node(Node("F:g", "function", "g", "渲染/新.cpp", 1, 4, attrs={"qualified": "g"}))
    got = {i["name"]: i["status"] for i in git_changes(g.finalize(), root, "HEAD")["items"]}
    assert got == {"f": "modified", "g": "added"}


def test_git_mode_ignores_the_users_diff_prefix_settings(tmp_path: Path):
    # U2: diff.mnemonicPrefix gives "c/" / "w/", diff.noprefix gives none
    for key in ("diff.mnemonicPrefix", "diff.noprefix"):
        root = tmp_path / key
        # a real folder named "a" would be cut to "foo.cpp" if a missing prefix were assumed
        _plain_repo(root, {"a/foo.cpp": "int f()\n{\n    return 1;\n}\n"})
        subprocess.run(["git", "-C", str(root), "config", key, "true"], check=True)
        (root / "a/foo.cpp").write_text("int f()\n{\n    return 2;\n}\n", encoding="utf-8")
        g = Graph()
        g.add_node(Node("F:f", "function", "f", "a/foo.cpp", 1, 4, attrs={"qualified": "f"}))
        got = {i["name"]: i["status"] for i in git_changes(g.finalize(), root, "HEAD")["items"]}
        assert got == {"f": "modified"}, key


def test_a_build_that_replaces_a_git_record_says_so(cpp_project: Path, tmp_path: Path, capsys):
    # U4: the replacement is documented, but a user rarely reads that first
    _git_repo(cpp_project)
    vault = tmp_path / "v"
    assert _build(cpp_project, vault) == 0
    assert _build(cpp_project, vault, "--changes-since", "HEAD") == 0
    src = cpp_project / "src" / "context.cpp"
    src.write_text(src.read_text(encoding="utf-8").replace("return 4;", "return 8;"), encoding="utf-8")
    capsys.readouterr()
    assert _build(cpp_project, vault) == 0
    out = capsys.readouterr().out
    assert "replaced the record since HEAD" in out and "changes_since" in out
    capsys.readouterr()
    assert _build(cpp_project, vault) == 0  # a build record replacing a build record: nothing to say
    assert "replaced the record" not in capsys.readouterr().out


def test_quoted_diff_paths_are_unquoted():
    from code_tograph.changes import _parse_diff
    q = r"\346\270\262\346\237\223/a\tb.cpp"  # 渲染/a<TAB>b.cpp, as git quotes it
    text = (f'diff --git "a/{q}" "b/{q}"\n--- "a/{q}"\n+++ "b/{q}"\n'
            '@@ -3 +3 @@\n-    return 1;\n+    return 2;\n')
    ranges, _, _ = _parse_diff(text)
    assert ranges == {"渲染/a\tb.cpp": [(3, 3, "mod")]}
