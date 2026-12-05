"""Read a function's syntax tree and the names it calls or references."""

from __future__ import annotations

import ast
import builtins
import functools
import inspect
import re
import textwrap
import types
from typing import Any, Union

FuncNode = Union[ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda]

_MODULE_DECORATORS = {
    "module.ui",
    "module.server",
    "shiny.module.ui",
    "shiny.module.server",
}


def dotted_name(node: ast.AST) -> str | None:
    """``a.b.c`` for a Name or a chain of Attributes on a Name, else None."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def chained_name(node: ast.AST) -> str | None:
    """``a.b().c`` for an attribute on a call to a dotted name, else None.

    One level only: ``a().b().c`` gives None.
    """
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Call):
        head = dotted_name(node.value.func)
        if head is not None:
            return f"{head}().{node.attr}"
    return None


def _body(node: FuncNode) -> list[ast.AST]:
    return [node.body] if isinstance(node, ast.Lambda) else list(node.body)


def _unique(names: list[str]) -> list[str]:
    return list(dict.fromkeys(names))


def bound_names(node: FuncNode) -> set[str]:
    """Names bound inside a function: parameters, assignments, nested defs, imports.

    Calls through these names are skipped, the way R's
    ``codetools::findGlobals()`` skips local variables.
    """
    bound: set[str] = set()
    declared_global: set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            a = n.args
            for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg]:
                if arg is not None:
                    bound.add(arg.arg)
            if n is not node and not isinstance(n, ast.Lambda):
                bound.add(n.name)
        elif isinstance(n, ast.ClassDef):
            bound.add(n.name)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            bound.add(n.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for alias in n.names:
                bound.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            declared_global.update(n.names)
    return bound - declared_global


def _is_nested_node(n: ast.AST) -> bool:
    """A decorated def inside a function body; it gets its own tree node."""
    return isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and bool(
        n.decorator_list
    )


def _is_def(n: ast.AST) -> bool:
    return isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))


def nested_helpers(node: FuncNode, prefix: str) -> dict[str, tuple[str, FuncNode]]:
    """Undecorated defs inside a function's body, by name, labeled ``prefix.name``.

    A helper becomes a node only where it is called or passed by name (see
    `called_names()` and `referenced_names()`), so an unused helper stays
    out of the tree. A later def with the same name replaces an earlier one,
    as it would when the code runs.
    """
    found: dict[str, tuple[str, FuncNode]] = {}

    def visit(n: ast.AST) -> None:
        if _is_def(n):
            if not _is_nested_node(n):
                name = n.name  # type: ignore[attr-defined]
                found[name] = (f"{prefix}.{name}", n)  # type: ignore[assignment]
            return
        if isinstance(n, (ast.Lambda, ast.ClassDef)):
            return
        for child in ast.iter_child_nodes(n):
            visit(child)

    for stmt in _body(node):
        visit(stmt)
    return found


def nested_defs(node: FuncNode, prefix: str) -> list[tuple[str, FuncNode]]:
    """Decorated defs inside a function's body, labeled ``prefix.name``.

    These are Shiny's ``@reactive.effect`` and ``@render.*`` functions inside
    a server, or a ``@functools.wraps`` wrapper inside a decorator. Defs
    nested inside them are found when they are expanded in turn. A def named
    ``_`` (common in Shiny apps) is labeled by the inputs of its
    ``@reactive.event()`` decorator, as in ``_[go]`` for
    ``@reactive.event(input.go)``. A repeated label gets ``#2``, ``#3``, and
    so on.
    """
    found: list[FuncNode] = []

    def visit(n: ast.AST) -> None:
        if _is_nested_node(n):
            found.append(n)  # type: ignore[arg-type]
            return
        if isinstance(n, (ast.Lambda, ast.ClassDef)):
            return
        for child in ast.iter_child_nodes(n):
            visit(child)

    for stmt in _body(node):
        visit(stmt)
    out: list[tuple[str, FuncNode]] = []
    counts: dict[str, int] = {}
    for n in found:
        name = n.name  # type: ignore[union-attr]
        if name == "_":
            name += _event_label(n)
        counts[name] = counts.get(name, 0) + 1
        suffix = f"#{counts[name]}" if counts[name] > 1 else ""
        out.append((f"{prefix}.{name}{suffix}", n))
    return out


def _event_label(node: FuncNode) -> str:
    """``[a,b]`` for a def decorated with ``@reactive.event(input.a, input.b)``."""
    for dec in getattr(node, "decorator_list", []):
        if not isinstance(dec, ast.Call):
            continue
        if (dotted_name(dec.func) or "").split(".")[-1] != "event":
            continue
        names = [dotted_name(arg) for arg in dec.args]
        shown = [n.removeprefix("input.") for n in names if n is not None]
        if shown:
            return f"[{','.join(shown)}]"
    return ""


def called_names(
    node: FuncNode, outer: set[str] | None = None, keep: set[str] | None = None
) -> list[str]:
    """Dotted names called in a function's body, in source order, unique.

    Calls through a locally bound name are skipped, except ``self`` and
    ``cls``, which are kept so method calls resolve through the class.
    A method called on a call result is written ``Class().method`` and
    listed after ``Class``. ``outer`` holds names bound in enclosing
    functions, for a nested def. ``keep`` holds nested helper names, which
    are listed even though they are bound locally. Calls inside a nested def
    belong to that def (see `nested_defs()` and `nested_helpers()`), so they
    are not counted here.
    """
    local = (bound_names(node) | (outer or set())) - {"self", "cls"} - (keep or set())
    found: list[str] = []

    def visit(n: ast.AST) -> None:
        if _is_def(n):
            return
        if isinstance(n, ast.Call):
            name = dotted_name(n.func)
            chain = chained_name(n.func)
            if chain is not None:
                visit(n.func)
                if chain.split(".")[0] not in local:
                    found.append(chain)
                for arg in [*n.args, *n.keywords]:
                    visit(arg)
                return
            if name is not None and name.split(".")[0] not in local:
                found.append(name)
        for child in ast.iter_child_nodes(n):
            visit(child)

    for stmt in _body(node):
        visit(stmt)
    return _unique(found)


def referenced_names(node: ast.AST) -> list[str]:
    """Every dotted name loaded in a function's body, called or not, in source order.

    A bare reference counts, so ``App(app_ui, app_server)`` links to both.
    ``node`` may also be a plain expression, such as the value of an
    assignment.
    """
    found: list[str] = []

    def visit(n: ast.AST) -> None:
        if _is_def(n):
            return
        loaded = isinstance(getattr(n, "ctx", None), ast.Load)
        chain = chained_name(n)
        if chain is not None and loaded:
            visit(n.value)  # type: ignore[attr-defined]
            found.append(chain)
            return
        name = dotted_name(n)
        if name is not None and loaded:
            found.append(name)
            return
        for child in ast.iter_child_nodes(n):
            visit(child)

    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        stmts = _body(node)
    else:
        stmts = [node]
    for stmt in stmts:
        visit(stmt)
    return _unique(found)


_TARGET = re.compile(r"^([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*):([A-Za-z_]\w*)$")


def launch_targets(node: FuncNode) -> list[tuple[str, str, str]]:
    """``"pkg.module:attr"`` strings in a function's body, as (text, module, attr).

    This is the form ``shiny.run_app()`` and uvicorn take to name an app.
    """
    found: list[tuple[str, str, str]] = []
    for stmt in _body(node):
        for n in ast.walk(stmt):
            if isinstance(n, ast.Constant) and isinstance(n.value, str):
                m = _TARGET.match(n.value)
                if m:
                    found.append((n.value, m.group(1), m.group(2)))
    return list(dict.fromkeys(found))


def is_module_def(node: FuncNode) -> bool:
    """True when a def has a Shiny ``@module.ui`` or ``@module.server`` decorator."""
    if isinstance(node, ast.Lambda):
        return False
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if dotted_name(target) in _MODULE_DECORATORS:
            return True
    return False


def function_node(fun: Any) -> FuncNode | None:
    """Parse a function's source into its def or lambda node.

    Returns None when there is no source to read (builtins, C extensions,
    functions typed into a REPL) or it does not parse on its own.
    """
    try:
        src = textwrap.dedent(inspect.getsource(fun))
        tree = ast.parse(src)
    except (OSError, TypeError, SyntaxError):
        return None
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return n
    return None


def _closure_var(fun: Any, name: str) -> Any:
    code = getattr(fun, "__code__", None)
    if code is None or fun.__closure__ is None or name not in code.co_freevars:
        return None
    try:
        return fun.__closure__[code.co_freevars.index(name)].cell_contents
    except ValueError:
        return None


def unwrap(obj: Any) -> tuple[Any, bool]:
    """Peel decorators off a callable.

    Follows ``__wrapped__`` (``functools.wraps``), bound methods, partials, and
    the closures Shiny uses for ``@module.ui``, ``@module.server``, and one
    argument server functions. Returns the inner callable and whether a Shiny
    module decorator was removed.
    """
    is_module = False
    for _ in range(50):
        if isinstance(obj, types.MethodType):
            obj = obj.__func__
        elif isinstance(obj, functools.partial):
            obj = obj.func
        elif getattr(obj, "__module__", None) == "shiny.module" and _closure_var(
            obj, "fn"
        ):
            obj = _closure_var(obj, "fn")
            is_module = True
        elif getattr(obj, "__module__", None) == "shiny._app" and _closure_var(
            obj, "server"
        ):
            obj = _closure_var(obj, "server")
        elif hasattr(obj, "__wrapped__"):
            obj = obj.__wrapped__
        else:
            break
    return obj, is_module


def lookup(name: str, fun: Any) -> Any:
    """Resolve a dotted name the way ``fun`` would see it at call time.

    Looks in the closure, then the module globals, then builtins, then follows
    attributes. ``self`` and ``cls`` are the class ``fun`` is defined in,
    found from its ``__qualname__``. ``Class().method`` is the method on the
    class. A class resolves to its ``__init__`` when that has Python source
    (see `init_of()`). Returns None when any step fails.
    """
    head, sep, tail = name.partition("().")
    obj = _lookup_dotted(head, fun)
    if sep:
        if not inspect.isclass(obj):
            return None
        obj = _getattrs(obj, tail.split("."))
    return init_of(obj)


def def_label(fun: Any) -> str:
    """A function's definition name: ``f``, ``Class.method``, or ``outer.inner``."""
    name = str(getattr(fun, "__qualname__", None) or getattr(fun, "__name__", "?"))
    return name.replace(".<locals>", "")


