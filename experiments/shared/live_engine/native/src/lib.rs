//! Compiled core of experiments/shared/live_engine. See ../README.md.

mod book;
mod feed;
mod http;
mod num;
mod ra;

use pyo3::prelude::*;

#[pymodule]
fn live_engine_native(m: &Bound<PyModule>) -> PyResult<()> {
    m.add_class::<feed::Feed>()?;
    m.add_class::<http::Http>()?;
    m.add_class::<http::Signer>()?;
    m.add_class::<ra::ResolutionAlphaPass>()?;
    m.add("SKIP_KEYS", ra::SKIP_KEYS.to_vec())?;
    m.add_function(wrap_pyfunction!(feed::realized_vol_py, m)?)
}
