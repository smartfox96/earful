"""Load an application's Python file and write its import relative to the generated test."""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import inspect
import keyword
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .patches import Patches


def _package_info(path: Path) -> tuple[Path, str] | None:
    """If ``path`` lives inside a Python package (parents with ``__init__.py``), return
    ``(package_root_parent, dotted_module_name)``."""
    stem = path.stem
    if not stem.isidentifier() or keyword.iskeyword(stem):
        return None
    parts = [stem]
    cur = path.parent
    while (
        (cur / "__init__.py").is_file()
        and cur.name.isidentifier()
        and not keyword.iskeyword(cur.name)
    ):
        parts.append(cur.name)
        cur = cur.parent
    if len(parts) < 2:
        return None
    return cur, ".".join(reversed(parts))


@dataclass(frozen=True)
class FileTarget:
    path: Path
    name: str
    target: Any
    package_root: Path | None = None
    module_name: str | None = None

    @classmethod
    def read(cls, reference: str) -> FileTarget | None:
        left, separator, name = reference.partition(":")
        if not separator or not (left.endswith(".py") or any(c in left for c in ("/", "\\", "-"))):
            return None
        path = next((p.resolve() for p in (Path(left), Path(f"{left}.py")) if p.is_file()), None)
        if path is None:
            if left.endswith(".py") or "/" in left or "\\" in left:
                raise ValueError(f"no file {left}")
            return None
        if keyword.iskeyword(name):
            raise ValueError("the object name is a Python keyword and cannot appear in an import")
        if not name.isidentifier():
            raise ValueError(f"{name!r} is not a Python object name")
        pkg = _package_info(path)
        if pkg is not None:
            pkg_root, dotted = pkg
            on_path = Patches()
            if str(pkg_root) not in sys.path:
                on_path.insert(sys.path, 0, str(pkg_root))
            try:
                module = importlib.import_module(dotted)
            except Exception as exc:
                raise ValueError(f"cannot load {reference!r}: {exc}") from exc
            finally:
                on_path.undo()
            if not hasattr(module, name):
                raise ValueError(f"{path.name} has no {name!r}")
            return cls(path, name, getattr(module, name), pkg_root, dotted)
        module_name = "_earful_target_" + hashlib.sha256(os.fsencode(path)).hexdigest()[:16]
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ValueError(f"cannot load Python module from {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        on_path = Patches()
        on_path.insert(sys.path, 0, str(path.parent))
        try:
            spec.loader.exec_module(module)
        except Exception as exc:
            sys.modules.pop(spec.name, None)
            raise ValueError(f"cannot load {reference!r}: {exc}") from exc
        finally:
            on_path.undo()
        if not hasattr(module, name):
            sys.modules.pop(spec.name, None)
            raise ValueError(f"{path.name} has no {name!r}")
        return cls(path, name, getattr(module, name))

    def imports(self, directory: Path, *, alias: str | None = None) -> list[str]:
        bound = alias or self.name
        if self.module_name is not None and self.package_root is not None:
            stmt = (
                f"from {self.module_name} import {self.name} as {alias}"
                if alias and alias != self.name
                else f"from {self.module_name} import {self.name}"
            )
            if self.package_root == directory.resolve():
                return [stmt]
            rel_root = os.path.relpath(self.package_root, directory.resolve())
            return [
                "import sys",
                "from pathlib import Path",
                "",
                f"_ROOT = str((Path(__file__).resolve().parent / {rel_root!r}).resolve())",
                "if _ROOT not in sys.path:",
                "    sys.path.insert(0, _ROOT)",
                "",
                stmt,
            ]
        if (
            self.path.parent == directory.resolve()
            and self.path.stem.isidentifier()
            and not keyword.iskeyword(self.path.stem)
        ):
            if alias and alias != self.name:
                return [f"from {self.path.stem} import {self.name} as {alias}"]
            return [f"from {self.path.stem} import {self.name}"]
        relative = os.path.relpath(self.path, directory.resolve())
        assignment = f"    path = Path(__file__).resolve().parent / {relative!r}"
        path_lines = [assignment]
        if len(assignment) > 100:
            path_lines = [
                "    path = Path(__file__).resolve().parent / (",
                *(f"        {relative[i : i + 32]!r}" for i in range(0, len(relative), 32)),
                "    )",
            ]
        return [
            "import importlib.util",
            "import sys",
            "from pathlib import Path",
            "",
            "",
            "def _load_target():",
            *path_lines,
            '    spec = importlib.util.spec_from_file_location(f"{__name__}_target", path)',
            "    module = importlib.util.module_from_spec(spec)",
            "    sys.modules[spec.name] = module",
            "    sys.path.insert(0, str(path.parent))",
            "    try:",
            "        spec.loader.exec_module(module)",
            f"        return module.{self.name}",
            "    finally:",
            "        sys.path.remove(str(path.parent))",
            "",
            "",
            f"{bound} = _load_target()",
        ]


def entrypoint_kind(target: Any) -> str | None:
    if not inspect.iscoroutinefunction(target):
        return None
    params = [
        p
        for p in inspect.signature(target).parameters.values()
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    ]
    if not params:
        return None
    first = params[0]
    if first.name == "llm" or "LLMService" in str(first.annotation):
        return None
    if first.name in {"transport", "runner_args"} or any(
        hint in str(first.annotation) for hint in ("BaseTransport", "RunnerArguments")
    ):
        return "pipecat-ai"
    if first.name in {"ctx", "job_ctx", "context"} or "JobContext" in str(first.annotation):
        return "livekit-agents"
    globs = getattr(target, "__globals__", None) or {}
    roots = {
        str(getattr(value, "__module__", "") or getattr(value, "__name__", "")).split(".")[0]
        for value in globs.values()
    }
    if "livekit" in roots and "pipecat" not in roots:
        return "livekit-agents"
    if "pipecat" in roots and "livekit" not in roots:
        return "pipecat-ai"
    if "livekit" in roots:
        return "livekit-agents"
    return "pipecat-ai" if importlib.util.find_spec("pipecat") else "livekit-agents"
