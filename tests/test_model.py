from code_tograph.model import Edge, Graph, Node


def _sample() -> Graph:
    g = Graph(meta={"project_root": "D:/P", "source_commit": "abc"})
    g.add_node(Node("c:@S@A@F@f#", "function", "f", "src/a.cpp", 3, 9,
                    attrs={"qualified": "A::f", "lang": "cpp", "is_method": True, "class": "c:@S@A"}))
    g.add_node(Node("c:@S@A", "class", "A", "src/a.h", 1))
    g.add_node(Node("c:@F@g#", "function", "g", "src/g.cpp", 1, 2, attrs={"qualified": "g"}))
    g.add_edge(Edge("c:@S@A@F@f#", "calls", "c:@F@g#", [7, 5]))
    g.add_edge(Edge("c:@S@A@F@f#", "member_of", "c:@S@A"))
    return g.finalize()


def test_round_trip():
    g = _sample()
    back = Graph.from_json(g.to_json())
    assert back == g
    assert back.meta["source_commit"] == "abc"
    e = back.edges[("c:@S@A@F@f#", "calls", "c:@F@g#")]
    assert e.sites == [5, 7] and e.attrs["order"] == 0
    assert back.nodes["c:@S@A"].attrs["methods"] == ["c:@S@A@F@f#"]


def test_merge_same_function_from_two_tus():
    # TU1 sees only the declaration (header), TU2 sees the definition.
    tu1 = Graph()
    tu1.add_node(Node("c:@F@h#", "function", "h", "src/h.h", 2, 2, defined=False))
    tu1.add_node(Node("c:@F@main#", "function", "main", "src/main.cpp", 1, 5))
    tu1.add_edge(Edge("c:@F@main#", "calls", "c:@F@h#", [3, 4]))
    tu2 = Graph()
    tu2.add_node(Node("c:@F@h#", "function", "h", "src/h.cpp", 10, 12))
    tu2.add_node(Node("c:@F@main#", "function", "main", "src/main.cpp", 1, 5))
    tu2.add_edge(Edge("c:@F@main#", "calls", "c:@F@h#", [4, 2]))

    g = Graph().merge(tu1).merge(tu2).finalize()
    assert len(g.nodes) == 2
    h = g.nodes["c:@F@h#"]
    assert (h.file, h.line, h.defined) == ("src/h.cpp", 10, True)
    assert g.edges[("c:@F@main#", "calls", "c:@F@h#")].sites == [2, 3, 4]

    # Order of merging must not matter.
    g2 = Graph().merge(tu2).merge(tu1).finalize()
    assert g2 == g


def test_order_follows_first_call_site():
    g = Graph()
    g.add_node(Node("f", "function", "f"))
    for dst, line in (("c", 30), ("a", 10), ("b", 20)):
        g.add_edge(Edge("f", "calls", dst, [line]))
    g.add_edge(Edge("f", "defines_lambda", "f#lambda@15", [15]))
    g.finalize()
    order = sorted(g.out_edges("f"), key=lambda e: e.attrs["order"])
    assert [e.dst for e in order] == ["a", "f#lambda@15", "b", "c"]


def test_finalize_twice_keeps_within_line_order():
    g = Graph()
    g.add_node(Node("f", "function", "f"))
    g.add_edge(Edge("f", "calls", "z_first", [5], attrs={"pos": [5, 10]}))
    g.add_edge(Edge("f", "calls", "a_second", [5], attrs={"pos": [5, 20]}))
    g.finalize()
    g.finalize()
    order = sorted(g.out_edges("f"), key=lambda e: e.attrs["order"])
    assert [e.dst for e in order] == ["z_first", "a_second"]
