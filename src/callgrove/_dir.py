"""call_tree_dir(): the call tree of the functions defined in a folder of .py files."""

from __future__ import annotations

import ast
from collections.abc import Iterable
from pathlib import Path

from ._source import (
    FuncNode,
    dotted_name,
    is_module_def,
    launch_targets,
    nested_defs,
    nested_helpers,
    referenced_names,
)
from ._tree import (
    CallTree,
    build_tree,
    check_args,
    check_labels,
    check_names,
    prune_children,
    reshape,
)

# generated or vendored folders; great-docs and _freeze are docs build output
_SKIP_DIRS = {"__pycache__", "site-packages", "node_modules", "great-docs", "_freeze"}


def call_tree_dir(
    path: str | Path = "src",
    root: str = "",
    modules_only: bool = False,
    exclude: str | Iterable[str] | None = None,
    max_depth: int | None = None,
    labels: str = "def",
    keep: str | Iterable[str] | None = None,
    prune: str | Iterable[str] | None = None,
) -> CallTree:
    """Build the call tree of the functions defined in a folder of ``.py`` files.

    ``call_tree_dir()`` parses every ``.py`` file under ``path`` (subfolders
    included) without importing or running any of it. It collects each top
    level function (``def name(...)`` or ``name = lambda ...``) and each
    class method (as ``Class.method``), then links a function to every other
    collected function its body calls or names. The result is the tree
    reachable from ``root``.

    Names are resolved through each file's imports, so ``mdl.fit()`` after
    ``import pkg.model as mdl``, ``plots.draw()`` after ``from . import
    plots``, and ``g()`` after ``from .m import f as g`` all link to the
    function they name. A module level instance (``model = Model()``) links
    ``model.fit()`` to ``Model.fit``. A class call links to
    ``Class.__init__`` when the class defines one, ``Class().fit()`` links
    to ``Class.fit``, and ``self.m()`` or ``cls.m()`` inside a method links
    to ``m`` on the same class (base classes are not searched). Imports
    inside a function body are read too. Nodes are labeled with the name of
    the definition, not the alias used at the call site. A function or class
    name defined in more than one module is labeled with its module
    (``pkg.app.run``), so each definition is its own node. Folders named
    ``great-docs`` or ``_freeze`` (docs build output) and hidden folders are
    skipped.

    Because nothing is imported, it works on a package's ``src/`` folder or a
    Shiny for Python app before it is installed.

    A launch function often names the app as a string, as in
    ``shiny.run_app("myapp.app:app")``. Such a ``"module:attr"`` string is
    followed when ``module`` is one of the scanned files. When ``attr`` is a
    module level assignment (``app = create_app()``), the string becomes a
    node whose children are the functions that assignment calls or names.
    When ``attr`` is a function (an app factory), it links straight to it.

    A module level ``app = App(app_ui, server)`` is a node named
    ``"module:app"`` wherever the name ``app`` is used, as in
    ``shiny.run_app(app)``, and it can be the ``root``. A module level UI
    value that the ``App(...)`` call names (``app_ui = ui.page_fluid(...)``)
    is a node too. Other module level values, such as data loaded at import
    time, are not.

    Parameters
    ----------
    path
        Folder to scan. Default ``"src"``.
    root
        Name of the function to root the tree at: a top level function found
        under ``path``, a method written as ``"Class.method"``, or a module
        level ``App(...)`` assignment (``"app"``). When the
        name is defined in more than one module, add the module
        (``"pkg.app.run"``) or enough of its end (``"app.run"``) to pick one.
    modules_only
        When True, keep only ``root`` and functions decorated with Shiny's
        ``@module.ui`` or ``@module.server``. Every other function is spliced
        out and its children move up, so modules reached through a plain
        wrapper stay visible.
    exclude
        Function names to drop from the tree; their children move up into
        their place. The root is never dropped.
    max_depth
        How many levels to expand. ``None`` (the default) expands everything.
    labels
        ``"def"`` (the default) labels each node by its definition name
        (``Model.fit``). ``"call"`` uses the text at the call site
        (``model.fit``) for the edge into each node. Nested functions are
        always labeled ``outer.inner``.
    keep
        Regular expressions. When given, the tree is trimmed to nodes whose
        name matches one of them, with everything below them, plus the nodes
        on the path from the root down to each match. Use ``"^name$"`` for an
        exact name. Applied after ``exclude`` and ``prune``.
    prune
        Function names to drop together with everything below them. Unlike
        ``exclude``, the children do not move up.

    Returns
    -------
    CallTree
        The root node. Print it to draw the tree.

    Examples
    --------
    >>> import tempfile
    >>> from pathlib import Path
    >>> app_dir = Path(tempfile.mkdtemp())
    >>> _ = (app_dir / "app.py").write_text('''
    ... from shiny import App, module, ui
    ...
    ... @module.ui
    ... def counter_ui():
    ...     return ui.input_action_button("go", "Go")
    ...
    ... @module.server
    ... def counter_server(input, output, session):
    ...     pass
    ...
    ... def app_ui():
    ...     return ui.page_fluid(counter_ui("a"))
    ...
    ... def app_server(input, output, session):
    ...     counter_server("a")
    ...
    ... def launch():
    ...     return App(app_ui(), app_server)
    ... ''')
    >>> call_tree_dir(app_dir, root="launch")
    █─launch
    ├─█─app_ui
    │ └─counter_ui
    └─█─app_server
      └─counter_server
    >>> call_tree_dir(app_dir, root="launch", modules_only=True)
    █─launch
    ├─counter_ui
    └─counter_server
    """
    exclude = check_args(exclude, max_depth)
    keep = check_names(keep, "keep")
    prune = check_names(prune, "prune")
    if not isinstance(root, str) or not root:
        raise TypeError("`root` must be a non-empty string")
    path = Path(path)
    if not path.is_dir():
        raise NotADirectoryError(f"`path` is not a folder: {str(path)!r}")

    scan = _parse_dir(path)
    defs = scan.defs
    _collect_values(scan)
    root = _find_root(scan, root, path)

    labels = check_labels(labels)
    graph: dict[str, list[str]] = {}
    texts: dict[tuple[str, str], str] = {}
    for name, node in defs.items():
        mod = scan.def_module[name]
        _add_def(scan, mod, scan.def_class[name], name, node, {}, graph, texts)
        for text, module, attr in launch_targets(node):
            child = _follow_target(scan, text, module, attr, graph)
            if child is not None and child != name and child not in graph[name]:
                graph[name].append(child)
    for key, (mod, value) in scan.values.items():
        graph.setdefault(key, _resolve_refs(scan, mod, value))
    tree = build_tree(root, graph, max_depth, texts if labels == "call" else None)
    if modules_only:
        modules = {name for name, node in defs.items() if is_module_def(node)}
        tree.calls = prune_children(tree.calls, modules)
    tree.calls = reshape(tree.calls, exclude, prune, keep)
    return tree


