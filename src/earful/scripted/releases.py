"""The framework releases each adapter is tested on, and the range its extra accepts."""

from __future__ import annotations

import argparse
import contextlib
import re
import warnings
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path


class UntestedRelease(UserWarning):
    """The installed framework release is accepted and has no tests behind it."""


@dataclass(frozen=True)
class Support:
    adapter: str
    extra: str
    lowest: str
    below: str
    tested_dates: dict[str, str]
    excluded_from: str | None = None

    @property
    def tested(self) -> tuple[str, ...]:
        return tuple(self.tested_dates)

    @property
    def requirement(self) -> str:
        return f">={self.lowest},<{self.below}"


def _load(path: Path) -> dict[str, Support]:
    """Read the manifest's flat tables and quoted strings on Python 3.10."""
    tables: dict[str, dict[str, str]] = {}
    section: dict[str, str] | None = None
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        header = re.fullmatch(r"\[([a-z][a-z0-9-]*(?:\.tested)?)\]", line)
        entry = re.fullmatch(r'(?:"([0-9.]+)"|([a-z_]+))\s*=\s*"([^"\\]+)"', line)
        if header and header[1] not in tables:
            section = tables[header[1]] = {}
        elif entry and section is not None and (key := entry[1] or entry[2]) not in section:
            section[key] = entry[3]
        else:
            raise ValueError(f"{path}:{lineno}: invalid release manifest entry")
    packages = {name: values for name, values in tables.items() if not name.endswith(".tested")}
    if not packages or tables.keys() != packages.keys() | {f"{name}.tested" for name in packages}:
        raise ValueError(f"{path}: each package must have a tested table")
    support = {}
    for name, values in packages.items():
        tested = tables[f"{name}.tested"]
        if not tested or not all(re.fullmatch(r"\d+\.\d+\.\d+", key) for key in tested):
            raise ValueError(f"{path}: {name} must list tested releases")
        support[name] = Support(tested_dates=tested, **values)
    return support


SUPPORT = _load(Path(__file__).resolve().parents[1] / "releases.toml")


def _numbers(version: str) -> tuple[int, ...] | None:
    leading = re.match(r"\d+(?:\.\d+)*", version)
    return tuple(int(part) for part in leading.group().split(".")) if leading else None


def _is_prerelease(version: str) -> bool:
    match = re.match(r"\d+(?:\.\d+)*", version)
    if not match:
        return False
    tail = version[match.end() :]
    return bool(
        re.match(r"(?:[.\-_]?(?:a|b|c|rc|alpha|beta|pre|preview|dev))(?:\d|$)", tail, re.IGNORECASE)
    )


def _same_release(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) == b + (0,) * (width - len(b))


def framework_info(package: str, installed: str) -> dict[str, str]:
    info = {"name": package, "version": installed}
    if installed not in SUPPORT[package].tested:
        info["support"] = "untested"
    return info


def admit(package: str, installed: str) -> None:
    """Refuse a release outside the range, and warn about one inside it that is not tested."""
    support = SUPPORT[package]
    numbers = _numbers(installed)
    lowest, below = _numbers(support.lowest), _numbers(support.below)
    assert lowest is not None and below is not None
    if (
        numbers is None
        or not lowest <= numbers < below
        or (_same_release(numbers, lowest) and _is_prerelease(installed))
    ):
        raise ImportError(
            f"{support.adapter} supports {package} from {support.lowest} up to, and not "
            f"including, {support.below}, and {installed} is installed. "
            f'Install a supported release with: pip install "earful[{support.extra}]"'
        )
    if installed not in support.tested:
        warnings.warn(
            f"Earful is not tested on {package} {installed}. "
            f"The tested releases are: {', '.join(support.tested)}",
            UntestedRelease,
            stacklevel=2,
        )


@contextlib.contextmanager
def importing(package: str, installed: str) -> Iterator[None]:
    """Around an adapter's imports: ``admit``, and one line if an untested release lacks a name."""
    admit(package, installed)
    support = SUPPORT[package]
    try:
        yield
    except (ImportError, AttributeError) as exc:
        if installed in support.tested:
            raise
        raise ImportError(
            f"{support.adapter} cannot be imported on {package} {installed}, which is not a "
            f"tested release ({exc}). The tested releases are: {', '.join(support.tested)}"
        ) from exc


def quiet_worker() -> None:
    """A worker process imports the adapter again: the parent has already warned."""
    warnings.simplefilter("ignore", UntestedRelease)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    query = parser.add_mutually_exclusive_group(required=True)
    for flag in ("list", "oldest", "newest", "excluded-from", "requirement"):
        query.add_argument(f"--{flag}", choices=SUPPORT)
    query.add_argument("--date", nargs=2, metavar=("PACKAGE", "VERSION"))
    query.add_argument("--lint-date", action="store_true")
    args = parser.parse_args()
    if args.lint_date:
        print(max(s.tested_dates[s.tested[-1]] for s in SUPPORT.values()))
    elif args.date:
        package, version = args.date
        try:
            print(SUPPORT[package].tested_dates[version])
        except KeyError:
            parser.error(f"no resolution date for {package} {version}; supply a date explicitly")
    elif args.excluded_from:
        print(SUPPORT[args.excluded_from].excluded_from or "")
    elif args.requirement:
        print(args.requirement + SUPPORT[args.requirement].requirement)
    else:
        releases = SUPPORT[args.list or args.oldest or args.newest].tested_dates
        versions = tuple(releases)
        if args.oldest:
            versions = versions[:1]
        elif args.newest:
            versions = versions[-1:]
        for version in versions:
            print(version, releases[version])


if __name__ == "__main__":
    main()
