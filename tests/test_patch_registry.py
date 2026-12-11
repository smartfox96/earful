"""Earful changes an object it did not create only through ``earful.scripted.patches``, so
that every change it makes to the application is undone when the run ends.

The rule applies to every module of ``src/earful`` but the registry and the core (see
``CORE``). A write is an attribute or item assignment, augmented assignment or deletion,
``setattr``, ``delattr``, a call of a list, dict or set mutator, or a ``unittest.mock``
patch. The object written to is Earful's own when it is:

- ``self`` or ``cls`` in a method of a class defined in Earful;
- a new object: a display, a comprehension, a ``def``, a ``lambda``, a constant, a call
  of a builtin container, a copy (``copy``, ``replace``, ``asdict``) or a call of a
  CapWords name (a constructor), or a part of a deep copy;
- of an own type: a class defined in Earful or a builtin container, read from the
  annotation of a name, an attribute, a function's return or a container's elements;
- the ``*args`` and ``**kwargs`` of a call, which Python builds afresh;
- an attribute of an object Earful constructed from a framework class, or one Earful never
  assigns on an instance of an Earful class that extends a framework class: the framework
  built it inside Earful's object.

An annotation decides alone where there is one, since mypy checks every assignment against
it. Anything else is the application's or a library's.

False negatives: a call of a framework method that changes its receiver (``session.on``,
``logger.disable``, ``update_tools``); an annotation that lies, as ``dict[str, Any]`` given
the application's dict; a CapWords factory that returns a shared object; an application
object passed to the constructor of a framework object Earful builds, then written through
that object; and a write in the core to a value the application handed it.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
PACKAGE = SRC / "earful"
REGISTRY = PACKAGE / "scripted" / "patches.py"
# Not scanned: the core imports no framework, adapter or scripted module
# (test_core_boundary), and meets an application object only as a value handed to it.
CORE = PACKAGE / "core"

# Writes the rule flags and Earful makes on purpose, by module and function.
EXEMPT = {
    ("livekit/seams/providers.py", "mark_witnessed"): "marks a function Earful defined, at import",
    ("scripted/clock_models.py", "_patch_new_models"): "writes into the plain copy _to_plain made",
    ("scripted/entropy.py", "_schema_calendar"): "gives a module imported under the patch "
    "the datetime an unpatched import gives",
    ("scripted/entropy.py", "_restore_newly_imported"): "the same, for application modules",
    ("scripted/ceilings.py", "finish"): "stops asyncio warning of tasks the run has reported",
    ("scripted/provider_errors.py", "_record"): "marks an exception a scripted party raised, "
    "for the loop's handler, which runs in another context and may run after the run",
    ("scripted/scaffold_target.py", "read"): "a module loaded stays loaded, as an import does",
    (
        "scripted/scenario.py",
        "_isolated_init",
    ): "gives a fresh spawned worker the parent's import path",
    ("pytest_plugin.py", "earful"): "pytest gives a plugin the item's stash to keep state in",
    ("pytest_plugin.py", "pytest_runtest_makereport"): "pytest gives the hook the report to fill",
}
MOCK_PATCHES = frozenset(
    {"mock.patch", "mock.patch.object", "mock.patch.dict", "patch", "patch.object", "patch.dict"}
)

CONTAINERS = frozenset(
    {
        "dict",
        "list",
        "set",
        "bytearray",
        "defaultdict",
        "deque",
        "OrderedDict",
        "Counter",
        "WeakSet",
        "WeakKeyDictionary",
        "WeakValueDictionary",
    }
)
OWN_TYPES = CONTAINERS | {"Dict", "List", "Set", "DefaultDict"}
GENERICS = OWN_TYPES | {
    "frozenset",
    "tuple",
    "Mapping",
    "MutableMapping",
    "Sequence",
    "MutableSequence",
    "Iterable",
    "Iterator",
    "Collection",
    "ContextVar",
}
# Calls that return a new object: copies, and the builtins and methods that build one.
NEW = CONTAINERS | {
    "copy",
    "deepcopy",
    "replace",
    "asdict",
    "astuple",
    "sorted",
    "split",
    "sha256",
    "makeLogRecord",
    "fromkeys",
}
DEEP = frozenset({"deepcopy", "asdict", "astuple"})
ELEMENT_READS = frozenset({"get", "pop", "setdefault"})
MUTATORS = frozenset(
    {
        "append",
        "extend",
        "insert",
        "remove",
        "pop",
        "popitem",
        "clear",
        "update",
        "setdefault",
        "add",
        "discard",
        "sort",
        "reverse",
    }
)
FRESH = (
    ast.Constant,
    ast.Dict,
    ast.List,
    ast.Set,
    ast.DictComp,
    ast.ListComp,
    ast.SetComp,
    ast.GeneratorExp,
    ast.Lambda,
    ast.JoinedStr,
)
OWN = "own"
FOREIGN = "foreign"
IMPORTED = "imported"  # a module, class or function another package defines


def _final_name(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):  # a call of ``set[str]``
        return _final_name(node.value)
    return None


def _is_capword(name: str) -> bool:
    name = name.lstrip("_")
    return name[:1].isupper() and not name.isupper()


def _parsed(node: ast.expr | None) -> ast.expr | None:
    """An annotation, with a string annotation parsed."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return ast.parse(node.value, mode="eval").body
    return node