def _find_root(scan: _Scan, root: str, path: Path) -> str:
    """Graph name of ``root``: an exact graph name, else a match on the end of
    the module qualified name."""
    if root in scan.defs or root in scan.values:
        return root
    names = [*scan.full.items(), *((k, k.replace(":", ".")) for k in scan.values)]
    hits = sorted(
        (full, key) for key, full in names if full == root or full.endswith("." + root)
    )
    if len(hits) > 1:
        listed = ", ".join(full for full, _ in hits)
        raise ValueError(
            f"{root!r} matches more than one function in {str(path)!r}: {listed}. "
            "Pass one of these as `root`."
        )
    if not hits:
        raise ValueError(
            f"Could not find a top level function named {root!r} in {str(path)!r}"
        )
    return hits[0][1]


def _resolve_refs(scan: _Scan, mod: Mod, node: ast.AST) -> list[str]:
    """Graph names of the scanned functions an expression refers to."""
    out: list[str] = []
    for ref in referenced_names(node):
        key = _resolve(scan, mod, ref)
        if key is not None and key not in out:
            out.append(key)
    return out


def _add_def(
    scan: _Scan,
    mod: Mod,
    cls: str | None,
    key: str,
    node: FuncNode,
    inherited: dict[str, tuple[str, FuncNode]],
    graph: dict[str, list[str]],
    texts: dict[tuple[str, str], str],
) -> None:
    """Add a def, and the defs nested in it, to ``graph``.

    ``cls`` is the class the def is a method of, for ``self`` and ``cls``.
    ``inherited`` holds the undecorated helpers of enclosing functions; a
    helper is linked where it is called or named. ``texts`` collects the
    call site text of each edge, for ``labels="call"``.
    """
    own = nested_helpers(node, key)
    scope = {**inherited, **own}
    local = _imports(
        [n for n in ast.walk(node) if isinstance(n, (ast.Import, ast.ImportFrom))],
        scan.package[mod],
    )
    children: list[str] = []
    for ref in referenced_names(node):
        if ref in scope:
            child: str | None = scope[ref][0]
            text = scope[ref][0]
        else:
            child = _resolve(scan, mod, ref, cls, local)
            text = ref
        if child is None or child == key or child in children:
            continue
        children.append(child)
        texts.setdefault((key, child), text)
    graph[key] = children
    for label, inner in own.values():
        _add_def(scan, mod, cls, label, inner, scope, graph, texts)
    for label, inner in nested_defs(node, key):
        graph[key].append(label)
        _add_def(scan, mod, cls, label, inner, scope, graph, texts)


