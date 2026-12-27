//! Order books and index history, updated from raw websocket frames.

use crate::num::round4;
use rustc_hash::FxHashMap;
use serde::de::{self, Deserializer, Visitor};
use serde::Deserialize;
use std::borrow::Cow;
use std::collections::VecDeque;
use std::fmt;
use std::time::Instant;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Side {
    Yes,
    No,
}

impl Side {
    pub fn parse(s: &str) -> Option<Side> {
        match s {
            "yes" => Some(Side::Yes),
            "no" => Some(Side::No),
            _ => None,
        }
    }
    pub fn other(self) -> Side {
        match self {
            Side::Yes => Side::No,
            Side::No => Side::Yes,
        }
    }
}

#[derive(Clone, Copy)]
pub struct Level {
    pub price: f64,
    /// What taking this bid costs on the other side: round(1 - price, 4).
    pub ask: f64,
    pub qty: f64,
}

/// Resting bids, ascending by price.
#[derive(Default)]
pub struct Bids(pub Vec<Level>);

impl Bids {
    fn find(&self, price: f64) -> Result<usize, usize> {
        self.0.binary_search_by(|l| l.price.total_cmp(&price))
    }

    fn put(&mut self, price: f64, qty: f64) {
        match self.find(price) {
            Ok(i) => self.0[i].qty = qty,
            Err(i) => self.0.insert(i, Level { price, ask: round4(1.0 - price), qty }),
        }
    }

    fn change(&mut self, price: f64, delta: f64) {
        match self.find(price) {
            Ok(i) => {
                let qty = self.0[i].qty + delta;
                if qty <= 1e-9 {
                    self.0.remove(i);
                } else {
                    self.0[i].qty = qty;
                }
            }
            Err(_) if delta > 1e-9 => self.put(price, delta),
            Err(_) => {}
        }
    }
}

pub struct Book {
    pub yes: Bids,
    pub no: Bids,
    pub updated: Instant,
    changed: bool,
}

/// What orderbook.walk_book returns.
pub struct Fill {
    pub filled: f64,
    pub avg_price: Option<f64>,
    pub levels: Vec<(f64, f64)>,
}

impl Book {
    fn new() -> Book {
        Book { yes: Bids::default(), no: Bids::default(), updated: Instant::now(), changed: false }
    }

    pub fn bids(&self, side: Side) -> &Bids {
        match side {
            Side::Yes => &self.yes,
            Side::No => &self.no,
        }
    }

    fn bids_mut(&mut self, side: Side) -> &mut Bids {
        match side {
            Side::Yes => &mut self.yes,
            Side::No => &mut self.no,
        }
    }

    /// Buys `target` contracts of `side` against the other side's bids, best
    /// first. Same arithmetic, in the same order, as orderbook.walk_book.
    pub fn walk(&self, side: Side, target: f64) -> Fill {
        let mut remaining = target;
        let (mut cost, mut filled) = (0.0, 0.0);
        let mut levels = Vec::new();
        for l in self.bids(side.other()).0.iter().rev() {
            if remaining <= 0.0 {
                break;
            }
            if l.qty <= 0.0 {
                continue;
            }
            let take = if l.qty < remaining { l.qty } else { remaining };
            cost += take * l.ask;
            filled += take;
            remaining -= take;
            levels.push((l.ask, take));
        }
        Fill { filled, avg_price: (filled > 0.0).then(|| cost / filled), levels }
    }
}

/// A number sent as a JSON string or a JSON number.
#[derive(Clone, Copy)]
struct Num(f64);

impl<'de> Deserialize<'de> for Num {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Num, D::Error> {
        struct V;
        impl Visitor<'_> for V {
            type Value = Num;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("a number or numeric string")
            }
            fn visit_str<E: de::Error>(self, s: &str) -> Result<Num, E> {
                s.trim().parse().map(Num).map_err(E::custom)
            }
            fn visit_f64<E>(self, x: f64) -> Result<Num, E> {
                Ok(Num(x))
            }
            fn visit_i64<E>(self, x: i64) -> Result<Num, E> {
                Ok(Num(x as f64))
            }
            fn visit_u64<E>(self, x: u64) -> Result<Num, E> {
                Ok(Num(x as f64))
            }
        }
        d.deserialize_any(V)
    }
}

#[derive(Deserialize)]
struct Frame<'a> {
    #[serde(borrow, rename = "type")]
    kind: Cow<'a, str>,
    seq: Option<i64>,
    #[serde(borrow)]
    msg: Option<Msg<'a>>,
}

#[derive(Deserialize)]
struct Msg<'a> {
    #[serde(borrow)]
    market_ticker: Option<Cow<'a, str>>,
    #[serde(borrow)]
    side: Option<Cow<'a, str>>,
    price_dollars: Option<Num>,
    delta_fp: Option<Num>,
    yes_dollars_fp: Option<Vec<(Num, Num)>>,
    no_dollars_fp: Option<Vec<(Num, Num)>>,
    #[serde(borrow)]
    index_id: Option<Cow<'a, str>>,
    #[serde(borrow)]
    data: Option<Cow<'a, str>>,
    received_at: Option<Num>,
}

#[derive(Deserialize)]
struct IndexData {
    value: Option<Num>,
    time: Option<Num>,
}

