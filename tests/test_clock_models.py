"""The patch that makes pydantic models read the virtual clock. Both frameworks install
pydantic, and Earful alone does not: scripts/ran_every_test.sh --without pydantic."""

import asyncio
import time
from datetime import date as _imported_date

import pytest

pytest.importorskip("pydantic")

from pydantic import BaseModel, Field

from earful.scripted.clock import WALL_CLOCK_EPOCH, patch_report, run_virtual


async def _nothing():
    return None


def test_a_model_defined_after_the_first_run_reads_the_virtual_clock():
    """A ``default_factory=time.time`` field holds the real function, so every run patches
    the model classes that arrived since the last."""

    class Early(BaseModel):  # a model the first run looks at, whatever else is imported
        at: float = 0.0

    run_virtual(_nothing)

    class Late(BaseModel):
        at: float = Field(default_factory=time.time)

    async def main():
        await asyncio.sleep(5)
        return Late().at

    assert run_virtual(main) == WALL_CLOCK_EPOCH + 5
    assert any(name.endswith("Late.at") for name in patch_report().model_fields)
    assert abs(Late().at - time.time()) < 60  # outside a run it reads the real clock


def test_a_default_built_without_validation_reads_the_virtual_clock():
    class Stamped(BaseModel):
        at: float = Field(default_factory=time.time)

    async def main():
        await asyncio.sleep(3)
        return Stamped.model_construct().at

    assert run_virtual(main) == WALL_CLOCK_EPOCH + 3
    assert Stamped.model_fields["at"].default_factory is time.time  # as it was before the run


def test_lazy_date_and_datetime_fields_parse_on_the_virtual_clock():
    import datetime

    real_date = datetime.date
    real_datetime = datetime.datetime

    async def main():
        class Visit(BaseModel):
            at: datetime.datetime
            day: datetime.date

        at = datetime.datetime.now(datetime.timezone.utc)
        assert isinstance(at, datetime.date) and issubclass(datetime.datetime, datetime.date)
        assert _imported_date is datetime.date and _imported_date is not real_date
        day = _imported_date.today()
        assert day == at.date() == real_date(2023, 11, 14)
        visit = Visit.model_validate({"at": at.isoformat(), "day": day.isoformat()})
        assert (visit.at, visit.day) == (at, day)

    run_virtual(main)
    assert _imported_date is datetime.date is real_date and datetime.datetime is real_datetime


def test_first_import_of_pydantic_on_the_clock_preserves_later_date_schemas():
    import subprocess
    import sys
    from textwrap import dedent

    code = dedent("""
        import datetime
        from earful.scripted.clock import run_virtual
        async def first():
            from pydantic import BaseModel
            class Visit(BaseModel):
                day: datetime.date
                at: datetime.datetime
            return Visit(day=datetime.date.today(), at=datetime.datetime.now(datetime.timezone.utc))
        visit = run_virtual(first)
        from pydantic import BaseModel
        class Followup(BaseModel):
            day: datetime.date
            at: datetime.datetime
        later = Followup.model_validate_json(visit.model_dump_json())
        assert later.day == datetime.date(2023, 11, 14)
    """)
    subprocess.run([sys.executable, "-c", code], check=True)


def test_pydantic_datetime_default_factories_read_the_virtual_clock():
    import datetime

    class Order(BaseModel):
        created: datetime.datetime = Field(default_factory=datetime.datetime.now)
        created_utc: datetime.datetime = Field(default_factory=datetime.datetime.utcnow)
        day: datetime.date = Field(default_factory=datetime.date.today)

    async def main():
        await asyncio.sleep(3)
        return Order()

    order = run_virtual(main)
    assert order.created.year == 2023
    assert order.created_utc.year == 2023
    assert order.day == datetime.date(2023, 11, 14)
    assert Order().created.year >= 2026  # outside a run, the real clock is back
