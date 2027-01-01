"""Whether a run may begin on a computer that is short of memory. The texts are made up, in the form that macOS prints."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "eval"))
import short_of_memory as memory  # noqa: E402

FOOTPRINT = """======
python3 [123]: 64-bit    Footprint: 3000 MB (16384 bytes per page)
======

  Dirty  (Swapped)      Clean  Reclaimable    Regions    Category
    ---        ---        ---          ---        ---    ---
2000 MB    {out} MB        0 B          0 B       1289    IOAccelerator (graphics)
1000 MB    100 MB        0 B          0 B         92    Malloc Large
    ---        ---        ---          ---        ---    ---
3000 MB    2000 MB        0 B          0 B       1381    TOTAL
"""
SWAP = "total = 16384.00M  used = 15717.88M  free = 666.12M  (encrypted)"


def test_the_numbers_are_read():
    assert memory.read("2\n", SWAP, FOOTPRINT.format(out=1900)) == {"pressure": 2, "swap_total_mb": 16384, "swap_used_mb": 15718, "client_mb": 3000, "client_out_mb": 2000}
    assert memory.read("", "", "") == {}


@pytest.mark.parametrize("level,out,says", [("1", 200, ""), ("2", 200, "level 2"), ("4", 200, "very short"), ("1", 1900, "2000 of 3000 MB")])
def test_a_run_is_not_begun_when_memory_is_short(level, out, says):
    why = memory.short(memory.read(level, SWAP, FOOTPRINT.format(out=out)))
    assert says in why and bool(why) is bool(says)


def test_nothing_is_said_where_nothing_is_known():
    assert memory.short({}) == ""
