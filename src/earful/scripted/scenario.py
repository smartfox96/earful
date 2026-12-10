"""Scenario references and the data recorded for each run."""

from __future__ import annotations

import copy
import hashlib
import importlib
import inspect
import math
import multiprocessing
import platform
import re
import sys
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from importlib import metadata
from typing import TYPE_CHECKING, Any, ClassVar, Generic, TypeVar

from ..core import case as case_format
from ..core.search import CaseRefused
from ..core.timebase import seconds, to_seconds, to_us
from .case import Case, Delay, Fault, check_case, encode_fault
from .releases import SUPPORT, quiet_worker
from .turns import resolve_turns
from .world import UserSpeech

if TYPE_CHECKING:
    from typing_extensions import Self

CaseT = TypeVar("CaseT", bound=Case)

INLINE = "__inline__:case"
# The package that provides each framework's top-level module.
_FRAMEWORKS = {"livekit": "livekit-agents", "pipecat": "pipecat-ai"}
_REFERENCE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_.]*$")


def resolve(scenario: str) -> Callable[[], Any]:
    """The function a ``module:function`` reference names, or ``CaseRefused`` if there is none."""
    if scenario == INLINE:
        raise CaseRefused(
            "this case was built inline, in the process that ran it, so its data does not "
            "name code that can build it again. Define the scenario as a function at the "
            "top level of a module and pass that function, or its module:function name"
        )
    if not _REFERENCE.match(scenario):
        raise CaseRefused(
            f"a scenario is named module:function, such as test_booking:booking; got {scenario!r}"
        )
    module, _, name = scenario.partition(":")
    try:
        target: Any = importlib.import_module(module)
    except ImportError as exc:
        absent = exc.name if isinstance(exc, ModuleNotFoundError) else None
        if absent and f"{module}.".startswith(f"{absent}."):
            raise CaseRefused(f"no scenario {scenario!r}: {exc}") from exc
        # The module is there, and something it imports is not.
        package = _FRAMEWORKS.get((absent or "").partition(".")[0])
        why = str(exc)
        if package is not None:
            why = (
                f"it needs {package}, which is not installed. "
                f'Install it with: pip install "earful[{SUPPORT[package].extra}]"'
            )
        raise CaseRefused(f"scenario {scenario!r} could not be imported: {why}") from exc
    try:
        for part in name.split("."):
            target = getattr(target, part)
    except AttributeError as exc:
        raise CaseRefused(f"no scenario {scenario!r}: {exc}") from exc
    wrong = _not_a_factory(target)
    if wrong is not None:
        raise CaseRefused(
            f"scenario {scenario!r} is not a function that takes no arguments and returns a "
            f"Case: {name} {wrong}"
        )
    return target


def _not_a_factory(target: Any) -> str | None:
    """Why ``target`` cannot be called with no arguments, or None if it can."""
    try:
        inspect.signature(target).bind()
    except TypeError:  # it cannot be called, or not without arguments
        made_to_call = inspect.isroutine(target) or inspect.isclass(target)
        return "needs arguments" if made_to_call else f"is of type {type(target).__name__}"
    except ValueError:  # it states no signature
        pass
    return None


def reference_of(make: Callable[[], Any]) -> str | None:
    module, name = getattr(make, "__module__", None), getattr(make, "__qualname__", None)
    if not module or not name or module == "__main__":
        return None  # a worker process has another __main__
    reference = f"{module}:{name}"
    if not _REFERENCE.match(reference):
        return None  # a lambda, or a function defined inside another
    try:
        return reference if resolve(reference) is make else None
    except ValueError:
        return None


def seeded(data: dict[str, Any] | None, seed: int | None) -> int:
    """The seed of a run: ``seed``, or the case's own when a case is given."""
    if data is None:
        return 0 if seed is None else seed
    if seed is not None and seed != data["seed"]:
        raise ValueError(
            f"the case holds seed {data['seed']} and seed={seed} was asked for; leave the seed "
            "out to run the case as it was found, or change the case"
        )
    return int(data["seed"])


