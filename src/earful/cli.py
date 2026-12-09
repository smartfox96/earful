"""The ``earful`` command.
Exit status: 0 nothing broke, 1 a rule broke, 2 refused, 3 no verdict, 4 internal error."""

from __future__ import annotations

from . import _adapters
from ._cli import _SHORT, BROKEN, INTERNAL, NO_VERDICT, OK, REFUSED, _bundle_name, _parser, main

__all__ = ["BROKEN", "INTERNAL", "NO_VERDICT", "OK", "REFUSED", "main"]
_ = (_SHORT, _adapters, _bundle_name, _parser)
