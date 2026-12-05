import pytest

from callgrove import CallTree
from callgrove._tree import build_tree, check_args, prune_children, splice_out


def test_draw_marks_inner_nodes_and_leaves():
    tree = CallTree("a", [CallTree("b", [CallTree("c")]), CallTree("d")])
    assert str(tree) == "█─a\n├─█─b\n│ └─c\n└─d"
    assert repr(tree) == str(tree)


def test_build_tree_breaks_cycles_and_limits_depth():
    graph = {"a": ["b"], "b": ["c", "a"], "c": ["a"]}
    assert build_tree("a", graph) == CallTree("a", [CallTree("b", [CallTree("c")])])
    assert build_tree("a", graph, max_depth=1) == CallTree("a", [CallTree("b")])
    assert build_tree("a", graph, max_depth=0) == CallTree("a")


def test_splice_out_and_prune_move_children_up():
    calls = [CallTree("wrap", [CallTree("mod", [CallTree("log")])])]
    assert splice_out(calls, ["wrap", "log"]) == [CallTree("mod")]
    assert prune_children(calls, {"mod"}) == [CallTree("mod")]
    assert splice_out(calls, []) is calls


def test_check_args():
    assert check_args(None, None) == []
    assert check_args("log", 2) == ["log"]
    assert check_args({"a"}, None) == ["a"]
    with pytest.raises(TypeError):
        check_args([1], None)
    with pytest.raises(TypeError):
        check_args(None, -1)
    with pytest.raises(TypeError):
        check_args(None, True)


def test_keep_and_prune(tmp_path):
    from callgrove import call_stack, call_tree_dir

    (tmp_path / "a.py").write_text(
        "def root():\n    a()\n    b()\n"
        "def a():\n    a1()\n    a2()\n"
        "def a1():\n    pass\n"
        "def a2():\n    pass\n"
        "def b():\n    b1()\n"
        "def b1():\n    pass\n"
    )
    a = CallTree("a", [CallTree("a1"), CallTree("a2")])
    b = CallTree("b", [CallTree("b1")])
    assert call_tree_dir(tmp_path, root="root", prune="a") == CallTree("root", [b])
    assert call_tree_dir(tmp_path, root="root", keep="1$") == CallTree(
        "root", [CallTree("a", [CallTree("a1")]), b]
    )
    assert call_tree_dir(tmp_path, root="root", keep="^a$") == CallTree("root", [a])
    assert call_tree_dir(tmp_path, root="root", keep="zzz") == CallTree("root")
    tree = call_stack("sample_mod.main", package_only=True, keep="dumps", prune="log")
    assert tree == CallTree("main", [CallTree("helper", [CallTree("json.dumps")])])
    with pytest.raises(TypeError, match="`prune`"):
        call_tree_dir(tmp_path, root="root", prune=1)
