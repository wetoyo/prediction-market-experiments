"""REST for live trading: TradingClient (signed) and get_json (public), over
kept-alive connections.

A fresh TLS handshake per order costs 2-3 extra round trips plus the crypto, and
the `requests` library adds milliseconds of CPU per call on the Pi. The native
client avoids both and holds no GIL while it signs, sends and waits, so call
these from a worker thread (asyncio.to_thread) and the event loop keeps running.

Failures look the same either way: requests.exceptions.HTTPError with `.response`
for an HTTP error, requests.exceptions.ConnectionError when there was no
response. An order that raises ConnectionError may still have been placed.
"""

import json
import logging
from http.client import responses as _REASONS
from urllib.parse import urlencode

import requests

import live_engine

try:
    from orjson import loads
except ModuleNotFoundError:
    from json import loads

import fetch_historical
import live_execution

logger = logging.getLogger("live_engine.rest")

_TIMEOUT_SECONDS = 20.0


def _url(url: str, params: dict | None) -> str:
    params = {k: v for k, v in (params or {}).items() if v is not None}
    return f"{url}?{urlencode(params, doseq=True)}" if params else url


class _Response(requests.Response):
    def json(self, **kwargs):
        return loads(self.content)


class _NativeSession:
    """The part of requests.Session used here, over live_engine_native.Http."""

    def __init__(self):
        self._http = live_engine.native.Http(_TIMEOUT_SECONDS)

    def request(self, method, url, params=None, json=None, headers=None, timeout=None, signer=None, sign_path=None):
        body = None if json is None else _dumps(json)
        full = _url(url, params)
        try:
            status, content = self._http.request(method, full, body, signer, sign_path)
        except ConnectionError as exc:
            raise requests.exceptions.ConnectionError(f"{method} {url}: {exc}") from exc
        response = _Response()
        response.status_code, response._content, response.url = status, content, full
        response.reason = _REASONS.get(status, "")
        response.encoding = "utf-8"
        return response

    def get(self, url, params=None, timeout=None):
        return self.request("GET", url, params=params)


def _dumps(body) -> bytes:
    return json.dumps(body).encode()


_public = _NativeSession() if live_engine.native is not None else requests.Session()
# Market discovery and the REST order-book fallback, for every strategy.
fetch_historical._SESSION = _public


def get_json(url: str, params: dict | None = None):
    """A public GET. Raises on any HTTP error; doesn't retry."""
    response = _public.get(url, params=params, timeout=_TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.json()


class TradingClient(live_execution.KalshiTradingClient):
    """live_execution.KalshiTradingClient over one kept-alive connection pool.
    Same methods, requests and errors; only the transport differs. Thread-safe.
    A request at least every ~50 s (a balance check, say) keeps it warm.
    """

    def __init__(self, api_key_id: str | None = None, private_key_path: str | None = None):
        super().__init__(api_key_id, private_key_path)
        self._signer = None
        if live_engine.native is not None:
            from cryptography.hazmat.primitives import serialization as s
            pem = self.private_key.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption())
            try:
                self._signer = live_engine.native.Signer(self.api_key_id, pem)
            except ValueError as exc:
                logger.warning("native signing unavailable (%s) -- using requests", exc)
        self._session = _NativeSession() if self._signer is not None else requests.Session()

    def prepare_order(self) -> None:
        """Signs the next order ahead of time, which is most of an order's CPU
        cost on the Pi. Call it about once a second from a worker thread while a
        trade may come; an order sent without one just signs itself.
        """
        if self._signer is not None:
            self._signer.prepare("POST", f"{live_execution.API_PATH_PREFIX}/portfolio/events/orders")

    def _request(self, method: str, path: str, params: dict | None = None, json_body: dict | None = None) -> dict:
        sign_path = f"{live_execution.API_PATH_PREFIX}{path}"
        if self._signer is not None:
            auth = {"signer": self._signer, "sign_path": sign_path}
        else:
            auth = {"headers": live_execution._auth_headers(self.api_key_id, self.private_key, method, sign_path)}
        response = self._session.request(
            method, f"{live_execution.BASE_URL}{path}", params=params, json=json_body, timeout=_TIMEOUT_SECONDS, **auth
        )
        if not response.ok:
            # Kalshi's reason is in the body, which raise_for_status() drops.
            raise requests.exceptions.HTTPError(
                f"{response.status_code} {response.reason} for {method} {path}: {response.text[:600]}",
                response=response,
            )
        return response.json()