def _without_none(node: ast.expr | None) -> ast.expr | None:
    node = _parsed(node)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        sides = [s for s in (node.left, node.right) if not _is_none(s)]
        return _without_none(sides[0]) if len(sides) == 1 else node
    if isinstance(node, ast.Subscript) and _final_name(node.value) == "Optional":
        return _without_none(node.slice)
    return node


def _is_none(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _element(annotation: ast.expr | None, index: int = -1) -> ast.expr | None:
    """The element type a container annotation names: a dict's value, a list's item."""
    annotation = _without_none(annotation)
    if not isinstance(annotation, ast.Subscript) or _final_name(annotation.value) not in GENERICS:
        return None
    args = annotation.slice
    if isinstance(args, ast.Tuple):
        return args.elts[index] if args.elts else None
    return args


@dataclass(eq=False)
class Typed:
    """An annotation and the module it was written in."""

    annotation: ast.expr | None
    module: Module


@dataclass(eq=False)
class Binding:
    """What a name or attribute was bound to: a kind, a type, a value, or an element."""

    kind: str = ""
    typed: Typed | None = None
    value: ast.expr | None = None
    element_of: ast.expr | None = None  # a loop over this iterable
    scope: Scope | None = None


@dataclass(eq=False)
class Function:
    returns: Typed


@dataclass(eq=False)
class ClassInfo:
    name: str
    module: Module
    bases: list[ast.expr]
    attrs: dict[str, list[Binding]] = field(default_factory=dict)
    methods: dict[str, Function] = field(default_factory=dict)


@dataclass(eq=False)
class Scope:
    module: Module
    parent: Scope | None = None
    names: dict[str, list[Binding]] = field(default_factory=dict)
    functions: dict[str, Function] = field(default_factory=dict)
    owner: ClassInfo | None = None  # the class of ``self`` in a method
    self_name: str | None = None

    def bind(self, name: str, binding: Binding) -> None:
        self.names.setdefault(name, []).append(binding)

    def chain(self) -> Iterator[Scope]:
        scope: Scope | None = self
        while scope is not None:
            yield scope
            scope = scope.parent

    def lookup(self, name: str) -> list[Binding]:
        return next((s.names[name] for s in self.chain() if name in s.names), [])

    def function(self, name: str) -> Function | None:
        for scope in self.chain():
            if name in scope.names:
                return scope.functions.get(name)
        return None

    def method_owner(self, name: str) -> ClassInfo | None:
        """The class whose ``self`` this name is, if it is one."""
        for scope in self.chain():
            if scope.self_name == name:
                return scope.owner
            if name in scope.names:
                return None
        return None


@dataclass(eq=False)
class Module:
    path: Path
    tree: ast.Module
    classes: dict[str, ClassInfo] = field(default_factory=dict)
    # A name imported from Earful: the module, and the name in it (None for the module).
    earful: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    scope: Scope = field(init=False)

    def __post_init__(self) -> None:
        self.scope = Scope(self)

    @property
    def name(self) -> str:
        parts = self.path.relative_to(SRC).with_suffix("").parts
        return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)

    def absolute(self, node: ast.ImportFrom) -> str:
        """The module a ``from`` import reads from."""
        if not node.level:
            return node.module or ""
        package = self.name.split(".")
        if self.path.name != "__init__.py":
            package = package[:-1]
        base = package[: len(package) - (node.level - 1)]
        return ".".join([*base, *([node.module] if node.module else [])])