enum Event<'a> {
    Delta { ticker: Cow<'a, str>, side: Side, price: f64, delta: f64 },
    Snapshot { ticker: Cow<'a, str>, yes: Vec<(Num, Num)>, no: Vec<(Num, Num)> },
    Index { id: Cow<'a, str>, ts: f64, value: f64 },
    /// A market-data frame with a field missing: nothing to apply.
    Ignored,
}

/// A decoded frame, ready to apply. Decoding needs no access to the state, so
/// the feed thread does it before taking the lock.
pub struct Decoded<'a> {
    seq: Option<i64>,
    on_book: bool,
    event: Event<'a>,
}

/// None if this isn't a market-data frame (subscribed, error, ...).
pub fn decode(raw: &[u8]) -> Option<Decoded<'_>> {
    let frame: Frame = serde_json::from_slice(raw).ok()?;
    let msg = frame.msg;
    let (on_book, event) = match frame.kind.as_ref() {
        "orderbook_delta" => (true, delta(msg)),
        "orderbook_snapshot" => (true, snapshot(msg)),
        "cfbenchmarks_value" => (false, index(msg)),
        _ => return None,
    };
    Some(Decoded { seq: frame.seq, on_book, event: event.unwrap_or(Event::Ignored) })
}

fn delta(msg: Option<Msg>) -> Option<Event> {
    let m = msg?;
    Some(Event::Delta {
        ticker: m.market_ticker.filter(|t| !t.is_empty())?,
        side: Side::parse(m.side.as_deref()?)?,
        price: m.price_dollars?.0,
        delta: m.delta_fp?.0,
    })
}

fn snapshot(msg: Option<Msg>) -> Option<Event> {
    let m = msg?;
    Some(Event::Snapshot {
        ticker: m.market_ticker.filter(|t| !t.is_empty())?,
        yes: m.yes_dollars_fp.unwrap_or_default(),
        no: m.no_dollars_fp.unwrap_or_default(),
    })
}

fn index(msg: Option<Msg>) -> Option<Event> {
    let m = msg?;
    let data: IndexData = serde_json::from_str(m.data.as_deref()?).ok()?;
    let ts_ms = data.time.or(m.received_at)?.0;
    Some(Event::Index { id: m.index_id?, ts: ts_ms / 1000.0, value: data.value?.0 })
}

pub struct State {
    pub books: FxHashMap<Box<str>, Book>,
    pub index: FxHashMap<Box<str>, VecDeque<(f64, f64)>>,
    history_seconds: f64,
    pub last_seq: Option<i64>,
    /// (expected, got) for the first sequence gap since it was last taken.
    pub seq_gap: Option<(i64, i64)>,
    /// Tickers whose book changed since take_changed.
    changed: Vec<Box<str>>,
    pub snapshot_tickers: Vec<Box<str>>,
    /// Bumped by every applied book or index update.
    pub updates: u64,
}

impl State {
    pub fn new(history_seconds: f64, index_ids: Vec<String>) -> State {
        State {
            books: FxHashMap::default(),
            index: index_ids.into_iter().map(|i| (i.into_boxed_str(), VecDeque::new())).collect(),
            history_seconds,
            last_seq: None,
            seq_gap: None,
            changed: Vec::new(),
            snapshot_tickers: Vec::new(),
            updates: 0,
        }
    }

    pub fn apply(&mut self, d: Decoded, now_epoch: f64) {
        if let (true, Some(seq)) = (d.on_book, d.seq) {
            if let Some(last) = self.last_seq {
                if seq > last + 1 && self.seq_gap.is_none() {
                    self.seq_gap = Some((last + 1, seq));
                }
            }
            if self.last_seq.is_none_or(|last| seq > last) {
                self.last_seq = Some(seq);
            }
        }
        match d.event {
            Event::Delta { ticker, side, price, delta } => {
                if let Some(book) = self.books.get_mut(ticker.as_ref()) {
                    book.bids_mut(side).change(price, delta);
                } else {
                    let mut book = Book::new();
                    book.bids_mut(side).change(price, delta);
                    self.books.insert(ticker.as_ref().into(), book);
                }
                self.touch(&ticker);
            }
            Event::Snapshot { ticker, yes, no } => {
                let mut book = Book::new();
                for (p, q) in yes {
                    book.yes.put(p.0, q.0);
                }
                for (p, q) in no {
                    book.no.put(p.0, q.0);
                }
                // A replaced book that was already listed as changed stays listed.
                book.changed = self.books.get(ticker.as_ref()).is_some_and(|b| b.changed);
                self.books.insert(ticker.as_ref().into(), book);
                self.snapshot_tickers.push(ticker.as_ref().into());
                self.touch(&ticker);
            }
            Event::Index { id, ts, value } => {
                let Some(history) = self.index.get_mut(id.as_ref()) else { return };
                history.push_back((ts, value));
                let cutoff = now_epoch - self.history_seconds;
                while history.front().is_some_and(|s| s.0 < cutoff) {
                    history.pop_front();
                }
                self.updates += 1;
            }
            Event::Ignored => {}
        }
    }

    fn touch(&mut self, ticker: &str) {
        if let Some(book) = self.books.get_mut(ticker) {
            book.updated = Instant::now();
            if !book.changed {
                book.changed = true;
                self.changed.push(ticker.into());
            }
        }
        self.updates += 1;
    }

    pub fn take_changed(&mut self) -> Vec<Box<str>> {
        let out = std::mem::take(&mut self.changed);
        for t in &out {
            if let Some(b) = self.books.get_mut(t) {
                b.changed = false;
            }
        }
        out
    }

    pub fn drop_book(&mut self, ticker: &str) {
        if self.books.remove(ticker).is_some_and(|b| b.changed) {
            self.changed.retain(|t| t.as_ref() != ticker);
        }
    }

    pub fn clear_books(&mut self) {
        self.books.clear();
        self.changed.clear();
        self.snapshot_tickers.clear();
        self.last_seq = None;
        self.seq_gap = None;
    }
}
