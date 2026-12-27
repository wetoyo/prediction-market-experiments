//! Signed REST over kept-alive HTTPS, with the GIL released from signing to the
//! last byte of the response.

use base64::Engine;
use pyo3::exceptions::{PyConnectionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use ring::rand::SystemRandom;
use ring::signature::{RsaKeyPair, RSA_PSS_SHA256};
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use ureq::http::Request;

/// The oldest prepared signature that's still sent. Kalshi took one 5 s old and
/// refused one 30 s old (checked 27 Dec 2026).
const PREPARED_MAX_AGE_MS: u128 = 2500;

struct Prepared {
    method: String,
    path: String,
    ts: u128,
    headers: Vec<(String, String)>,
}

#[pyclass(frozen)]
pub struct Signer {
    key_id: String,
    key: RsaKeyPair,
    prepared: Mutex<Option<Prepared>>,
}

fn now_ms() -> u128 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_millis())
}

#[pymethods]
impl Signer {
    /// `pem`: an RSA private key, PKCS#8 or PKCS#1.
    #[new]
    fn new(key_id: String, pem: &[u8]) -> PyResult<Signer> {
        let bad = |what: &str| PyValueError::new_err(format!("cannot use this private key: {what}"));
        let key = match rustls_pemfile::read_one_from_slice(pem) {
            Ok(Some((rustls_pemfile::Item::Pkcs8Key(der), _))) => RsaKeyPair::from_pkcs8(der.secret_pkcs8_der()),
            Ok(Some((rustls_pemfile::Item::Pkcs1Key(der), _))) => RsaKeyPair::from_der(der.secret_pkcs1_der()),
            _ => return Err(bad("not a PEM RSA key")),
        };
        Ok(Signer { key_id, key: key.map_err(|e| bad(&e.to_string()))?, prepared: Mutex::new(None) })
    }

    /// Auth headers for one request, stamped now. `path` excludes the query.
    fn headers(&self, py: Python, method: &str, path: &str) -> PyResult<Vec<(String, String)>> {
        py.detach(|| self.sign(method, path)).map_err(PyValueError::new_err)
    }

    /// Signs one request ahead of time. The next request with this method and
    /// path uses it, once, if it's still fresh; otherwise that one signs itself.
    fn prepare(&self, py: Python, method: &str, path: &str) -> PyResult<()> {
        py.detach(|| {
            let ts = now_ms();
            let headers = self.sign_at(ts, method, path)?;
            *self.prepared.lock().unwrap() = Some(Prepared { method: method.into(), path: path.into(), ts, headers });
            Ok(())
        })
        .map_err(|e: String| PyValueError::new_err(e))
    }
}

impl Signer {
    fn sign(&self, method: &str, path: &str) -> Result<Vec<(String, String)>, String> {
        let now = now_ms();
        let prepared = self.prepared.lock().unwrap().take_if(|p| p.method == method && p.path == path);
        match prepared {
            // checked_sub: a clock set back makes it unusable
            Some(p) if now.checked_sub(p.ts).is_some_and(|age| age <= PREPARED_MAX_AGE_MS) => Ok(p.headers),
            _ => self.sign_at(now, method, path),
        }
    }

    fn sign_at(&self, ts: u128, method: &str, path: &str) -> Result<Vec<(String, String)>, String> {
        let ts = ts.to_string();
        let mut signature = vec![0; self.key.public().modulus_len()];
        self.key
            .sign(&RSA_PSS_SHA256, &SystemRandom::new(), format!("{ts}{method}{path}").as_bytes(), &mut signature)
            .map_err(|_| "signing failed".to_string())?;
        Ok(vec![
            ("KALSHI-ACCESS-KEY".into(), self.key_id.clone()),
            ("KALSHI-ACCESS-SIGNATURE".into(), base64::engine::general_purpose::STANDARD.encode(signature)),
            ("KALSHI-ACCESS-TIMESTAMP".into(), ts),
        ])
    }
}

/// A pool of kept-alive connections. Safe to share between threads. Nothing is
/// ever retried here: only the caller knows if a request is safe to repeat.
#[pyclass(frozen)]
pub struct Http {
    agent: ureq::Agent,
}

#[pymethods]
impl Http {
    #[new]
    fn new(timeout: f64) -> Http {
        #[allow(deprecated)] // see feed.rs
        let provider = std::sync::Arc::new(rustls::crypto::ring::default_provider());
        let tls = ureq::tls::TlsConfig::builder().unversioned_rustls_crypto_provider(provider).build();
        let config = ureq::Agent::config_builder()
            .tls_config(tls)
            .http_status_as_error(false)
            .timeout_global(Some(Duration::from_secs_f64(timeout)))
            .max_redirects(0)
            .max_redirects_will_error(false)
            .max_idle_age(Duration::from_secs(55))
            .max_idle_connections_per_host(4)
            .build();
        Http { agent: config.new_agent() }
    }

    /// (status, body). `sign_path` is signed when a signer is given. Raises
    /// ConnectionError if there was no complete response.
    #[pyo3(signature = (method, url, body=None, signer=None, sign_path=None))]
    fn request<'py>(
        &self, py: Python<'py>, method: &str, url: &str, body: Option<Vec<u8>>, signer: Option<&Signer>,
        sign_path: Option<&str>,
    ) -> PyResult<(u16, Bound<'py, PyBytes>)> {
        let (status, body) = py.detach(|| self.run(method, url, body, signer.zip(sign_path))).map_err(PyConnectionError::new_err)?;
        Ok((status, PyBytes::new(py, &body)))
    }
}

impl Http {
    fn run(
        &self, method: &str, url: &str, body: Option<Vec<u8>>, auth: Option<(&Signer, &str)>,
    ) -> Result<(u16, Vec<u8>), String> {
        let mut request = Request::builder().method(method).uri(url).header("accept", "application/json");
        if let Some((signer, path)) = auth {
            for (k, v) in signer.sign(method, path)? {
                request = request.header(k, v);
            }
        }
        let response = match body {
            Some(b) => request
                .header("content-type", "application/json")
                .body(b)
                .map_err(|e| e.to_string())
                .and_then(|r| self.agent.run(r).map_err(|e| e.to_string())),
            None => request.body(()).map_err(|e| e.to_string()).and_then(|r| self.agent.run(r).map_err(|e| e.to_string())),
        };
        let mut response = response?;
        let bytes = response.body_mut().with_config().limit(64 << 20).read_to_vec().map_err(|e| e.to_string())?;
        Ok((response.status().as_u16(), bytes))
    }
}
