"""Run single-site AST mutations against the framework-free checker tests."""

from __future__ import annotations

import ast
import importlib
import io
import multiprocessing as mp
import os
import pickle
import sys
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from functools import cache, cached_property
from pathlib import Path
from types import CodeType, FunctionType, ModuleType
from typing import Any, cast
from unittest.mock import patch

import pytest
from _pytest.runner import runtestprotocol

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src"
CORE = SOURCE / "earful/core"
TARGETS = [
    CORE / "outcome.py",
    *(p for p in sorted((CORE / "checker").glob("*.py")) if p.name != "contracts.py"),
]
TESTS = [
    "tests/test_pre_101_core.py",
    "tests/test_single_slips_core.py",
    "tests/test_fault_targeting_and_al.py",
    "tests/test_rule_agreement.py",
    "tests/test_checker.py",
    "tests/test_temporal_and_policies.py",
    "tests/test_hardening_core.py",
    "tests/test_ledger_v2.py",
    "tests/test_cli.py",
]

_SWAP: dict[type[ast.AST], type[ast.AST]] = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.And: ast.Or,
    ast.Or: ast.And,
}


@dataclass(frozen=True)
class Mutation:
    path: str
    function: str
    node: int
    index: int
    line: int
    column: int
    old: str
    new: str
    end: int

    @property
    def name(self) -> str:
        return (
            f"{Path(self.path).relative_to(ROOT)}:{self.line}:{self.column} {self.old} → {self.new}"
        )


def _seq(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Subscript)
        and isinstance(node.slice, ast.Constant)
        and node.slice.value == "seq"
    )


def _sites(node: ast.AST) -> Iterator[tuple[int, str, str]]:
    if isinstance(node, ast.Compare):
        operands = [node.left, *node.comparators]
        for i, operator in enumerate(node.ops):
            kind = type(operator)
            if kind not in _SWAP:
                continue
            # Distinct ledger events have a unique sequence number.
            if kind in (ast.Lt, ast.LtE, ast.Gt, ast.GtE) and any(
                _seq(one) for one in operands[i : i + 2]
            ):
                continue
            yield i, kind.__name__, _SWAP[kind].__name__
    elif isinstance(node, ast.BoolOp):
        yield 0, type(node.op).__name__, _SWAP[type(node.op)].__name__
    elif (
        isinstance(node, ast.Return)
        and isinstance(node.value, ast.Constant)
        and type(node.value.value) is bool
    ):
        yield 0, str(node.value.value), str(not node.value.value)


def mutations(tree: ast.Module, path: str) -> list[Mutation]:
    """Find candidate operators inside functions. A nested function is compiled with its owner."""
    result = []
    positions = {id(node): i for i, node in enumerate(ast.walk(tree))}

    def visit(node: ast.AST, owner: str = "", cls: str = "") -> None:
        if (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "TYPE_CHECKING"
        ):
            for child in node.orelse:
                visit(child, owner, cls)
            return
        if isinstance(node, ast.ClassDef) and not owner:
            cls += f"{node.name}."
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not owner:
            owner = cls + node.name
        if owner:
            for index, old, new in _sites(node):
                assert isinstance(node, (ast.Compare, ast.BoolOp, ast.Return))
                result.append(
                    Mutation(
                        path,
                        owner,
                        positions[id(node)],
                        index,
                        node.lineno,
                        node.col_offset + 1,
                        old,
                        new,
                        node.end_lineno or node.lineno,
                    )
                )
        for subnode in ast.iter_child_nodes(node):
            visit(subnode, owner, cls)

    visit(tree)
    return result


@cache
def _nodes(tree: ast.Module) -> tuple[ast.AST, ...]:
    return tuple(ast.walk(tree))


@cache
def _definition(tree: ast.Module, name: str) -> ast.Module:
    """The owning function or method and the future imports that govern compilation."""
    head, _, tail = name.partition(".")
    root = next(
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and node.name == head
    )
    if isinstance(root, ast.ClassDef) and tail and "." not in tail:
        methods = [
            node
            for node in root.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == tail
        ]
        isolated = ast.ClassDef(**vars(root) | {"body": methods})
        root = isolated
    imports = [
        node
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == "__future__"
    ]
    return ast.Module(body=[*imports, root], type_ignores=[])


def changed_code(tree: ast.Module, mutation: Mutation) -> CodeType:
    """Compile one change and restore the shared AST for the next candidate."""
    node = _nodes(tree)[mutation.node]
    old: ast.AST
    if isinstance(node, ast.Compare):
        old = node.ops[mutation.index]
        node.ops[mutation.index] = cast(ast.cmpop, _SWAP[type(old)]())
    elif isinstance(node, ast.BoolOp):
        old = node.op
        node.op = cast(ast.boolop, _SWAP[type(old)]())
    else:
        assert isinstance(node, ast.Return) and isinstance(node.value, ast.Constant)
        old = node.value
        node.value = ast.copy_location(ast.Constant(not old.value), old)
    try:
        code = compile(_definition(tree, mutation.function), mutation.path, "exec")
    finally:
        if isinstance(node, ast.Compare):
            assert isinstance(old, ast.cmpop)
            node.ops[mutation.index] = old
        elif isinstance(node, ast.BoolOp):
            assert isinstance(old, ast.boolop)
            node.op = old
        else:
            assert isinstance(old, ast.Constant)
            node.value = old
    for name in mutation.function.split("."):
        code = next(
            const
            for const in code.co_consts
            if isinstance(const, CodeType) and const.co_name == name
        )
    return code


def _module(path: Path) -> ModuleType:
    parts = path.relative_to(SOURCE).with_suffix("").parts
    return importlib.import_module(".".join(parts[:-1] if parts[-1] == "__init__" else parts))