Mod = tuple[str, ...]
# What a name points at while resolving: ("func", key), ("class", name),
# ("instance", class name), ("value", "pkg.mod:name"), or ("module", dotted name)
Target = tuple[str, str]
# import bindings: bound name -> module, or (module, attr)
Imports = dict[str, str | tuple[str, str]]


class _Scan:
    """What one pass over a folder found."""

    def __init__(self) -> None:
        # functions by graph name: `f` for top level, `Class.method` for methods
        self.defs: dict[str, FuncNode] = {}
        # module each graph name was defined in, and its class for a method
        self.def_module: dict[str, Mod] = {}
        self.def_class: dict[str, str | None] = {}
        # per module: top level assignments, function names, class names,
        # and imports (bound name -> absolute dotted name, or (module, attr))
        self.assigns: dict[Mod, dict[str, ast.expr]] = {}
        self.funcs: dict[Mod, set[str]] = {}
        self.classes: dict[Mod, set[str]] = {}
        self.imports: dict[Mod, dict[str, str | tuple[str, str]]] = {}
        # method names per class graph name
        self.methods: dict[str, set[str]] = {}
        # modules defining each top level function or class name
        self.owners: dict[str, set[Mod]] = {}
        # module qualified name of each graph name, and each module's package
        self.full: dict[str, str] = {}
        self.package: dict[Mod, Mod] = {}
        # module level names bound to a call that reaches scanned functions
        # (``app = App(app_ui, server)``), by graph name ``pkg.mod:name``
        self.values: dict[str, tuple[Mod, ast.expr]] = {}


def _collect_values(scan: _Scan) -> None:
    """Find module level assignments that become nodes.

    An ``App(...)`` call that names a scanned function counts, and so does a
    module level value that call names (``app_ui = ui.page_fluid(...)``)
    when that value names a scanned function too. Other values, such as data
    loaded at import time, stay out of the tree.
    """
    found: dict[str, tuple[Mod, ast.expr]] = {}
    apps: set[str] = set()
    for mod, assigns in scan.assigns.items():
        for name, value in assigns.items():
            if not isinstance(value, ast.Call):
                continue
            if _lookup(scan, mod, name, set()) is not None:
                continue
            if _resolve_refs(scan, mod, value):
                key = f"{'.'.join(mod)}:{name}"
                found[key] = (mod, value)
                if (dotted_name(value.func) or "").split(".")[-1] == "App":
                    apps.add(key)
    scan.values = found
    keep = set(apps)
    for key in apps:
        mod, value = found[key]
        keep.update(ref for ref in _resolve_refs(scan, mod, value) if ref in found)
    scan.values = {key: found[key] for key in found if key in keep}


def _key(scan: _Scan, mod: Mod, name: str) -> str:
    """Graph name of ``name`` (``f`` or ``Class.method``) defined in ``mod``.

    The bare name, unless its function or class name is defined in more than
    one module; then the module is added in front (``pkg.app.f``).
    """
    if len(scan.owners.get(name.split(".")[0], ())) > 1:
        return ".".join((*mod, name))
    return name


def _module_parts(path: Path, rel: tuple[str, ...]) -> Mod:
    """Dotted module path of a file; a package folder adds its own name first."""
    parts = [*rel[:-1], rel[-1].removesuffix(".py")]
    if parts[-1] == "__init__":
        parts.pop()
    if (path / "__init__.py").is_file():
        parts.insert(0, path.resolve().name)
    return tuple(parts)


