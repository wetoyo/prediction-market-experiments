//! The websocket feed: one Rust thread that receives, decodes and applies
//! market data without the GIL, so a busy Python loop can't make a book stale.

use crate::book::{decode, Side, State};
use crate::num::realized_vol;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use rustls::pki_types::ServerName;
use rustls::{ClientConfig, ClientConnection, RootCertStore, StreamOwned};
use std::io::{ErrorKind, Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tungstenite::client::IntoClientRequest;
use tungstenite::http::{HeaderName, HeaderValue};
use tungstenite::{Message, WebSocket};

const CONNECT_TIMEOUT: Duration = Duration::from_secs(10);
/// How often an idle socket checks for outgoing messages and pings.
const POLL: Duration = Duration::from_millis(100);

#[derive(Default)]
struct Control {
    /// Bumped by connect/close; a thread from an older connection stops.
    generation: u64,
    open: bool,
    /// Why the current connection ended.
    closed: Option<String>,
    messages: Vec<String>,
    outgoing: Option<Sender<String>>,
}

struct Shared {
    state: Mutex<State>,
    control: Mutex<Control>,
    waker: Mutex<Option<TcpStream>>,
    /// Someone is waiting for the next update.
    armed: AtomicBool,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn epoch() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64())
}

impl Shared {
    fn signal(&self) {
        if let Some(w) = lock(&self.waker).as_mut() {
            let _ = w.write(b"!"); // non-blocking; a full buffer already means "wake up"
        }
    }

    /// True if it was market data. `generation` is None for frames handed in
    /// from Python, which belong to no connection.
    fn ingest(&self, raw: &[u8], generation: Option<u64>) -> bool {
        let Some(frame) = decode(raw) else {
            if is_new_book_subscription(raw) {
                lock(&self.state).last_seq = None; // its seq starts over
            }
            return false;
        };
        {
            let mut state = lock(&self.state);
            if generation.is_some_and(|g| g != lock(&self.control).generation) {
                return true; // closed while this frame was being decoded
            }
            state.apply(frame, epoch());
        }
        if self.armed.swap(false, Ordering::SeqCst) {
            self.signal();
        }
        true
    }
}

fn is_new_book_subscription(raw: &[u8]) -> bool {
    let Ok(m) = serde_json::from_slice::<serde_json::Value>(raw) else { return false };
    m["type"] == "subscribed" && m["msg"]["channel"] == "orderbook_delta"
}

enum Stream {
    Plain(TcpStream),
    Tls(Box<StreamOwned<ClientConnection, TcpStream>>),
}

impl Stream {
    fn tcp(&self) -> &TcpStream {
        match self {
            Stream::Plain(s) => s,
            Stream::Tls(s) => &s.sock,
        }
    }
}
impl Read for Stream {
    fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
        match self {
            Stream::Plain(s) => s.read(buf),
            Stream::Tls(s) => s.read(buf),
        }
    }
}
impl Write for Stream {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        match self {
            Stream::Plain(s) => s.write(buf),
            Stream::Tls(s) => s.write(buf),
        }
    }
    fn flush(&mut self) -> std::io::Result<()> {
        match self {
            Stream::Plain(s) => s.flush(),
            Stream::Tls(s) => s.flush(),
        }
    }
}

type Failure = Box<dyn std::error::Error + Send + Sync>;

fn open(url: &str, headers: &[(String, String)]) -> Result<WebSocket<Stream>, Failure> {
    let mut request = url.into_client_request()?;
    for (k, v) in headers {
        request.headers_mut().insert(HeaderName::try_from(k.as_str())?, HeaderValue::try_from(v.as_str())?);
    }
    let host = request.uri().host().ok_or("url has no host")?.to_owned();
    let tls = request.uri().scheme_str() == Some("wss");
    let port = request.uri().port_u16().unwrap_or(if tls { 443 } else { 80 });
    let mut last: Failure = "host has no address".into();
    let mut tcp = None;
    for addr in (host.as_str(), port).to_socket_addrs()? {
        match TcpStream::connect_timeout(&addr, CONNECT_TIMEOUT) {
            Ok(s) => {
                tcp = Some(s);
                break;
            }
            Err(e) => last = e.into(),
        }
    }
    let tcp = tcp.ok_or(last)?;
    tcp.set_nodelay(true)?;
    tcp.set_read_timeout(Some(CONNECT_TIMEOUT))?;
    tcp.set_write_timeout(Some(CONNECT_TIMEOUT))?;
    let stream = if tls {
        let roots = RootCertStore { roots: webpki_roots::TLS_SERVER_ROOTS.to_vec() };
        #[allow(deprecated)] // aws-lc, the default, needs CMake to cross-compile for the Pi
        let provider = Arc::new(rustls::crypto::ring::default_provider());
        let config = ClientConfig::builder_with_provider(provider)
            .with_safe_default_protocol_versions()?
            .with_root_certificates(roots)
            .with_no_client_auth();
        let conn = ClientConnection::new(Arc::new(config), ServerName::try_from(host)?)?;
        Stream::Tls(Box::new(StreamOwned::new(conn, tcp)))
    } else {
        Stream::Plain(tcp)
    };
    let (ws, _) = tungstenite::client(request, stream).map_err(|e| e.to_string())?;
    ws.get_ref().tcp().set_read_timeout(Some(POLL))?;
    Ok(ws)
}