def same_scenario(reference: str | None, data: dict[str, Any] | None) -> None:
    """Raise ``ValueError`` if ``data`` is a case made for another scenario than ``reference``."""
    if data is not None and not isinstance(data, dict):
        raise ValueError("not an earful.case/1 document: expected an object")
    if data is None or reference is None or data.get("scenario") in (None, INLINE, reference):
        return
    raise ValueError(
        f"the case was made for the scenario {data['scenario']!r}, and {reference!r} was given; "
        "run it with the scenario it names"
    )


def importable(reference: str | None, to: str) -> str:
    """``reference``, or ``ValueError`` for a scenario built inline. ``to`` says what needs it."""
    if reference is None or reference == INLINE:
        raise ValueError(
            f"to {to}, the scenario has to be importable: define it as a function at the "
            "top level of a module and pass that function, or its module:function name. A "
            "Case object, a lambda and a function defined inside another can only run in "
            "the process that built them"
        )
    return reference


def fingerprint(scenario: str) -> str:
    """A digest of the source of the scenario's module, by which a replay sees it changed."""
    module = inspect.getmodule(resolve(scenario))
    try:
        source = inspect.getsource(module) if module is not None else ""
    except (OSError, TypeError):
        source = ""
    return hashlib.sha256(source.encode("utf-8")).hexdigest() if source else ""


_DEFAULT_OMITTED: dict[str, Any] = {
    "tts_synthesis_rate": 2.0,
    "tts_word_timestamps": None,
    "allow_daemon_threads": False,
    "allow_app_errors": (),
}


def _check_settings(
    values: dict[str, Any], times: dict[str, str], plain: dict[str, tuple[str, type]]
) -> None:
    settings = (*times, *plain)
    for name, value in values.items():
        if name not in settings:
            raise CaseRefused(f"unknown setting {name!r}; this adapter has {sorted(settings)}")
        wanted = int if name in times else plain[name][1]
        if wanted is int:
            ok = isinstance(value, int) and not isinstance(value, bool) and value >= 0
            kind = "time in microseconds"
        elif wanted is tuple:
            ok = isinstance(value, (list, tuple)) and all(
                isinstance(item, str) and bool(item.strip()) for item in value
            )
            kind = "list of nonempty strings"
        elif wanted is float:
            ok = (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
                and value > 0
            )
            kind = "positive number"
        else:
            ok = isinstance(value, wanted)
            kind = wanted.__name__
        if not ok:
            raise CaseRefused(f"setting {name!r} takes a {kind}, not {value!r}")


def describe(
    case: CaseT,
    scenario: str,
    seed: int,
    times: dict[str, str],
    plain: dict[str, tuple[str, type]],
    prefix_run: Callable[[CaseT, int], list[dict[str, Any]]],
) -> dict[str, Any]:
    """The data of ``case``, as earful.case/1, naming ``scenario`` as its code."""
    case = resolve_turns(case, seed, prefix_run, scenario)
    check_case(case)
    ordered = sorted(case.timed_speeches, key=lambda s: s.start)
    data: dict[str, Any] = {
        "schema": case_format.SCHEMA,
        "schema_minor": case_format.SCHEMA_MINOR,
        "scenario": scenario,
        "seed": seed,
        "speeches": [
            {
                "start_us": speech.start_us,
                "end_us": speech.end_us,
                "transcript": speech.transcript,
                "stt_delay_us": speech.stt_delay_us,
                "expects_reply": speech.expects_reply,
                "backchannel": speech.backchannel,
                "retires": list(speech.retires),
            }
            for speech in ordered
        ],
        "hangup_us": None if case.hangup is None else to_us(case.hangup),
        "delays": [
            {"of": delay.of, "nth": delay.nth, "us": to_us(delay.seconds)}
            for delay in sorted(case.delays, key=lambda d: (d.of, d.nth))
        ],
        "faults": [
            encode_fault(fault) for fault in sorted(case.faults, key=lambda f: (f.of, f.nth))
        ],
        "settings": {
            **{name: to_us(seconds(attr, getattr(case, attr))) for name, attr in times.items()},
            **{
                name: list(getattr(case, attr)) if kind is tuple else getattr(case, attr)
                for name, (attr, kind) in plain.items()
                if not (name in _DEFAULT_OMITTED and getattr(case, attr) == _DEFAULT_OMITTED[name])
            },
        },
        "contracts": copy.deepcopy(case.contracts),
    }
    if errors := case_format.schema_errors(data):
        raise CaseRefused("not an earful.case/1 document: " + "; ".join(errors))
    _check_settings(data["settings"], times, plain)
    return data