def _find_module(scan: _Scan, module: str) -> Mod | None:
    """The scanned module a dotted name points at.

    An exact match wins. Otherwise a scanned path that ends the name
    (``app`` for ``myapp.app``, when scanning inside the package) or, for a
    name with two or more parts, a scanned path the name ends
    (``src.myapp.app`` for ``myapp.app``, when scanning above ``src/``).
    The closest match in length wins.
    """
    target = tuple(module.split("."))
    if target in scan.assigns:
        return target
    hits = [m for m in scan.assigns if m and target[-len(m) :] == m]
    if len(target) >= 2:
        hits += [m for m in scan.assigns if m[-len(target) :] == target]
    return min(hits, key=lambda m: abs(len(m) - len(target))) if hits else None


def _resolve(
    scan: _Scan,
    mod: Mod,
    dotted: str,
    cls: str | None = None,
    local: Imports | None = None,
) -> str | None:
    """Graph name a dotted reference in module ``mod`` points at, if it is scanned.

    Follows the file's imports (``import a.b as m``, ``from . import m``,
    ``from .m import f as g``), classes, and module level instances
    (``x = Class()``, then ``x.method``). Inside a method of ``cls``,
    ``self.m`` and ``cls.m`` point at ``cls.m``. ``Class().m`` points at
    ``Class.m``, and a class itself at ``Class.__init__`` when it defines one.
    ``local`` holds imports made inside the calling function.
    """
    head, sep, tail = dotted.partition("().")
    target = _target(scan, mod, head, cls, local or {})
    if sep:
        if target is None or target[0] != "class":
            return None
        target = ("instance", target[1])
        for attr in tail.split("."):
            target = _attr(scan, target, attr) if target is not None else None
    if target is None:
        # a bare name with no binding in this file: fall back to any top level
        # function of that name, as before imports were read
        return dotted if "." not in dotted and dotted in scan.defs else None
    kind, key = target
    if kind == "class" and "__init__" in scan.methods.get(key, ()):
        return f"{key}.__init__"
    return key if kind in ("func", "value") else None


def _target(
    scan: _Scan, mod: Mod, dotted: str, cls: str | None, local: Imports
) -> Target | None:
    """What a dotted name (no call in it) points at in module ``mod``."""
    base, *rest = dotted.split(".")
    if base in ("self", "cls"):
        target: Target | None = ("instance", cls) if cls is not None else None
    elif base in local:
        target = _imported(scan, local[base], set())
    else:
        target = _lookup(scan, mod, base, set())
    for attr in rest:
        if target is None:
            return None
        target = _attr(scan, target, attr)
    return target


def _lookup(
    scan: _Scan, mod: Mod, name: str, seen: set[tuple[Mod, str]]
) -> Target | None:
    """What ``name`` is bound to at the top level of module ``mod``."""
    if (mod, name) in seen:
        return None
    seen.add((mod, name))
    if name in scan.funcs.get(mod, ()):
        return ("func", _key(scan, mod, name))
    if name in scan.classes.get(mod, ()):
        return ("class", _key(scan, mod, name))
    imp = scan.imports.get(mod, {}).get(name)
    if imp is not None:
        return _imported(scan, imp, seen)
    value = scan.assigns.get(mod, {}).get(name)
    if isinstance(value, ast.Call):
        func = dotted_name(value.func)
        if func is not None:
            made = _lookup(scan, mod, func.split(".")[0], seen)
            for attr in func.split(".")[1:]:
                made = _attr(scan, made, attr) if made is not None else None
            if made is not None and made[0] == "class":
                return ("instance", made[1])
    value_key = f"{'.'.join(mod)}:{name}"
    if value_key in scan.values:
        return ("value", value_key)
    if mod + (name,) in scan.assigns:
        return ("module", ".".join(mod + (name,)))
    return None


def _imported(
    scan: _Scan, imp: str | tuple[str, str], seen: set[tuple[Mod, str]]
) -> Target | None:
    """What an import binding points at."""
    if isinstance(imp, str):
        return ("module", imp)
    source, attr = imp
    if _find_module(scan, f"{source}.{attr}") is not None:
        return ("module", f"{source}.{attr}")
    src = _find_module(scan, source)
    return _lookup(scan, src, attr, seen) if src is not None else None


def _attr(scan: _Scan, target: Target, attr: str) -> Target | None:
    """What ``target.attr`` points at."""
    kind, key = target
    if kind == "module":
        found = _find_module(scan, key)
        if found is not None:
            hit = _lookup(scan, found, attr, set())
            if hit is not None:
                return hit
        return ("module", f"{key}.{attr}")
    if kind in ("class", "instance") and attr in scan.methods.get(key, ()):
        return ("func", f"{key}.{attr}")
    return None


