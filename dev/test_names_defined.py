"""Statisk navnesjekk: finn NameError-kandidater som py_compile ikke fanger.

NameError i en metode (f.eks. glemt import brukt i __init__) krasjer først
i runtime på HA-instansen — ikke ved py_compile. Denne testen parser alle
moduler med AST og finner Name-loads uten definisjon i scope.

Kjør sammen med test_schedule_logic.py.
"""
from __future__ import annotations

import ast
import builtins
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parent.parent
COMPONENT_DIR = REPO / "custom_components" / "church_heating"

BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__"}
FAILURES = []

for path in sorted(COMPONENT_DIR.glob("*.py")):
    tree = ast.parse(path.read_text(), filename=str(path))
    defined: set[str] = set(BUILTINS)

    def collect(node) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.Import, ast.ImportFrom)):
                for alias in child.names:
                    defined.add((alias.asname or alias.name).split(".")[0])
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defined.add(child.name)
                args = getattr(child, "args", None)
                if args:
                    for a in args.args + getattr(args, "kwonlyargs", []) + getattr(args, "posonlyargs", []):
                        defined.add(a.arg)
                collect(child)
            elif isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
                defined.add(child.id)
            elif isinstance(child, ast.arg):
                defined.add(child.arg)
            elif isinstance(child, ast.ExceptHandler) and child.name:
                defined.add(child.name)
            elif isinstance(child, ast.alias):
                pass
            else:
                collect(child)

    collect(tree)

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id not in defined:
                FAILURES.append(f"{path.name}:{node.lineno}: udefinert navn '{node.id}'")

if FAILURES:
    print("FEIL — udefinerte navn (blir NameError i runtime):")
    for f in FAILURES:
        print(f" - {f}")
    sys.exit(1)
print(f"Navnesjekk OK: ingen udefinerte navn i {len(list(COMPONENT_DIR.glob('*.py')))} moduler.")
