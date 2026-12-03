"""Verify that adapters expose and directly exercise every seam."""

import ast
from pathlib import Path


def assert_seams_exercised(seams, test_file):
    folder = Path(seams.__file__).parent
    defined = {
        node.name
        for path in folder.glob("*.py")
        for node in ast.parse(path.read_text()).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not node.name.startswith("_")
    }
    exported = {
        name
        for name in seams.__all__
        if callable(getattr(seams, name)) and not isinstance(getattr(seams, name), type)
    }
    called = {
        node.func.attr
        for node in ast.walk(ast.parse(Path(test_file).read_text()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "seams"
    }
    assert exported == defined
    assert called == exported