def _function(module: ModuleType, name: str) -> FunctionType:
    owner = module
    value = None
    for part in name.split("."):
        value = vars(owner)[part]
        owner = value
    if isinstance(value, property):
        value = value.fget
    if isinstance(value, cached_property):
        value = value.func
    if isinstance(value, (staticmethod, classmethod)):
        value = value.__func__
    assert isinstance(value, FunctionType), name
    return value


class Selection:
    """Collect once and record which tests execute each checker source line."""

    def __init__(self, targets: set[str], run: Callable[[], None]) -> None:
        self.targets = targets
        self.run = run
        self.items: list[pytest.Item] = []
        self.coverage: dict[tuple[str, int], list[int]] = defaultdict(list)

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtestloop(self, session: pytest.Session) -> bool:
        if session.testsfailed:
            return True
        self.items = list(session.items)
        for index, item in enumerate(self.items):
            for location in self._observe(item):
                self.coverage[location].append(index)
        self.run()
        return True

    def _observe(self, item: pytest.Item) -> set[tuple[str, int]]:
        touched: set[tuple[str, int]] = set()

        def line(frame, event, arg):
            if event == "line":
                touched.add((frame.f_code.co_filename, frame.f_lineno))
            return line

        def trace(frame, event, arg):
            if event == "call" and frame.f_code.co_filename in self.targets:
                return line
            return None

        previous = sys.gettrace()
        sys.settrace(trace)
        try:
            reports = runtestprotocol(item, log=False)
        finally:
            sys.settrace(previous)
        for report in reports:
            if report.failed:
                pytest.exit(f"unmutated checker test failed: {report.nodeid}\n{report.longrepr}")
        return touched


_SELECTION: Selection
_TREES: dict[str, ast.Module]
_MODULES: dict[str, ModuleType]


def _with_tests(run: Callable[[], None]) -> None:
    global _SELECTION, _TREES, _MODULES
    _TREES = {str(path): ast.parse(path.read_text()) for path in TARGETS}
    _MODULES = {str(path): _module(path) for path in TARGETS}
    _SELECTION = Selection(set(_TREES), run)
    checker = _MODULES[str(CORE / "checker/__init__.py")]
    validate = checker.validity

    validated: dict[bytes, tuple[str, ...]] = {}

    def validity(events: list[dict[str, Any]]) -> list[str]:
        # Schema validation is outside the mutation targets. Reuse it only for
        # identical inputs, keeping tuple and list types distinct.
        try:
            key = pickle.dumps(events, protocol=4)
        except (AttributeError, pickle.PicklingError, TypeError):
            return validate(events)
        reasons = validated.get(key)
        if reasons is None:
            reasons = validated[key] = tuple(validate(events))
        return list(reasons)

    with (
        patch.object(checker, "validity", validity),
        redirect_stdout(io.StringIO()) as output,
        redirect_stderr(output),
    ):
        status = pytest.main(
            ["-q", "-p", "no:cacheprovider", "-m", "not slow", *(str(ROOT / t) for t in TESTS)],
            plugins=[_SELECTION],
        )
    if status != 0:
        raise RuntimeError(output.getvalue())


def _kill(mutation: Mutation) -> bool:
    ranked: set[int] = set()
    for line in range(mutation.line, mutation.end + 1):
        ranked.update(_SELECTION.coverage.get((mutation.path, line), ()))
    if not ranked:
        return False
    function = _function(_MODULES[mutation.path], mutation.function)
    original = function.__code__
    function.__code__ = changed_code(_TREES[mutation.path], mutation)
    try:
        # Tests designed around individual checker conditions tend to find the change
        # faster than the large parametrized golden cases.
        for index in sorted(ranked, key=lambda i: ("[" in _SELECTION.items[i].nodeid, i)):
            reports = runtestprotocol(_SELECTION.items[index], log=False)
            if any(report.failed for report in reports):
                return True
    finally:
        function.__code__ = original
    return False


def passes_floor(killed: int, total: int, floor: float) -> bool:
    return total > 0 and killed / total >= floor


def _spawn_chunk(candidates: list[Mutation]) -> list[bool]:
    caught: list[bool] = []
    _with_tests(lambda: caught.extend(map(_kill, candidates)))
    return caught


def run(floor: float, workers: int | None = None) -> int:
    candidates = [
        candidate
        for path in TARGETS
        for candidate in mutations(ast.parse(path.read_text()), str(path))
    ]
    if not candidates:
        print("Checker AST mutations: no candidate operators.")
        return 1
    n = min(8, os.cpu_count() or 1) if workers is None else workers
    if "fork" in mp.get_all_start_methods():
        context = mp.get_context("fork")
        caught: list[bool] = []

        def fork_tests() -> None:
            # Stay inside the pytest session so fixture hooks and captures remain active.
            with context.Pool(n) as pool:
                caught.extend(pool.map(_kill, candidates))

        _with_tests(fork_tests)
    else:
        size = (len(candidates) + n - 1) // n
        chunks = [candidates[i : i + size] for i in range(0, len(candidates), size)]
        with mp.get_context("spawn").Pool(n) as pool:
            caught = [outcome for chunk in pool.map(_spawn_chunk, chunks) for outcome in chunk]
    killed, total = sum(caught), len(candidates)
    print(f"Checker AST mutations: {killed}/{total} killed ({killed / max(1, total):.1%}).")
    good = passes_floor(killed, total, floor)
    if not good:
        print(f"Required: {floor:.1%}. Surviving changes:")
        for mutant, was_caught in zip(candidates, caught):
            if not was_caught:
                print(f"  {mutant.name}")
    return int(not good)
