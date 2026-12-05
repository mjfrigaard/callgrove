import shutil

import pytest
from conftest import FIXTURES

from callgrove import CallTree, call_tree_dir

APP = FIXTURES / "demo_app"


def test_tree_from_files():
    tree = call_tree_dir(APP, root="launch", exclude="log_msg")
    assert tree == CallTree(
        "launch",
        [
            CallTree("app_ui", [CallTree("counter_ui", [CallTree("make_label")])]),
            CallTree(
                "app_server",
                [CallTree("counter_server", [CallTree("counter_server.count")])],
            ),
        ],
    )


def test_modules_only_and_max_depth():
    assert call_tree_dir(APP, root="launch", modules_only=True) == CallTree(
        "launch", [CallTree("counter_ui"), CallTree("counter_server")]
    )
    assert call_tree_dir(APP, root="launch", max_depth=1) == CallTree(
        "launch", [CallTree("app_ui"), CallTree("app_server")]
    )


def test_lambda_and_bad_files(tmp_path):
    (tmp_path / "a.py").write_text("f = lambda: g()\ndef g():\n    pass\n")
    (tmp_path / "broken.py").write_text("def (:\n")
    hidden = tmp_path / ".venv"
    hidden.mkdir()
    (hidden / "h.py").write_text("def f():\n    pass\n")
    assert call_tree_dir(tmp_path, root="f") == CallTree("f", [CallTree("g")])


def test_same_name_in_two_modules(tmp_path):
    pkg = tmp_path / "pkg"
    (pkg / "app").mkdir(parents=True)
    (pkg / "__init__.py").write_text(
        "def run():\n    from .app import run as _run\n    _run()\n"
    )
    (pkg / "app" / "__init__.py").write_text("def run():\n    helper()\n")
    (pkg / "app" / "core.py").write_text("def helper():\n    pass\n")
    (pkg / "app" / "x.py").write_text("from . import run\ndef go():\n    run()\n")
    inner = CallTree("pkg.app.run", [CallTree("helper")])
    assert call_tree_dir(pkg, root="pkg.run") == CallTree("pkg.run", [inner])
    assert call_tree_dir(pkg, root="app.run") == inner
    assert call_tree_dir(pkg, root="go") == CallTree("go", [inner])
    with pytest.raises(ValueError, match="pkg.app.run, pkg.run"):
        call_tree_dir(pkg, root="run")


def test_module_level_app_object(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "app.py").write_text(
        "from shiny import App\n"
        "def app_ui():\n    pass\n"
        "def server(input, output, session):\n    helper(DATA)\n"
        "def helper(x):\n    pass\n"
        "def load():\n    pass\n"
        "DATA = load()\n"
        "page = ui.page_fluid(app_ui())\n"
        "app = App(page, server)\n"
        "log = get_logger()\n"
    )
    (pkg / "__main__.py").write_text(
        "import shiny\nfrom pkg.app import app, log\n"
        "def main():\n    log.info('go')\n    shiny.run_app(app)\n    keep(log)\n"
    )
    app = CallTree(
        "pkg.app:app",
        [
            CallTree("pkg.app:page", [CallTree("app_ui")]),
            CallTree("server", [CallTree("helper")]),
        ],
    )
    assert call_tree_dir(pkg, root="main") == CallTree("main", [app])
    assert call_tree_dir(pkg, root="app") == app
    assert call_tree_dir(pkg, root="pkg.app:app") == app


def test_errors(tmp_path):
    with pytest.raises(NotADirectoryError):
        call_tree_dir(tmp_path / "nope", root="f")
    with pytest.raises(ValueError, match="Could not find"):
        call_tree_dir(tmp_path, root="f")
    with pytest.raises(TypeError):
        call_tree_dir(tmp_path)


def test_launch_string_follows_module_assignment():
    tree = call_tree_dir(APP, root="run", exclude="log_msg", max_depth=3)
    assert tree == CallTree(
        "run",
        [
            CallTree(
                "demo_app.app:app",
                [
                    CallTree("app_ui", [CallTree("counter_ui")]),
                    CallTree("app_server", [CallTree("counter_server")]),
                ],
            )
        ],
    )


