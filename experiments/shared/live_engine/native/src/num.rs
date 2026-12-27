//! Float helpers that give the same bits as the CPython calls they replace.

extern "C" {
    fn erf(x: f64) -> f64;
    fn log(x: f64) -> f64;
    fn pow(x: f64, y: f64) -> f64;
}

/// The C library's functions: what Python's math module calls.
pub fn c_erf(x: f64) -> f64 {
    unsafe { erf(x) }
}
pub fn c_log(x: f64) -> f64 {
    unsafe { log(x) }
}
pub fn c_pow(x: f64, y: f64) -> f64 {
    unsafe { pow(x, y) }
}

/// sum() over floats, compensated as in CPython 3.12+.
pub fn py_sum(xs: impl Iterator<Item = f64>) -> f64 {
    let (mut total, mut c) = (0.0f64, 0.0f64);
    for x in xs {
        let t = total + x;
        if total.abs() >= x.abs() {
            c += (total - t) + x;
        } else {
            c += (x - t) + total;
        }
        total = t;
    }
    if c != 0.0 && c.is_finite() {
        total + c
    } else {
        total
    }
}

/// round(x, 4): correctly rounded on the exact decimal value, ties to even.
pub fn round4(x: f64) -> f64 {
    format!("{x:.4}").parse().unwrap_or(x)
}

/// Stdev of log returns per sqrt(second); see probability.realized_vol_per_sqrt_second.
pub fn realized_vol(history: &[(f64, f64)]) -> Option<f64> {
    if history.len() < 3 {
        return None;
    }
    let mut returns = Vec::with_capacity(history.len());
    for w in history.windows(2) {
        let ((t0, p0), (t1, p1)) = (w[0], w[1]);
        let dt = t1 - t0;
        if dt <= 0.0 || p0 <= 0.0 || p1 <= 0.0 {
            continue;
        }
        returns.push(c_log(p1 / p0) / dt.sqrt());
    }
    if returns.len() < 2 {
        return None;
    }
    let n = returns.len() as f64;
    let mean = py_sum(returns.iter().copied()) / n;
    let variance = py_sum(returns.iter().map(|r| (r - mean) * (r - mean))) / (n - 1.0);
    if variance == 0.0 {
        None
    } else {
        Some(variance.sqrt())
    }
}
