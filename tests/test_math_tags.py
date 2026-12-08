from pathlib import Path

from code_tograph.math_tags import apply_math_tags, parse_tags
from code_tograph.model import Graph, Node

SRC = """\
#include "x.h"

// @math[fresnel-schlick] Fresnel (Schlick):
//   F = F_0 + (1 - F_0)(1 - \\cos\\theta)^5
// @math-var F_0: reflectance at normal incidence (F0)
// @math-var \\theta: angle between view and half vector
vec3 fresnelSchlick(float cosTheta, vec3 F0) {
    return F0 + (1.0 - F0) * pow(1.0 - cosTheta, 5.0);
}

float ggx(float NdotH, float roughness) {
    // @math[ggx-ndf] GGX normal distribution: D = \\frac{\\alpha^2}{\\pi((n \\cdot h)^2(\\alpha^2 - 1) + 1)^2}
    float a = roughness * roughness;
    return a;
}

/* @math[lambert] Lambert diffuse:
 *   f_d = \\frac{c}{\\pi}
 */
vec3 lambert(vec3 c) { return c / 3.14159; }

vec3 shade() {
    const char* s = "// @math[not-a-tag] inside a string";
    return fresnelSchlick(1.0, vec3(0.04)); // @math-ref[fresnel-schlick]
}

// @math[orphan] Nothing below:
//   x = 1

int unrelated = 0;
// @math-ref[missing]
"""


def test_parse_definitions_refs_and_vars():
    tags, errors = parse_tags(SRC, "src/brdf.cpp")
    assert errors == []
    defs = {t.slug: t for t in tags if t.kind == "def"}
    assert set(defs) == {"fresnel-schlick", "ggx-ndf", "lambert", "orphan"}

    f = defs["fresnel-schlick"]
    assert f.title == "Fresnel (Schlick)"
    assert f.latex == "F = F_0 + (1 - F_0)(1 - \\cos\\theta)^5"
    assert f.vars == {"F_0": "reflectance at normal incidence (F0)",
                      "\\theta": "angle between view and half vector"}
    assert (f.line, f.end_line) == (3, 6)

    # single line: LaTeX after the title's colon
    assert defs["ggx-ndf"].title == "GGX normal distribution"
    assert defs["ggx-ndf"].latex.startswith("D = \\frac{\\alpha^2}")
    # block comment with leading '*'
    assert defs["lambert"].latex == "f_d = \\frac{c}{\\pi}"

    refs = [(t.slug, t.line) for t in tags if t.kind == "ref"]
    assert refs == [("fresnel-schlick", 24), ("missing", 31)]


def _graph() -> Graph:
    g = Graph(meta={"project_root": "X"})
    for name, line, end in (("fresnelSchlick", 7, 9), ("ggx", 11, 15), ("lambert", 20, 20), ("shade", 22, 25)):
        g.add_node(Node(f"F:{name}", "function", name, "src/brdf.cpp", line, end, attrs={"qualified": name}))
    return g


def test_attach_to_functions(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/brdf.cpp").write_text(SRC, encoding="utf-8")
    g = _graph()
    r = apply_math_tags(g, tmp_path)
    edges = {(e.src, e.relation, e.dst) for e in g.edges.values()}
    assert edges == {
        ("F:fresnelSchlick", "implements", "math:fresnel-schlick"),  # tag directly above
        ("F:ggx", "implements", "math:ggx-ndf"),  # tag inside the body
        ("F:lambert", "implements", "math:lambert"),  # block comment above
        ("F:shade", "uses_formula", "math:fresnel-schlick"),  # trailing ref
    }
    f = g.nodes["math:fresnel-schlick"]
    assert f.kind == "formula" and f.attrs["defined_at"] == "src/brdf.cpp:3"
    assert f.attrs["vars"]["F_0"].startswith("reflectance")
    assert g.edges[("F:shade", "uses_formula", "math:fresnel-schlick")].sites == [24]
    # orphan definition still becomes a formula note, but is reported
    assert "math:orphan" in g.nodes
    assert r.errors == []
    assert any("orphan" in w and "src/brdf.cpp:27" in w for w in r.warnings)
    assert any("missing" in w and "src/brdf.cpp:31" in w for w in r.warnings)
    assert r.formulas == 4


def test_duplicate_slug_is_an_error_with_both_locations(tmp_path: Path):
    (tmp_path / "a.cpp").write_text("// @math[x] One: a = 1\nvoid f() {}\n", encoding="utf-8")
    (tmp_path / "b.cpp").write_text("// @math[x] Two: b = 2\nvoid g() {}\n", encoding="utf-8")
    g = Graph()
    g.add_node(Node("F:f", "function", "f", "a.cpp", 2, 2))
    g.add_node(Node("F:g", "function", "g", "b.cpp", 2, 2))
    r = apply_math_tags(g, tmp_path)
    assert len(r.errors) == 1 and "a.cpp:1" in r.errors[0] and "b.cpp:1" in r.errors[0]
    assert g.nodes["math:x"].attrs["title"] == "One"  # first definition kept


def test_unterminated_block_comment_does_not_crash():
    tags, errors = parse_tags("/* @math[a] A: x = 1\nvoid f(){}\n", "f.cpp")
    assert [t.slug for t in tags] == ["a"]


def test_math_var_code_names():
    src = ("// @math[f] Fresnel:\n//   F = F_0 + (1 - F_0)x\n"
           "// @math-var F_0 = F0: reflectance at normal incidence\n"
           "// @math-var n\\cdot h = NdotH: clamped cosine\n"
           "// @math-var G_1 = geometrySchlickGGX: one direction\n"
           "// @math-var a = b + c: not a code name, kept as the symbol\n"
           "vec3 f(vec3 F0) { return F0; }\n")
    (t,), _ = parse_tags(src, "a.glsl")
    assert t.var_code == {"F_0": "F0", "n\\cdot h": "NdotH", "G_1": "geometrySchlickGGX"}
    assert t.vars["F_0"] == "reflectance at normal incidence"
    assert "a = b + c" in t.vars