def _follow_target(
    scan: _Scan,
    text: str,
    module: str,
    attr: str,
    graph: dict[str, list[str]],
) -> str | None:
    """Graph name for a ``"module:attr"`` string, adding a node for it if needed."""
    mod = _find_module(scan, module)
    if mod is None:
        return None
    value = scan.assigns[mod].get(attr)
    if value is not None:
        graph.setdefault(text, _resolve_refs(scan, mod, value))
        return text
    if attr in scan.funcs.get(mod, ()):
        return _key(scan, mod, attr)
    return None


def _parse_dir(path: Path) -> _Scan:
    """Functions, classes, imports, and assignments under ``path``.

    Files that cannot be read or parsed are skipped.
    """
    scan = _Scan()
    found: list[tuple[Mod, str, FuncNode, str | None]] = []
    for file in sorted(path.rglob("*.py")):
        rel = file.relative_to(path).parts
        if any(p.startswith(".") or p in _SKIP_DIRS for p in rel[:-1]):
            continue
        try:
            module = ast.parse(file.read_text(encoding="utf-8"), filename=str(file))
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue
        mod = _module_parts(path, rel)
        package = mod if file.name == "__init__.py" else mod[:-1]
        scan.package[mod] = package
        scan.assigns[mod] = _top_level_assigns(module)
        scan.imports[mod] = _imports(module.body, package)
        scan.funcs[mod] = set()
        scan.classes[mod] = {
            stmt.name for stmt in module.body if isinstance(stmt, ast.ClassDef)
        }
        for name, node, cls in _top_level_defs(module):
            if cls is None:
                scan.funcs[mod].add(name)
            found.append((mod, name, node, cls))
        for top in scan.funcs[mod] | scan.classes[mod]:
            scan.owners.setdefault(top, set()).add(mod)
    for mod, classes in scan.classes.items():
        for cls in classes:
            scan.methods.setdefault(_key(scan, mod, cls), set())
    for mod, name, node, cls in found:
        key = _key(scan, mod, name)
        cls_key = None if cls is None else _key(scan, mod, cls)
        if cls_key is not None:
            scan.methods[cls_key].add(name.split(".", 1)[1])
        scan.defs[key] = node
        scan.def_module[key] = mod
        scan.def_class[key] = cls_key
        scan.full[key] = ".".join((*mod, name))
    return scan


def _imports(stmts: Iterable[ast.stmt], package: Mod) -> Imports:
    """Names bound by import statements, mapped to absolute dotted names.

    ``import a.b as m`` gives ``{"m": "a.b"}``; ``import a.b`` gives
    ``{"a": "a"}``; ``from .m import f as g`` gives ``{"g": ("pkg.m", "f")}``.
    """
    out: Imports = {}
    for stmt in stmts:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.asname:
                    out[alias.asname] = alias.name
                else:
                    top = alias.name.split(".")[0]
                    out[top] = top
        elif isinstance(stmt, ast.ImportFrom):
            if stmt.level:
                keep = len(package) - (stmt.level - 1)
                if keep < 0:
                    continue
                parts = [*package[:keep], *(stmt.module or "").split(".")]
                source = ".".join(p for p in parts if p)
            else:
                source = stmt.module or ""
            for alias in stmt.names:
                if alias.name != "*":
                    out[alias.asname or alias.name] = (source, alias.name)
    return out


def _top_level_assigns(module: ast.Module) -> dict[str, ast.expr]:
    out: dict[str, ast.expr] = {}
    for stmt in module.body:
        if isinstance(stmt, ast.Assign) and not isinstance(stmt.value, ast.Lambda):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    out[target.id] = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            if isinstance(stmt.target, ast.Name):
                out[stmt.target.id] = stmt.value
    return out


def _top_level_defs(module: ast.Module) -> list[tuple[str, FuncNode, str | None]]:
    """Top level functions and lambdas, plus class methods as ``Class.method``.

    Each item is (graph name, def, class name or None).
    """
    out: list[tuple[str, FuncNode, str | None]] = []
    for stmt in module.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((stmt.name, stmt, None))
        elif (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and isinstance(stmt.value, ast.Lambda)
        ):
            out.append((stmt.targets[0].id, stmt.value, None))
        elif isinstance(stmt, ast.ClassDef):
            for item in stmt.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append((f"{stmt.name}.{item.name}", item, stmt.name))
    return out