def build(
    data: dict[str, Any],
    make: Callable[[], CaseT] | None,
    case_type: type[CaseT],
    times: dict[str, str],
    plain: dict[str, tuple[str, type]],
) -> CaseT:
    """The ``Case`` that ``data`` describes: the code ``make`` or the named scenario returns,
    with the data's values. Raises ``CaseRefused``, a ``ValueError``, for data that is not
    earful.case/1, a bad setting, a scenario that does not exist or a case that contradicts
    itself."""
    errors = case_format.validate(data)
    if errors:
        raise CaseRefused("not an earful.case/1 document: " + "; ".join(errors))
    _check_settings(data["settings"], times, plain)
    made = (make or resolve(data["scenario"]))()
    if not isinstance(made, case_type):
        raise CaseRefused(
            f"scenario {data['scenario']!r} returned {type(made).__name__}, not a Case"
        )
    case = copy.copy(made)
    case.speeches = [
        UserSpeech(
            start=to_seconds(speech["start_us"]),
            end=to_seconds(speech["end_us"]),
            transcript=speech["transcript"],
            stt_delay=to_seconds(speech["stt_delay_us"]),
            expects_reply=speech["expects_reply"],
            backchannel=speech["backchannel"],
            retires=tuple(speech["retires"]),
        )
        for speech in data["speeches"]
    ]
    case.hangup = None if data["hangup_us"] is None else to_seconds(data["hangup_us"])
    case.delays = [Delay(d["of"], d["nth"], to_seconds(d["us"])) for d in data["delays"]]
    case.faults = [
        Fault(
            f["of"],
            f["nth"],
            None if f["us"] is None else to_seconds(f["us"]),
            f.get("applied", False),
        )
        for f in data["faults"]
    ]
    settings = {k: v for k, v in _DEFAULT_OMITTED.items() if k in (*times, *plain)}
    settings.update(data["settings"])
    for name, value in settings.items():
        if name in times:
            setattr(case, times[name], to_seconds(value))
        elif plain[name][1] is tuple:
            setattr(case, plain[name][0], tuple(value))
        elif plain[name][1] is float:
            setattr(case, plain[name][0], float(value))
        else:
            setattr(case, plain[name][0], value)
    case.contracts = copy.deepcopy(data["contracts"])
    try:
        check_case(case)
    except ValueError as exc:
        raise CaseRefused(str(exc)) from exc
    return case


def pool(workers: int | None = None) -> ProcessPoolExecutor:
    """Worker processes for running cases side by side, each spawned as a fresh interpreter."""
    return ProcessPoolExecutor(
        max_workers=workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=quiet_worker,
    )


def _isolated_init(paths: tuple[str, ...]) -> None:
    """Initialise a fresh spawned process with the parent's import path and quiet warnings."""
    quiet_worker()
    for entry in reversed(paths):
        if entry not in sys.path:
            sys.path.insert(0, entry)