Definition = Module | ClassInfo | Function | None


class Binder(ast.NodeVisitor):
    """Records the bindings of one module: names, ``self`` attributes, functions, classes."""

    def __init__(self, module: Module) -> None:
        self.module = module
        self.scope = module.scope

    def _bind(self, target: ast.expr, binding: Binding) -> None:
        if isinstance(target, ast.Name):
            self.scope.bind(target.id, binding)
        elif isinstance(target, ast.Starred):
            self._bind(target.value, Binding(OWN))
        elif isinstance(target, (ast.Tuple, ast.List)):
            for index, element in enumerate(target.elts):
                self._bind(element, self._unpacked(binding, index, len(target.elts)))
        elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
            owner = self.scope.method_owner(target.value.id)
            if owner is not None:
                owner.attrs.setdefault(target.attr, []).append(binding)

    def _unpacked(self, binding: Binding, index: int, size: int) -> Binding:
        value = binding.value
        if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == size:
            return Binding(value=value.elts[index], scope=binding.scope)
        if isinstance(value, ast.Call):
            return Binding(value=ast.Subscript(value, ast.Constant(index)), scope=binding.scope)
        walked = binding.element_of
        if isinstance(walked, ast.Call) and _final_name(walked.func) == "zip":
            if index < len(walked.args):
                return Binding(element_of=walked.args[index], scope=binding.scope)
        elif walked is not None and index == size - 1:
            return Binding(element_of=walked, scope=binding.scope)
        return Binding(FOREIGN)

    def _typed(self, annotation: ast.expr | None) -> Typed | None:
        return Typed(annotation, self.module) if annotation is not None else None

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            own = alias.name.split(".")[0] == "earful"
            local = alias.asname or alias.name.split(".")[0]
            self.scope.bind(local, Binding(OWN if own else IMPORTED))
            if own:
                self.module.earful[local] = (alias.name if alias.asname else "earful", None)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        source = self.module.absolute(node)
        own = source.split(".")[0] == "earful"
        for alias in node.names:
            local = alias.asname or alias.name
            self.scope.bind(local, Binding(OWN if own else IMPORTED))
            if own:
                self.module.earful[local] = (source, alias.name)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._bind(target, Binding(value=node.value, scope=self.scope))
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        binding = Binding(typed=self._typed(node.annotation), value=node.value, scope=self.scope)
        self._bind(node.target, binding)
        self.generic_visit(node)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self._bind(node.target, Binding(value=node.value, scope=self.scope))
        self.generic_visit(node)

    def visit_Assert(self, node: ast.Assert) -> None:
        test = node.test
        if (
            isinstance(test, ast.Call)
            and _final_name(test.func) == "isinstance"
            and len(test.args) == 2
            and isinstance(test.args[0], ast.Name)
        ):  # ``assert isinstance(x, Cls)`` types ``x``
            self.scope.bind(test.args[0].id, Binding(typed=self._typed(test.args[1])))
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        self._bind(node.target, Binding(element_of=node.iter, scope=self.scope))
        self.generic_visit(node)

    visit_AsyncFor = visit_For  # type: ignore[assignment]

    def visit_withitem(self, node: ast.withitem) -> None:
        if node.optional_vars is not None:
            self._bind(node.optional_vars, Binding(FOREIGN))
        self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.scope.bind(node.name, Binding(FOREIGN))
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        self.scope.bind(node.name, Binding(OWN))
        info = ClassInfo(node.name, self.module, node.bases)
        self.module.classes[node.name] = info
        outer = self.scope
        self.scope = Scope(self.module, parent=outer)
        for statement in node.body:
            if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
                info.attrs.setdefault(statement.target.id, []).append(
                    Binding(typed=self._typed(statement.annotation))
                )
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._function(statement, owner=info)
            else:
                self.visit(statement)
        self.scope = outer

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._function(node, owner=None)

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def visit_Lambda(self, node: ast.Lambda) -> None:
        outer = self.scope
        self.scope = Scope(self.module, parent=outer)
        for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
            self.scope.bind(arg.arg, Binding(FOREIGN))
        node.scope = self.scope  # type: ignore[attr-defined]
        self.visit(node.body)
        self.scope = outer

    def _function(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef, owner: ClassInfo | None
    ) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        function = Function(Typed(node.returns, self.module))
        if owner is not None:
            owner.methods[node.name] = function
        else:
            self.scope.functions[node.name] = function
        self.scope.bind(node.name, Binding(OWN))
        outer = self.scope
        scope = Scope(self.module, parent=outer, owner=owner)
        positional = [*node.args.posonlyargs, *node.args.args]
        static = any(_final_name(d) == "staticmethod" for d in node.decorator_list)
        if owner is not None and positional and not static:
            scope.self_name = positional[0].arg
        for arg in [*positional, *node.args.kwonlyargs]:
            if arg.arg == scope.self_name:
                scope.bind(arg.arg, Binding(OWN))
            else:
                scope.bind(arg.arg, Binding(FOREIGN, typed=self._typed(arg.annotation)))
        for extra in (node.args.vararg, node.args.kwarg):
            if extra is not None:
                scope.bind(extra.arg, Binding(OWN))
        node.scope = scope  # type: ignore[union-attr]
        self.scope = scope
        for statement in node.body:
            self.visit(statement)
        self.scope = outer