fn pump(
    ws: &mut WebSocket<Stream>, shared: &Shared, generation: u64, outgoing: &Receiver<String>,
    ping_interval: Duration, ping_timeout: Duration,
) -> Result<String, Failure> {
    let mut heard = Instant::now();
    let mut pinged = Instant::now();
    loop {
        while let Ok(text) = outgoing.try_recv() {
            ws.send(Message::text(text))?;
        }
        if lock(&shared.control).generation != generation {
            let _ = ws.close(None);
            return Ok("closed".into());
        }
        if pinged.elapsed() >= ping_interval {
            ws.send(Message::Ping(Default::default()))?;
            pinged = Instant::now();
        }
        if heard.elapsed() >= ping_interval + ping_timeout {
            return Err("keepalive ping timeout".into());
        }
        let message = match ws.read() {
            Ok(m) => m,
            Err(tungstenite::Error::Io(e)) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {
                continue;
            }
            Err(e) => return Err(e.into()),
        };
        heard = Instant::now();
        let raw: &[u8] = match &message {
            Message::Text(t) => t.as_bytes(),
            Message::Binary(b) => b,
            Message::Close(frame) => {
                return Err(match frame {
                    Some(f) => format!("server closed: {} {}", f.code, f.reason),
                    None => "server closed".into(),
                }
                .into())
            }
            _ => continue,
        };
        if !shared.ingest(raw, Some(generation)) {
            let mut control = lock(&shared.control);
            if control.generation == generation {
                control.messages.push(String::from_utf8_lossy(raw).into_owned());
                drop(control);
                shared.signal();
            }
        }
    }
}

/// `side` is "yes" or "no" throughout; prices are in that side's own dollars.
#[pyclass(frozen)]
pub struct Feed {
    shared: Arc<Shared>,
}

impl Feed {
    pub fn state(&self) -> MutexGuard<'_, State> {
        lock(&self.shared.state)
    }
}

fn side_of(side: &str) -> PyResult<Side> {
    Side::parse(side).ok_or_else(|| PyValueError::new_err(format!("unknown side {side:?}, expected 'yes' or 'no'")))
}

type Levels = Vec<(f64, f64)>;

#[pymethods]
impl Feed {
    #[new]
    fn new(history_seconds: f64, index_ids: Vec<String>) -> Feed {
        Feed {
            shared: Arc::new(Shared {
                state: Mutex::new(State::new(history_seconds, index_ids)),
                control: Mutex::default(),
                waker: Mutex::new(None),
                armed: AtomicBool::new(false),
            }),
        }
    }

    /// Takes ownership of a connected, non-blocking socket (socket.detach())
    /// and writes a byte to it whenever Python should look: a control message,
    /// a disconnect, or an update after arm().
    fn set_waker(&self, fd: i64) {
        #[cfg(unix)]
        let socket = unsafe { <TcpStream as std::os::fd::FromRawFd>::from_raw_fd(fd as i32) };
        #[cfg(windows)]
        let socket = unsafe { <TcpStream as std::os::windows::io::FromRawSocket>::from_raw_socket(fd as u64) };
        *lock(&self.shared.waker) = Some(socket);
    }

    /// Starts connecting in the background; poll status().
    fn connect(&self, url: String, headers: Vec<(String, String)>, ping_interval: f64, ping_timeout: f64) -> PyResult<()> {
        let (tx, rx) = channel();
        let generation = {
            let mut c = lock(&self.shared.control);
            *c = Control { generation: c.generation + 1, outgoing: Some(tx), ..Control::default() };
            c.generation
        };
        let shared = self.shared.clone();
        std::thread::Builder::new()
            .name("live-feed".into())
            .spawn(move || {
                let run = || -> Result<String, Failure> {
                    let mut ws = open(&url, &headers)?;
                    {
                        let mut c = lock(&shared.control);
                        if c.generation != generation {
                            return Ok("closed".into());
                        }
                        c.open = true;
                    }
                    shared.signal();
                    let secs = Duration::from_secs_f64;
                    pump(&mut ws, &shared, generation, &rx, secs(ping_interval), secs(ping_timeout))
                };
                let reason = match std::panic::catch_unwind(std::panic::AssertUnwindSafe(run)) {
                    Ok(Ok(reason)) => reason,
                    Ok(Err(e)) => e.to_string(),
                    Err(_) => "feed thread panicked".into(),
                };
                let mut c = lock(&shared.control);
                if c.generation == generation {
                    c.open = false;
                    c.outgoing = None;
                    c.closed = Some(reason);
                    drop(c);
                    shared.signal();
                }
            })
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
        Ok(())
    }