def init_of(obj: Any) -> Any:
    """A class's ``__init__`` when it is a Python function, else ``obj`` itself.

    Builtin classes and classes that only inherit ``object.__init__`` stay as
    they are, so they remain leaves.
    """
    if inspect.isclass(obj):
        init = getattr(obj, "__init__", None)
        if isinstance(init, types.FunctionType):
            return init
    return obj


def enclosing_class(fun: Any) -> Any:
    """The class a method is defined in, from its ``__qualname__``, or None."""
    owner = str(getattr(fun, "__qualname__", "")).split(".")[:-1]
    if not owner or "<locals>" in owner:
        return None
    obj = _getattrs(getattr(fun, "__globals__", {}).get(owner[0]), owner[1:])
    return obj if inspect.isclass(obj) else None


def _getattrs(obj: Any, attrs: list[str]) -> Any:
    for attr in attrs:
        if obj is None:
            return None
        try:
            obj = getattr(obj, attr)
        except Exception:
            return None
    return obj


def _lookup_dotted(name: str, fun: Any) -> Any:
    base, *rest = name.split(".")
    if base in ("self", "cls"):
        # bare `self` is the instance, not something to call
        return _getattrs(enclosing_class(fun), rest) if rest else None
    missing = object()
    obj = _closure_var(fun, base)
    if obj is None:
        obj = getattr(fun, "__globals__", {}).get(base, missing)
    if obj is missing:
        obj = getattr(builtins, base, missing)
    if obj is missing:
        return None
    return _getattrs(obj, rest)
