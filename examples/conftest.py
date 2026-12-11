"""Isolate sibling example directories when pytest runs them from the repository root."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

_EXAMPLES = Path(__file__).resolve().parent


def _evict_sibling_modules(keep_dir: Path) -> None:
    resolved = keep_dir.resolve()
    for name in list(sys.modules):
        mod = sys.modules.get(name)
        mod_file = getattr(mod, "__file__", None)
        if not mod_file:
            continue
        try:
            mod_path = Path(mod_file).resolve()
        except OSError:
            continue
        if _EXAMPLES in mod_path.parents and mod_path.parent != resolved:
            sys.modules.pop(name, None)


def _select_example_dir(example_dir: Path) -> None:
    resolved = example_dir.resolve()
    kept: list[str] = []
    for entry in sys.path:
        try:
            p = Path(entry).resolve()
        except OSError:
            kept.append(entry)
            continue
        if p.parent == _EXAMPLES and p != resolved:
            continue
        kept.append(entry)
    sys.path[:] = kept
    if str(resolved) not in sys.path:
        sys.path.insert(0, str(resolved))
    _evict_sibling_modules(example_dir)


class _IsolatedExampleModule(pytest.Module):
    def _getobj(self) -> Any:
        saved_path = list(sys.path)
        saved_modules = {
            name: mod
            for name, mod in sys.modules.items()
            if getattr(mod, "__file__", None) and _EXAMPLES in Path(mod.__file__).resolve().parents
        }
        unique = f"_earful_example_{self.path.parent.name}_{self.path.stem}"
        try:
            _select_example_dir(self.path.parent)
            spec = importlib.util.spec_from_file_location(unique, self.path)
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            sys.modules[unique] = module
            spec.loader.exec_module(module)
            return module
        finally:
            sys.modules.pop(unique, None)
            for name in list(sys.modules):
                mod = sys.modules.get(name)
                mod_file = getattr(mod, "__file__", None)
                if mod_file and _EXAMPLES in Path(mod_file).resolve().parents:
                    sys.modules.pop(name, None)
            sys.modules.update(saved_modules)
            sys.path[:] = saved_path


def pytest_pycollect_makemodule(
    module_path: Path, parent: pytest.Collector
) -> pytest.Module | None:
    if (
        module_path.parent.parent.resolve() == _EXAMPLES
        and Path.cwd().resolve() != module_path.parent.resolve()
    ):
        return _IsolatedExampleModule.from_parent(parent, path=module_path)
    return None