    /// (open, why it closed or None).
    fn status(&self) -> (bool, Option<String>) {
        let c = lock(&self.shared.control);
        (c.open, c.closed.clone())
    }

    fn send(&self, text: String) -> PyResult<()> {
        match lock(&self.shared.control).outgoing.as_ref().map(|tx| tx.send(text)) {
            Some(Ok(())) => Ok(()),
            _ => Err(PyRuntimeError::new_err("not connected")),
        }
    }

    fn close(&self) {
        let mut c = lock(&self.shared.control);
        *c = Control { generation: c.generation + 1, ..Control::default() };
    }

    /// Messages that weren't market data (subscribed, error), oldest first.
    fn take_messages(&self) -> Vec<String> {
        std::mem::take(&mut lock(&self.shared.control).messages)
    }

    /// Applies one frame. False if it wasn't market data.
    fn apply(&self, raw: &[u8]) -> bool {
        self.shared.ingest(raw, None)
    }

    /// Total updates applied. If that still equals `seen`, the next one signals
    /// the waker.
    fn arm(&self, seen: u64) -> u64 {
        let state = self.state();
        if state.updates == seen {
            self.shared.armed.store(true, Ordering::SeqCst);
        }
        state.updates
    }

    // -- books --

    /// (yes bids, no bids), ascending [price, quantity]; None without a book.
    fn book(&self, ticker: &str) -> Option<(Levels, Levels)> {
        let state = self.state();
        let book = state.books.get(ticker)?;
        let levels = |side| book.bids(side).0.iter().map(|l| (l.price, l.qty)).collect();
        Some((levels(Side::Yes), levels(Side::No)))
    }

    /// Best (price, quantity) someone will pay for `side`.
    fn best_bid(&self, ticker: &str, side: &str) -> PyResult<Option<(f64, f64)>> {
        let side = side_of(side)?;
        let state = self.state();
        Ok(state.books.get(ticker).and_then(|b| b.bids(side).0.iter().rev().find(|l| l.qty > 0.0)).map(|l| (l.price, l.qty)))
    }

    /// Best (price, quantity) at which `side` can be bought.
    fn best_ask(&self, ticker: &str, side: &str) -> PyResult<Option<(f64, f64)>> {
        let side = side_of(side)?.other();
        let state = self.state();
        Ok(state.books.get(ticker).and_then(|b| b.bids(side).0.iter().rev().find(|l| l.qty > 0.0)).map(|l| (l.ask, l.qty)))
    }

    /// Buying `size` of `side` now: (filled, average price or None,
    /// [(price, size), ...]). None without a book.
    fn walk(&self, ticker: &str, side: &str, size: f64) -> PyResult<Option<(f64, Option<f64>, Levels)>> {
        let side = side_of(side)?;
        let state = self.state();
        Ok(state.books.get(ticker).map(|b| {
            let f = b.walk(side, size);
            (f.filled, f.avg_price, f.levels)
        }))
    }

    /// Seconds since the book last changed.
    fn age(&self, ticker: &str) -> Option<f64> {
        self.state().books.get(ticker).map(|b| b.updated.elapsed().as_secs_f64())
    }

    /// Tickers whose book changed since the last call.
    fn take_changed(&self) -> Vec<String> {
        self.state().take_changed().into_iter().map(String::from).collect()
    }

    /// Tickers that got a full snapshot since the last call.
    fn take_snapshot_tickers(&self) -> Vec<String> {
        std::mem::take(&mut self.state().snapshot_tickers).into_iter().map(String::from).collect()
    }

    fn drop_books(&self, tickers: Vec<String>) {
        let mut state = self.state();
        for t in &tickers {
            state.drop_book(t);
        }
    }

    fn clear_books(&self) {
        self.state().clear_books();
    }

    /// (expected, got) if book messages went missing since the last call.
    fn take_seq_gap(&self) -> Option<(i64, i64)> {
        self.state().seq_gap.take()
    }

    // -- index --

    fn index_latest(&self, index_id: &str) -> Option<(f64, f64)> {
        self.state().index.get(index_id)?.back().copied()
    }

    fn index_history(&self, index_id: &str) -> Vec<(f64, f64)> {
        self.state().index.get(index_id).map_or_else(Vec::new, |h| h.iter().copied().collect())
    }
}

#[pyfunction]
#[pyo3(name = "realized_vol")]
pub fn realized_vol_py(history: Vec<(f64, f64)>) -> Option<f64> {
    realized_vol(&history)
}
