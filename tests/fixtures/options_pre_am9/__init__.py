"""Verbatim copies of files as they stood at 03f08323 (the Phase 3 code that ran the held-out experiment, frozen
73133a3 plus the cap-only amendment P3-A22), before design amendment P3-AM9 changed them, for same-process comparisons.

- `options_greeks_03f08323.py`: src/desk/options_greeks.py (greeks-p3.0, the dividend sensitivity served at L2).
- `greek_reference_03f08323.py`: scripts/options_bench/greek_reference.py (lattice floor 0.02, raw bump term).

`load` checks each file's git blob id first, so a copy cannot drift from its commit. The bench copy imports its
siblings relatively; they are loaded as members of `scripts.options_bench`, so `from . import ...` reaches
the current siblings (ql_escrowed, reference), which P3-AM9 does not change; it reads only helpers of the current
options_greeks that P3-AM9 leaves unchanged (bumped, bump_size, tolerance, cubic_at, ...), never `greeks`. References only: tests
and the P3-AM9 gate scripts import them; the engine never does. Bit identity is checked by running the old and the
current code in the same process (the pattern of tests/fixtures/options_pre_phase3/)."""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent

GREEKS = ("options_greeks_03f08323.py", "5982e1d9e698b1da4322d4504b9489e1af1b80f6", None)
REFERENCE = ("greek_reference_03f08323.py", "71529743a8b9ef2d86525cd7a5056ac23c55dffc", "scripts.options_bench")


def blob_id(name: str) -> str:
    """The file's git blob id (what `git rev-parse <commit>:<path>` prints for the original)."""
    data = (HERE / name).read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def load(entry: tuple) -> ModuleType:
    """Import a frozen copy (GREEKS or REFERENCE) under a private name, after checking its blob."""
    name, blob, package = entry
    got = blob_id(name)
    if got != blob:
        raise AssertionError(f"{name} is blob {got}, not the frozen {blob}")
    mod_name = (f"{package}._frozen_pre_am9_{Path(name).stem}" if package
                else f"_frozen_pre_am9_{Path(name).stem}")
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    if package:
        importlib.import_module(package)
    spec = importlib.util.spec_from_file_location(mod_name, HERE / name)
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = package
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod
