"""Download step for fed_cross_venue: matched Kalshi / Polymarket Fed-decision markets.

Kalshi: KXFEDDECISION / FEDDECISION settled markets and hourly candles (yes bid/ask) for the
last 30 days before each meeting. Polymarket: the per-meeting "Fed decision" / "Fed interest
rates" events from Gamma and daily YES-token prices from data-api v2.
Everything is cached under data/ (gitignored). Public endpoints, no key, no orders.
"""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "shared"))

import pandas as pd  # noqa: E402
import requests  # noqa: E402
from kalshi_lifetime import lifetime_candles  # noqa: E402
from kalshi_settled import settled_markets  # noqa: E402

DATA = HERE / "data"
GAMMA = "https://gamma-api.polymarket.com"
WINDOW_DAYS = 30
SLUG = re.compile(r"^fed-(interest-rates|decision-in)-")

# Polymarket outcome title -> Kalshi market suffix. Polymarket's "25+ bps increase" covers
# both Kalshi hike markets, so it is compared with H25 + H26 (see analysis).
OUTCOME = [
    (re.compile(r"no change", re.I), "H0"),
    (re.compile(r"^25 ?bps? (decrease|cut)", re.I), "C25"),
    (re.compile(r"^50\+? ?bps? (decrease|cut)", re.I), "C26"),
    (re.compile(r"^25\+ ?bps? (increase|hike)", re.I), "H25+"),
    (re.compile(r"^25 ?bps? (increase|hike)", re.I), "H25"),
    (re.compile(r"^50\+? ?bps? (increase|hike)", re.I), "H26"),
]


def poly_events() -> pd.DataFrame:
    f = DATA / "poly_events.json"
    if not f.exists():
        seen = {}
        for tag in ["fed-rates", "fomc"]:
            for off in range(0, 600, 100):
                r = requests.get(f"{GAMMA}/events", params={"tag_slug": tag, "closed": "true",
                                                            "limit": 100, "offset": off}, timeout=60)
                r.raise_for_status()
                ev = r.json()
                for e in ev:
                    if SLUG.match(e["slug"]) and len(e.get("markets", [])) >= 3:
                        seen[e["slug"]] = e
                if len(ev) < 100:
                    break
        DATA.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(list(seen.values())))
    rows = []
    for e in json.loads(f.read_text()):
        for m in e["markets"]:
            title = (m.get("groupItemTitle") or m.get("question") or "").strip()
            code = next((c for rx, c in OUTCOME if rx.search(title)), None)
            toks = json.loads(m["clobTokenIds"]) if isinstance(m.get("clobTokenIds"), str) else m.get("clobTokenIds")
            prices = json.loads(m["outcomePrices"]) if isinstance(m.get("outcomePrices"), str) else m.get("outcomePrices")
            rows.append({"slug": e["slug"], "end": e.get("endDate"), "title": title, "code": code,
                         "yes_token": toks[0] if toks else None,
                         "resolved_yes": None if not prices else float(prices[0]) > 0.5,
                         "volume": float(m.get("volumeNum") or m.get("volume") or 0)})
    return pd.DataFrame(rows)


def poly_history(tokens: pd.DataFrame) -> pd.DataFrame:
    f = DATA / "poly_daily.csv"
    done = set(pd.read_csv(f, usecols=["token_id"])["token_id"].astype(str)) if f.exists() else set()
    from kalshi_settled import _vendor

    _vendor()  # puts VENDORS_PATH on sys.path
    from vendors import get_vendor

    v = get_vendor("polymarket_history")
    for _, r in tokens.iterrows():
        if str(r.yes_token) in done:
            continue
        # Hourly history only exists for recent markets, so every meeting uses daily points.
        # A daily point stamped T (00:00 UTC) equals the hourly point stamped T.
        h = v.fetch("price_history", token_id=r.yes_token, interval="max", bucket_seconds=86400)
        if h.empty:
            h = pd.DataFrame([{"token_id": r.yes_token}])
        h.to_csv(f, mode="a", header=not f.exists(), index=False)
        print(f"  poly {r.slug} {r.code}: {len(h)} points", flush=True)
    return pd.read_csv(f, dtype={"token_id": str})


def main():
    km = settled_markets(["KXFEDDECISION", "FEDDECISION"], DATA)
    km["code"] = km.ticker.str.split("-").str[-1]
    kev = km.groupby("event_ticker").close_time.max().rename("kalshi_close").reset_index()

    pm = poly_events()
    pm["end"] = pd.to_datetime(pm["end"], utc=True)
    # Match each Polymarket event to the Kalshi meeting whose close is within 2 days of its end date.
    ev = pm.groupby("slug").end.max().reset_index()
    ev = pd.merge_asof(ev.sort_values("end"), kev.sort_values("kalshi_close"), left_on="end",
                       right_on="kalshi_close", direction="nearest", tolerance=pd.Timedelta(days=2))
    ev = ev.dropna(subset=["event_ticker"])
    ev = ev.sort_values("end").drop_duplicates("event_ticker", keep="first")  # one Poly event per meeting
    pm = pm.merge(ev[["slug", "event_ticker", "kalshi_close"]], on="slug")
    pm.to_csv(DATA / "poly_matched.csv", index=False)
    print(f"matched meetings: {pm.event_ticker.nunique()}; poly markets: {len(pm)}; "
          f"unmapped titles: {sorted(pm[pm.code.isna()].title.unique())}")

    ksel = km[km.event_ticker.isin(pm.event_ticker)].copy()
    lifetime_candles(ksel, DATA, "FED", max_days=WINDOW_DAYS)
    poly_history(pm.dropna(subset=["yes_token"]))


if __name__ == "__main__":
    main()