def run_isolated(
    run_in_worker: Callable[[dict[str, Any]], list[dict[str, Any]]],
    data: dict[str, Any],
) -> list[dict[str, Any]]:
    """Run ``data`` once in its own fresh spawned Python process, so module-level state
    (such as an aiohttp ClientSession or per-process entropy) starts clean."""
    ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(
        max_workers=1,
        mp_context=ctx,
        initializer=_isolated_init,
        initargs=(tuple(sys.path),),
    ) as one:
        return one.submit(run_in_worker, data).result()


def is_unchanged_import(reference: str | None) -> bool:
    """Whether ``reference`` currently resolves to the top-level function it names (False if
    inline or monkeypatched in this process to a local function)."""
    if not reference or reference == INLINE:
        return False
    try:
        return reference_of(resolve(reference)) == reference
    except ValueError:
        return False


def isolated_runner(
    reference: str | None,
    run_in_worker: Callable[[dict[str, Any]], list[dict[str, Any]]],
    fallback: Callable[[dict[str, Any]], list[dict[str, Any]]],
) -> Callable[[dict[str, Any]], list[dict[str, Any]]] | None:
    """A runner that executes each case in a fresh spawned process, or None when the scenario
    cannot run cleanly in another process."""
    if not is_unchanged_import(reference):
        return None
    from concurrent.futures.process import BrokenProcessPool

    def run_one(data: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            return run_isolated(run_in_worker, data)
        except (OSError, NotImplementedError, BrokenProcessPool):
            return fallback(data)

    return run_one


def environment(versions: dict[str, str]) -> dict[str, str]:
    """What a saved case was run with, and a digest of every installed distribution."""
    installed = sorted(
        f"{d.metadata['Name']}=={d.version}" for d in metadata.distributions() if d.metadata["Name"]
    )
    return {
        **versions,
        "earful": metadata.version("earful"),
        "python": platform.python_version(),
        "platform": f"{platform.system()}-{platform.machine()}",
        "packages": hashlib.sha256("\n".join(installed).encode("utf-8")).hexdigest(),
    }


@dataclass(frozen=True)
class ScenarioBase(Generic[CaseT]):
    """A scenario's code: what builds its ``Case``, and its name if it has one."""

    make: Callable[[], CaseT]
    reference: str | None  # module:function; None for a scenario built inline

    _case_type: ClassVar[type[Any]]
    _times: ClassVar[dict[str, str]]
    _plain: ClassVar[dict[str, tuple[str, type]]]

    @classmethod
    def _copy_case(cls, case: CaseT) -> CaseT:
        raise NotImplementedError

    @classmethod
    def run_events(cls, case: CaseT, seed: int) -> list[dict[str, Any]]:
        raise NotImplementedError

    @classmethod
    def of(cls, source: Any) -> Self:
        """The scenario ``source`` gives: a ``module:function`` reference, a function that
        returns a ``Case``, or a ``Case``, which is copied for each run. Raises ``TypeError``
        for anything else."""
        if isinstance(source, cls):
            return source
        if isinstance(source, str):
            return cls(resolve(source), source)
        if isinstance(source, cls._case_type):
            return cls(lambda: cls._copy_case(source), None)
        if callable(source):
            return cls(source, reference_of(source))
        raise TypeError(
            "a scenario is a Case, a function that returns one, or a module:function "
            f"reference; got {type(source).__name__}"
        )

    @property
    def name(self) -> str:
        """What the data of this scenario's cases names as their scenario."""
        return self.reference or INLINE

    def default(self, seed: int = 0) -> dict[str, Any]:
        """The scenario as its author wrote it, as earful.case/1."""
        return describe(self.make(), self.name, seed, self._times, self._plain, self.run_events)

    def build(self, data: dict[str, Any]) -> CaseT:
        """The ``Case`` that ``data`` describes, with this scenario's code."""
        return build(data, self.make, self._case_type, self._times, self._plain)

    def run(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        """Run the case ``data`` describes, in this process, and return its ledger."""
        return self.run_events(self.build(data), data["seed"])