class Judge:
    """Decides whether an expression is an object Earful created."""

    def __init__(self, modules: list[Module]) -> None:
        self.modules = {module.name: module for module in modules}
        self._busy: set[int] = set()

    # Names

    def _resolve(self, module_name: str, name: str | None, depth: int = 0) -> Definition:
        """What ``from module_name import name`` gives, following re-exports."""
        if name is None or f"{module_name}.{name}" in self.modules:
            return self.modules.get(module_name if name is None else f"{module_name}.{name}")
        module = self.modules.get(module_name)
        if module is None or depth > 8:
            return None
        return self._local(name, module, depth + 1)

    def _local(self, name: str, module: Module, depth: int = 0) -> Definition:
        """What a module-level name of ``module`` is, where Earful defines it."""
        if name in module.classes:
            return module.classes[name]
        if name in module.scope.functions:
            return module.scope.functions[name]
        if name in module.earful:
            return self._resolve(*module.earful[name], depth=depth)
        return None

    def definition(self, node: ast.expr, module: Module) -> Definition:
        """The Earful module, class or function a name or dotted name refers to."""
        if isinstance(node, ast.Name):
            return self._local(node.id, module)
        if isinstance(node, ast.Attribute):
            outer = self.definition(node.value, module)
            if isinstance(outer, Module):
                return self._resolve(outer.name, node.attr)
        return None

    # Types

    def class_in(self, typed: Typed | None) -> ClassInfo | None:
        """The Earful class an annotation names, if it names one."""
        if typed is None:
            return None
        node = _without_none(typed.annotation)
        found = self.definition(node, typed.module) if node is not None else None
        return found if isinstance(found, ClassInfo) else None

    def own_type(self, typed: Typed | None) -> bool:
        if typed is None:
            return False
        node = _parsed(typed.annotation)
        if node is None:
            return False
        if _is_none(node):
            return True
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return all(self.own_type(Typed(side, typed.module)) for side in (node.left, node.right))
        if isinstance(node, ast.Subscript):
            if _final_name(node.value) == "Optional":
                return self.own_type(Typed(node.slice, typed.module))
            return _final_name(node.value) in OWN_TYPES
        return _final_name(node) in OWN_TYPES or self.class_in(typed) is not None

    def _element_type(self, container: ast.expr, scope: Scope, index: int = -1) -> Typed | None:
        typed = self.type_of(container, scope)
        if typed is None:
            return None
        element = _element(typed.annotation, index)
        return Typed(element, typed.module) if element is not None else None

    def type_of(self, node: ast.expr, scope: Scope) -> Typed | None:
        """The annotation that types an expression, where one does."""
        if isinstance(node, ast.Name):
            return self._agreed(scope.lookup(node.id))
        if isinstance(node, ast.Attribute):
            owner = self.class_of(node.value, scope)
            if owner is None:
                return None
            for info in self._hierarchy(owner):
                if node.attr in info.attrs:
                    return self._agreed(info.attrs[node.attr])
            return None
        if isinstance(node, ast.Subscript):
            index = node.slice.value if isinstance(node.slice, ast.Constant) else -1
            if isinstance(node.value, ast.Call) and isinstance(index, int):
                returned = self.returns(node.value, scope)
                element = _element(returned.annotation, index) if returned else None
                return Typed(element, returned.module) if returned and element else None
            return self._element_type(node.value, scope)
        if isinstance(node, ast.Call):
            if _is_capword(_final_name(node.func) or ""):
                return Typed(node.func, scope.module)
            if isinstance(node.func, ast.Attribute) and node.func.attr in ELEMENT_READS:
                return self._element_type(node.func.value, scope)
            return self.returns(node, scope)
        return None

    def _agreed(self, bindings: list[Binding]) -> Typed | None:
        """The type of a name or attribute: its annotation, or the type every binding gives."""
        typed = [b.typed for b in bindings if b.typed is not None]
        if typed:
            return typed[0]
        types = [self._binding_type(b) for b in bindings]
        shapes = {
            ast.dump(ann)
            if t is not None and (ann := _without_none(t.annotation)) is not None
            else ""
            for t in types
        }
        return types[0] if len(shapes) == 1 and "" not in shapes else None

    def _binding_type(self, binding: Binding) -> Typed | None:
        if binding.typed is not None:
            return binding.typed
        if binding.scope is None:
            return None
        if binding.value is not None:
            return self.type_of(binding.value, binding.scope)
        if binding.element_of is not None:
            return self._element_type(self._iterated(binding.element_of), binding.scope)
        return None

    def returns(self, call: ast.Call, scope: Scope) -> Typed | None:
        func = call.func
        if isinstance(func, ast.Name) and (nested := scope.function(func.id)) is not None:
            return nested.returns
        found = self.definition(func, scope.module)
        if isinstance(found, Function):
            return found.returns
        if isinstance(func, ast.Attribute) and (owner := self.class_of(func.value, scope)):
            for info in self._hierarchy(owner):
                if func.attr in info.methods:
                    return info.methods[func.attr].returns
        return None

    @classmethod
    def _iterated(cls, node: ast.expr) -> ast.expr:
        """The container a loop walks: ``x`` for ``x.values()``, ``sorted(x)`` and the like."""
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr in ("values", "items"):
                return cls._iterated(node.func.value)
            if _final_name(node.func) in ("sorted", "reversed", "list", "tuple", "enumerate"):
                return cls._iterated(node.args[0]) if node.args else node
        return node

    # Classes

    def class_of(self, node: ast.expr, scope: Scope) -> ClassInfo | None:
        if isinstance(node, ast.Name) and (owner := scope.method_owner(node.id)):
            return owner
        return self.class_in(self.type_of(node, scope))

    def _hierarchy(self, info: ClassInfo) -> Iterator[ClassInfo]:
        yield info
        for base in info.bases:
            if (parent := self.class_in(Typed(base, info.module))) is not None:
                yield from self._hierarchy(parent)

    def _extends_framework(self, info: ClassInfo) -> bool:
        plain = ("object", "Generic", "Protocol", "Exception", "NamedTuple")
        return any(
            self._extends_framework(parent)
            if (parent := self.class_in(Typed(base, info.module))) is not None
            else _final_name(base) not in plain
            for base in info.bases
        )

    def attribute_own(self, info: ClassInfo, attr: str) -> bool:
        bindings = [b for c in self._hierarchy(info) for b in c.attrs.get(attr, [])]
        if not bindings:
            return self._extends_framework(info)
        return self._bindings_own(bindings)

    # Values

    def _binding_own(self, binding: Binding) -> bool:
        if binding.kind == OWN:
            return True
        if binding.kind == FOREIGN or binding.scope is None:
            return False
        if binding.value is not None:
            return self.is_own(binding.value, binding.scope)
        if binding.element_of is not None:
            iterated = self._iterated(binding.element_of)
            return self._deep(iterated, binding.scope) or self.own_type(
                self._element_type(iterated, binding.scope)
            )
        return False

    def _bindings_own(self, bindings: list[Binding]) -> bool:
        typed = [b.typed for b in bindings if b.typed is not None]
        if typed:
            return all(self.own_type(t) for t in typed)
        return bool(bindings) and all(self._binding_own(b) for b in bindings)

    def _fresh_values(self, node: ast.expr, scope: Scope) -> bool:
        """Whether a name is bound only to a dict display whose values are all new objects."""
        bindings = scope.lookup(node.id) if isinstance(node, ast.Name) else []
        return bool(bindings) and all(
            isinstance(b.value, ast.Dict) and all(isinstance(v, FRESH) for v in b.value.values)
            for b in bindings
        )

    def _deep(self, node: ast.expr, scope: Scope) -> bool:
        """Whether an expression is a deep copy or a part of one."""
        if isinstance(node, ast.Call):
            return _final_name(node.func) in DEEP
        if isinstance(node, (ast.Subscript, ast.Attribute)):
            return self._deep(node.value, scope)
        if isinstance(node, ast.Name):
            bindings = scope.lookup(node.id)
            return bool(bindings) and all(
                b.value is not None and b.scope is not None and self._deep(b.value, b.scope)
                for b in bindings
            )
        return False

    def is_own(self, node: ast.expr, scope: Scope) -> bool:
        key = id(node)
        if key in self._busy:
            return False
        self._busy.add(key)
        try:
            return self._judge(node, scope)
        finally:
            self._busy.discard(key)

    def _judge(self, node: ast.expr, scope: Scope) -> bool:
        if isinstance(node, FRESH):
            return True
        if isinstance(node, ast.Name):
            return self._bindings_own(scope.lookup(node.id))
        if isinstance(node, ast.Attribute):
            if isinstance(self.definition(node.value, scope.module), Module):
                return True
            owner = self.class_of(node.value, scope)
            if owner is None:  # a framework object: its parts are Earful's if it is
                return self.is_own(node.value, scope)
            return self.attribute_own(owner, node.attr)
        if isinstance(node, ast.Call):
            name = _final_name(node.func) or ""
            if name in NEW or _is_capword(name):
                return True
            if name == "vars" and node.args:
                return self.is_own(node.args[0], scope)
            return self.own_type(self.type_of(node, scope))
        if isinstance(node, ast.Subscript):
            return (
                self._deep(node.value, scope)
                or self._fresh_values(node.value, scope)
                or self.own_type(self.type_of(node, scope))
            )
        if isinstance(node, ast.IfExp):
            return self.is_own(node.body, scope) and self.is_own(node.orelse, scope)
        if isinstance(node, ast.BoolOp):
            return all(self.is_own(value, scope) for value in node.values)
        if isinstance(node, ast.BinOp):  # ``a + b`` of lists builds a new list
            return True
        if isinstance(node, ast.NamedExpr):
            return self.is_own(node.value, scope)
        return False