def test_launch_string_to_factory_and_unknown_module():
    assert call_tree_dir(APP, root="run_factory", max_depth=2).calls[0].name == (
        "launch"
    )
    assert call_tree_dir(APP, root="run_elsewhere") == CallTree("run_elsewhere")


def test_launch_string_from_parent_folder():
    tree = call_tree_dir(FIXTURES, root="run", max_depth=1)
    assert tree == CallTree("run", [CallTree("demo_app.app:app")])


ALIAS_TREE = CallTree(
    "server",
    [
        CallTree("plot_empty"),
        CallTree("CareerModel.fit", [CallTree("fit_curve")]),
        CallTree("plot_trajectory", [CallTree("plot_empty")]),
        CallTree("is_lower_better"),
        CallTree("summarize_career", [CallTree("fit_curve")]),
        CallTree("fit_curve"),
    ],
)


@pytest.mark.parametrize("where", [FIXTURES / "alias_pkg", FIXTURES])
def test_imports_aliases_and_instances_resolve(where):
    assert call_tree_dir(where, root="server") == ALIAS_TREE


def test_methods_can_be_roots():
    assert call_tree_dir(FIXTURES / "alias_pkg", root="CareerModel.fit") == (
        CallTree("CareerModel.fit", [CallTree("fit_curve")])
    )


def test_skips_docs_build_output(tmp_path):
    (tmp_path / "a.py").write_text("def f():\n    pass\n")
    out = tmp_path / "great-docs" / "_extensions"
    out.mkdir(parents=True)
    (out / "b.py").write_text("def f():\n    g()\n")
    assert call_tree_dir(tmp_path, root="f") == CallTree("f")


def test_imports_resolve_when_scanning_above_src(tmp_path):
    shutil.copytree(FIXTURES / "alias_pkg", tmp_path / "src" / "alias_pkg")
    assert call_tree_dir(tmp_path, root="server") == ALIAS_TREE


def test_classes_self_and_chained_calls_resolve(tmp_path):
    shutil.copy(FIXTURES / "class_mod.py", tmp_path)
    assert call_tree_dir(tmp_path, root="summarize") == CallTree(
        "summarize",
        [
            CallTree("Fitter.__init__", [CallTree("validate")]),
            CallTree("Fitter.fit", [CallTree("Fitter._rows"), CallTree("curve")]),
        ],
    )


def test_server_helpers_are_nodes(tmp_path):
    shutil.copy(FIXTURES / "helper_app.py", tmp_path / "helper_app.py")
    weight = CallTree("helper_server._weight", [CallTree("weight_of")])
    assert call_tree_dir(tmp_path, root="helper_server") == CallTree(
        "helper_server",
        [
            CallTree("helper_server.plot", [weight]),
            CallTree("helper_server.table", [weight]),
        ],
    )


def test_call_labels_show_call_site_text():
    tree = call_tree_dir(FIXTURES / "alias_pkg", root="server", labels="call")
    assert [c.name for c in tree.calls] == [
        "plots.plot_empty",
        "_model.fit",
        "plots.plot_trajectory",
        "mdl.is_lower_better",
        "summarize",
        "alias_pkg.model.fit_curve",
    ]
    # exclude and modules_only still match definition names
    tree = call_tree_dir(
        FIXTURES / "alias_pkg", root="server", labels="call", exclude="CareerModel.fit"
    )
    assert "_model.fit" not in [c.name for c in tree.calls]
    assert call_tree_dir(
        APP, root="launch", modules_only=True, labels="call"
    ) == CallTree("launch", [CallTree("counter_ui"), CallTree("counter_server")])


def test_underscore_handlers_labeled_by_event(tmp_path):
    effect = "    @reactive.effect\n"
    body = "    def _():\n        f()\n"
    (tmp_path / "app.py").write_text(
        "def server(input, output, session):\n"
        f"{effect}    @reactive.event(input.a)\n{body}"
        f"{effect}    @reactive.event(input.b, input.c, ignore_init=True)\n{body}"
        f"{effect}{body}"
        f"{effect}    @reactive.event(input.a)\n{body}"
        "def f():\n    pass\n"
    )
    labels = [c.name for c in call_tree_dir(tmp_path, root="server").calls]
    assert labels == ["server._[a]", "server._[b,c]", "server._", "server._[a]#2"]
