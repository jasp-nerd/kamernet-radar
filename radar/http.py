"""Tiny stdlib HTTPS client.

The watcher runs around the clock, so it avoids `requests` (about 13 MB of resident
memory). One keep-alive connection per host is reused between polls, which also skips
most TLS handshakes.
"""

from __future__ import annotations

import http.client
import ssl
import zlib
from urllib.parse import urljoin, urlsplit

_REDIRECTS = {301, 302, 303, 307, 308}


class HttpError(Exception):
    """Network failure or unexpected status. `status` is 0 for network failures."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class Client:
    def __init__(self, user_agent: str, timeout: float = 30) -> None:
        self.headers = {
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.7,nl;q=0.5",
            "Accept-Encoding": "gzip",
        }
        self.timeout = timeout
        self._tls: ssl.SSLContext | None = None
        self._conns: dict[str, http.client.HTTPSConnection] = {}

    def _connection(self, host: str) -> http.client.HTTPSConnection:
        if self._tls is None:
            self._tls = ssl.create_default_context()
        conn = self._conns.get(host)
        if conn is None:
            conn = http.client.HTTPSConnection(host, timeout=self.timeout, context=self._tls)
            self._conns[host] = conn
        return conn

    def get(self, url: str) -> bytes:
        """Return the decoded body of a 200 response, or raise HttpError."""
        for _ in range(5):
            parts = urlsplit(url)
            if parts.scheme != "https":
                raise HttpError(f"refusing non-https url: {url}")
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            resp, body = self._roundtrip(parts.netloc, path)
            if resp.status in _REDIRECTS and resp.getheader("Location"):
                url = urljoin(url, resp.getheader("Location"))
                continue
            if resp.status != 200:
                raise HttpError(f"HTTP {resp.status} for {url}", resp.status)
            if resp.getheader("Content-Encoding") == "gzip":
                try:
                    body = zlib.decompress(body, 31)
                except zlib.error as exc:
                    raise HttpError(f"bad gzip body for {url}: {exc}") from exc
            return body
        raise HttpError(f"too many redirects for {url}")

    def _roundtrip(self, host: str, path: str) -> tuple[http.client.HTTPResponse, bytes]:
        # A kept-alive connection may have been closed by the server while we slept,
        # so a failure on a reused socket gets exactly one retry on a fresh one.
        for attempt in (0, 1):
            conn = self._connection(host)
            reused = conn.sock is not None
            try:
                conn.request("GET", path, headers=self.headers)
                resp = conn.getresponse()
                return resp, resp.read()
            except (OSError, http.client.HTTPException) as exc:
                conn.close()
                if attempt or not reused:
                    raise HttpError(f"{type(exc).__name__}: {exc}") from exc
        raise AssertionError("unreachable")

    def close(self) -> None:
        for conn in self._conns.values():
            conn.close()
        self._conns.clear()