@dataclass(frozen=True)
class Write:
    path: Path
    function: str
    line: int
    what: str

    @property
    def where(self) -> tuple[str, str]:
        return self.path.relative_to(PACKAGE).as_posix(), self.function

    def __str__(self) -> str:
        return f"{self.path.relative_to(SRC)}:{self.line} in {self.function}: {self.what}"


class Writes(ast.NodeVisitor):
    """Every write in one module whose object the judge cannot show is Earful's."""

    def __init__(self, module: Module, judge: Judge) -> None:
        self.module = module
        self.judge = judge
        self.scope = module.scope
        self.functions = ["<module>"]
        self.found: list[Write] = []

    def _report(self, node: ast.AST, what: str) -> None:
        line = getattr(node, "lineno", 0)
        self.found.append(Write(self.module.path, self.functions[-1], line, what))

    def _check(self, obj: ast.expr, node: ast.AST, what: str) -> None:
        if not self.judge.is_own(obj, self.scope):
            self._report(node, f"{what} {ast.unparse(obj)}")

    def _target(self, target: ast.expr, node: ast.AST, verb: str) -> None:
        if isinstance(target, (ast.Attribute, ast.Subscript)):
            self._check(target.value, node, verb)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                self._target(element, node, verb)
        elif isinstance(target, ast.Starred):
            self._target(target.value, node, verb)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._target(target, node, "writes to")
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self._target(node.target, node, "writes to")
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self._target(node.target, node, "writes to")
        self.generic_visit(node)

    def visit_Delete(self, node: ast.Delete) -> None:
        for target in node.targets:
            self._target(target, node, "deletes from")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if ast.unparse(func) in MOCK_PATCHES:
            self._report(node, f"{ast.unparse(func)}(...)")
        elif isinstance(func, ast.Name) and func.id in ("setattr", "delattr") and node.args:
            self._check(node.args[0], node, f"{func.id} on")
        elif isinstance(func, ast.Attribute):
            if func.attr in ("__setattr__", "__delattr__") and node.args:
                self._check(node.args[0], node, f"{func.attr} on")
            elif func.attr in MUTATORS and not self._imported(func.value):
                self._check(func.value, node, f".{func.attr}() on")
        self.generic_visit(node)

    def _imported(self, node: ast.expr) -> bool:
        """Whether a name is a module, class or function another package defines, whose
        ``update`` or ``extend`` is no container's."""
        bindings = self.scope.lookup(node.id) if isinstance(node, ast.Name) else []
        return any(b.kind == IMPORTED for b in bindings)

    def _enter(self, node: ast.AST) -> None:
        outer = self.scope
        self.scope = getattr(node, "scope", outer)
        self.generic_visit(node)
        self.scope = outer

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.functions.append(node.name)
        self._enter(node)
        self.functions.pop()

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._enter(node)


def foreign_writes() -> list[Write]:
    """Every write outside the registry to an object Earful did not create."""
    modules = []
    for path in sorted(PACKAGE.rglob("*.py")):
        if path != REGISTRY:
            module = Module(path, ast.parse(path.read_text()))
            Binder(module).visit(module.tree)
            modules.append(module)
    judge = Judge(modules)
    found: list[Write] = []
    for module in modules:
        if not module.path.is_relative_to(CORE):
            writes = Writes(module, judge)
            writes.visit(module.tree)
            found += writes.found
    return found


def test_earful_changes_a_foreign_object_only_through_the_registry():
    found = [write for write in foreign_writes() if write.where not in EXEMPT]
    assert not found, f"{len(found)} writes to objects Earful did not create:\n" + "\n".join(
        map(str, found)
    )


def test_every_exemption_still_names_a_write():
    named = {write.where for write in foreign_writes()}
    assert not set(EXEMPT) - named, sorted(set(EXEMPT) - named)
