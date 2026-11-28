"""Runs inside the sandbox process. Reads {"code", "inputs"} JSON on stdin, writes JSON on stdout.

The code is checked against an AST allow-list before it runs: only a few pure-computation
modules can be imported, no names starting with "_", no file, network, eval or introspection
builtins. It must assign its answer to `result`. This file uses only the standard library so it
can also run unchanged in a minimal container.
"""

from __future__ import annotations

import ast
import contextlib
import io
import json
import sys

ALLOWED_MODULES = {"math", "statistics", "decimal", "fractions", "datetime", "itertools", "collections"}
BANNED_NAMES = {
    "open",
    "exec",
    "eval",
    "compile",
    "__import__",
    "globals",
    "locals",
    "vars",
    "getattr",
    "setattr",
    "delattr",
    "input",
    "breakpoint",
    "help",
    "exit",
    "quit",
    "memoryview",
    "classmethod",
    "staticmethod",
    "super",
    "type",
    "object",
    "dir",
    "id",
}
SAFE_BUILTINS = {
    name: getattr(__builtins__, name) if hasattr(__builtins__, name) else __builtins__[name]  # type: ignore[index]
    for name in (
        "abs",
        "all",
        "any",
        "bool",
        "dict",
        "divmod",
        "enumerate",
        "filter",
        "float",
        "format",
        "frozenset",
        "int",
        "isinstance",
        "len",
        "list",
        "map",
        "max",
        "min",
        "pow",
        "print",
        "range",
        "reversed",
        "round",
        "set",
        "sorted",
        "str",
        "sum",
        "tuple",
        "zip",
        "ValueError",
        "ZeroDivisionError",
        "KeyError",
        "IndexError",
        "TypeError",
        "Exception",
    )
}
MAX_CODE = 6000


class Rejected(Exception):
    pass


def check(code: str) -> None:
    if len(code) > MAX_CODE:
        raise Rejected(f"Code is longer than {MAX_CODE} characters.")
    tree = ast.parse(code, mode="exec")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in ALLOWED_MODULES:
                    raise Rejected(f"import {a.name} is not allowed")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] not in ALLOWED_MODULES or node.level:
                raise Rejected(f"from {node.module} import ... is not allowed")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise Rejected(f"attribute {node.attr} is not allowed")
        elif isinstance(node, ast.Name) and (node.id in BANNED_NAMES or node.id.startswith("__")):
            raise Rejected(f"name {node.id} is not allowed")
        elif isinstance(node, ast.Global | ast.Nonlocal | ast.AsyncFunctionDef | ast.Await):
            raise Rejected(f"{type(node).__name__} is not allowed")


def _guarded_import(
    name: str, globals_: object = None, locals_: object = None, fromlist: tuple[str, ...] = (), level: int = 0
) -> object:
    if name.split(".")[0] not in ALLOWED_MODULES or level:
        raise ImportError(f"import {name} is not allowed")
    return __import__(name, globals_, locals_, fromlist, level)


def to_jsonable(value: object) -> object:
    from decimal import Decimal
    from fractions import Fraction

    if isinstance(value, Decimal | Fraction):
        return float(value)
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [to_jsonable(v) for v in value]
    if isinstance(value, float | int | str | bool) or value is None:
        return value
    return str(value)


def main() -> None:
    req = json.loads(sys.stdin.read())
    out: dict[str, object] = {"ok": False}
    buf = io.StringIO()
    try:
        check(req["code"])
        builtins = dict(SAFE_BUILTINS)
        builtins["__import__"] = _guarded_import
        env: dict[str, object] = {"__builtins__": builtins, "data": req.get("inputs", {})}
        with contextlib.redirect_stdout(buf):
            exec(compile(req["code"], "<step>", "exec"), env)
        if "result" not in env:
            raise Rejected("Code must assign its answer to `result`.")
        out = {"ok": True, "result": to_jsonable(env["result"])}
    except Rejected as exc:
        out = {"ok": False, "error": f"Rejected: {exc}"}
    except SyntaxError as exc:
        out = {"ok": False, "error": f"SyntaxError: {exc}"}
    except Exception as exc:  # the step's own runtime error, reported back to the planner
        out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    out["stdout"] = buf.getvalue()[-2000:]
    sys.stdout.write(json.dumps(out))


if __name__ == "__main__":
    main()
