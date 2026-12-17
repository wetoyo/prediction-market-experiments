import numpy as np
import pandas as pd

from shared.mention_markets import event_entry_times, norm_word, prior_result


def test_norm_word():
    assert norm_word("A.I. / AI") == "a i ai"
    assert norm_word("  Tariff ") == "tariff"


def _m(rows):
    return pd.DataFrame(rows, columns=["ticker", "event_ticker", "open_time", "close_time"])


def test_entry_day_before_for_early_listing():
    m = _m([["E1-A", "E1", "2026-01-01T00:00Z", "2026-01-20T22:10Z"],   # said early (YES)
            ["E1-B", "E1", "2026-01-01T00:00Z", "2026-01-20T23:00Z"]])
    ev = event_entry_times(m)
    assert ev.loc["E1", "entry"] == pd.Timestamp("2026-01-19T23:00Z")
    assert bool(ev.loc["E1", "clean"])


def test_entry_after_listing_for_same_day_event_and_dirty_flag():
    m = _m([["E2-A", "E2", "2026-01-05T15:05Z", "2026-01-05T15:30Z"],   # closed before entry
            ["E2-B", "E2", "2026-01-05T15:05Z", "2026-01-05T17:40Z"]])
    ev = event_entry_times(m)
    assert ev.loc["E2", "entry"] == pd.Timestamp("2026-01-05T17:00Z")  # 16:05 rounded up
    assert not bool(ev.loc["E2", "clean"])


def test_prior_result_uses_only_earlier_events():
    m = pd.DataFrame({"series": ["S"] * 4, "word": ["x", "x", "y", "x"],
                      "event_ticker": ["e1", "e2", "e2", "e3"],
                      "last_close": pd.to_datetime(["2026-01-01", "2026-04-01", "2026-04-01", "2026-07-01"]),
                      "y": [1, 0, 1, 1]})
    p = prior_result(m, ["series", "word"])
    assert np.isnan(p.iloc[0]) and p.iloc[1] == 1 and np.isnan(p.iloc[2]) and p.iloc[3] == 0
