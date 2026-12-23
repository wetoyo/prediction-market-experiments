import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from kalshi_lifetime import interval_of  # noqa: E402


def row(st, floor=None, cap=None, step=0.01):
    return {"strike_type": st, "floor_strike": floor, "cap_strike": cap, "step": step}


def test_yield_brackets_tile_the_line():
    less = interval_of(row("less", cap=4.20))
    b1 = interval_of(row("between", 4.20, 4.22))
    b2 = interval_of(row("between", 4.23, 4.25))
    greater = interval_of(row("greater", floor=4.25))
    assert less[0] == -math.inf and greater[1] == math.inf
    assert less[1] == pytest.approx(4.195) and b1 == pytest.approx((4.195, 4.225))
    assert b1[1] == pytest.approx(b2[0]) and b2[1] == pytest.approx(greater[0])


def test_whole_degree_brackets_and_unknown_type():
    assert interval_of(row("between", 50, 51, step=1.0)) == (49.5, 51.5)
    assert interval_of(row("greater", floor=51, step=1.0)) == (51.5, math.inf)
    with pytest.raises(ValueError):
        interval_of(row("custom"))
