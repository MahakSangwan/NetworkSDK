"""httpx-based HTTPS transport that sends only allowlisted requests (D55).

Every request goes through `_request()`, which refuses anything outside
the allowlist the device package declares, before a byte is sent:

- GET to a path in `read_paths`, with query parameters named in
  `read_params` only, no body and no extra headers;
- the session requests in `session_requests` (method, path), e.g. login
  and logout, with the body and headers the subclass gives them.

Subclasses log in and out in `_login()` / `_logout()`. Getters only GET.
No redirects are followed, nothing is retried, and proxy and `.netrc`
settings from the environment are ignored (`trust_env=False`), so the
credentials only ever go to the device.

The session log records every request and response: method, URL, headers
and body as sent and received (after content decoding). Cookie,
Set-Cookie, Authorization and CSRF-token values are masked, names kept;
a request marked `secret_body` (login) has its body withheld.
"""

import io
import logging
import re
import ssl
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from os import PathLike
from pathlib import Path
from typing import Any, ClassVar

try:
    import httpx
except ImportError as exc:  # pragma: no cover
    raise ImportError("RESTTransport needs httpx; install netsdk-core[rest]") from exc

from netsdk.core.credentials import Credentials
from netsdk.core.exceptions import (
    CommandError,
    DeviceConnectionError,
    DeviceTimeoutError,
    NotSupportedError,
    RequestNotAllowedError,
)

log = logging.getLogger(__name__)

#: `True` (system CAs), a CA bundle path, or `False` (no verification).
Verify = bool | str | PathLike[str]

#: Header values never written to the session log.
_MASKED_HEADERS = frozenset({"cookie", "set-cookie", "authorization", "x-csrftoken"})
_MASK = "<masked>"
_HOST_RE = re.compile(r"^[A-Za-z0-9._:-]+$")


def mask_cookie_name(name: str) -> str:
    """`session_key_443_9f3a...` -> `session_key_443_<hash>`, for printing."""
    return re.sub(r"_[0-9A-Fa-f]{4,}$", "_<hash>", name)


def _mask_header(name: str, value: str) -> str:
    lname = name.lower()
    if lname == "cookie":
        return "; ".join(
            f"{part.split('=', 1)[0].strip()}={_MASK}" for part in value.split(";") if part.strip()
        )
    if lname == "set-cookie":
        cookie, _, attributes = value.partition(";")
        masked = f"{cookie.split('=', 1)[0].strip()}={_MASK}"
        return f"{masked};{attributes}" if attributes else masked
    return _MASK


def _ssl_cert_failure(exc: BaseException) -> bool:
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, ssl.SSLCertVerificationError):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


class RESTTransport:
    """HTTPS session to one device's API, restricted to an allowlist."""

    #: Non-GET requests this transport may send, as (METHOD, path).
    session_requests: ClassVar[frozenset[tuple[str, str]]] = frozenset()
    #: Paths GET may read, matched exactly.
    read_paths: ClassVar[frozenset[str]] = frozenset()
    #: Query parameter names GET may carry.
    read_params: ClassVar[frozenset[str]] = frozenset()
    user_agent: ClassVar[str] = "netsdk"

    def __init__(
        self,
        host: str,
        credentials: Credentials,
        *,
        session_log: Path,
        port: int = 443,
        timeout: float = 30.0,
        verify: Verify = True,
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        """`http_transport` replaces the network, for unit tests only."""
        if not _HOST_RE.match(host):
            raise ValueError("host must be a hostname or IP address, without scheme or path")
        self.host = host
        self.credentials = credentials
        self.session_log = session_log
        self.port = port
        self.timeout = timeout
        self.verify = verify
        self._http_transport = http_transport
        self._client: httpx.Client | None = None
        self._log_file: io.BufferedWriter | None = None
        authority = f"[{host}]" if ":" in host else host
        self.base_url = f"https://{authority}:{port}"

    @property
    def is_open(self) -> bool:
        return self._client is not None

    def open(self) -> None:
        if self._client is not None:
            return
        verify: bool | ssl.SSLContext
        if isinstance(self.verify, bool):
            verify = self.verify
        else:
            verify = ssl.create_default_context(cafile=str(self.verify))
        self.session_log.parent.mkdir(parents=True, exist_ok=True)
        self._log_file = self.session_log.open("wb")
        self._client = httpx.Client(
            base_url=self.base_url,
            verify=verify,
            timeout=self.timeout,
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": self.user_agent},
            transport=self._http_transport,
        )
        try:
            self._login()
        except BaseException:
            self._teardown()
            raise
        log.info("%s: session open", self.host)

    def close(self) -> None:
        if self._client is None:
            return
        try:
            self._logout()
        except Exception as exc:
            log.warning("%s: logout failed: %s", self.host, exc)
        finally:
            self._teardown()
        log.info("%s: session closed", self.host)

    def get(self, path: str, *, params: Mapping[str, str] | None = None) -> str:
        """GET an allowlisted path; return the body text as received.

        HTTP 401 is a `DeviceConnectionError` (the session ended; reopen it,
        nothing re-logs in on its own), 403 a `CommandError`, 404 a
        `NotSupportedError`, any other non-2xx (redirects too) a
        `CommandError`.
        """
        if self._client is None:
            raise DeviceConnectionError("transport is not open", host=self.host)
        response = self._request("GET", path, params=params)
        what = f"GET {path}"
        status = response.status_code
        if 200 <= status < 300:
            return response.text
        if status == 401:
            raise DeviceConnectionError(
                f"{what}: HTTP 401, the session is no longer valid; reopen it", host=self.host
            )
        if status == 403:
            raise CommandError(
                f"{what}: access denied (HTTP 403)",
                command=what,
                output=response.text,
                host=self.host,
            )
        if status == 404:
            raise NotSupportedError(f"{what}: not found (HTTP 404)", host=self.host)
        raise CommandError(
            f"{what}: HTTP {status}", command=what, output=response.text, host=self.host
        )

    # -- subclass hooks ---------------------------------------------------

    def _login(self) -> None:
        """Authenticate the new client. Called once by open()."""

    def _logout(self) -> None:
        """End the session on the device. Called once by close()."""

    @property
    def _cookies(self) -> httpx.Cookies:
        assert self._client is not None
        return self._client.cookies

    # -- requests ---------------------------------------------------------

    def _check_allowed(
        self,
        method: str,
        path: str,
        params: Mapping[str, str] | None,
        has_body: bool,
        has_headers: bool,
    ) -> None:
        if method == "GET":
            if path not in self.read_paths:
                raise RequestNotAllowedError(
                    f"GET {path!r} is not in the read allowlist; nothing was sent", host=self.host
                )
            unknown = sorted(set(params or {}) - self.read_params)
            if unknown:
                raise RequestNotAllowedError(
                    f"GET {path}: query parameter(s) {', '.join(unknown)} not allowed; "
                    "nothing was sent",
                    host=self.host,
                )
            if has_body or has_headers:
                raise RequestNotAllowedError(
                    f"GET {path}: body or extra headers not allowed; nothing was sent",
                    host=self.host,
                )
            return
        if (method, path) not in self.session_requests:
            raise RequestNotAllowedError(
                f"{method} {path!r} is not an allowed request; nothing was sent", host=self.host
            )
        if params:
            raise RequestNotAllowedError(
                f"{method} {path}: query parameters not allowed; nothing was sent", host=self.host
            )

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json: Any = None,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        secret_body: bool = False,
    ) -> httpx.Response:
        """Send one request. Every request to the device goes through here."""
        method = method.upper()
        self._check_allowed(
            method, path, params, json is not None or data is not None, bool(headers)
        )
        if self._client is None:
            raise DeviceConnectionError("transport is not open", host=self.host)
        request = self._client.build_request(
            method, path, params=params, json=json, data=data, headers=headers
        )
        log.info(
            "%s: %s %s%s",
            self.host,
            method,
            path,
            f" [params: {', '.join(sorted(params))}]" if params else "",
        )
        self._log_request(request, secret_body=secret_body)
        started = time.monotonic()
        try:
            response = self._client.send(request)
        except httpx.TimeoutException as exc:
            self._log_line(f"<<< {type(exc).__name__}: {exc}\n\n")
            raise DeviceTimeoutError(f"{method} {path}: timed out", host=self.host) from exc
        except httpx.TransportError as exc:
            self._log_line(f"<<< {type(exc).__name__}: {exc}\n\n")
            if _ssl_cert_failure(exc):
                raise DeviceConnectionError(
                    "TLS certificate verification failed; pass verify=<CA bundle path>, "
                    "or verify=False to skip verification",
                    host=self.host,
                ) from exc
            raise DeviceConnectionError(f"{method} {path}: {exc}", host=self.host) from exc
        self._log_response(response, time.monotonic() - started)
        return response

    # -- session log ------------------------------------------------------

    def _log_line(self, text: str) -> None:
        if self._log_file is not None:
            self._log_file.write(text.encode())
            self._log_file.flush()

    def _log_headers(self, headers: httpx.Headers) -> str:
        lines = []
        for name, value in headers.multi_items():
            if name.lower() in _MASKED_HEADERS:
                value = _mask_header(name, value)
            lines.append(f"{name}: {value}\n")
        return "".join(lines)

    def _log_request(self, request: httpx.Request, *, secret_body: bool) -> None:
        if self._log_file is None:
            return
        stamp = datetime.now(UTC).isoformat(timespec="milliseconds")
        head = f">>> {stamp} {request.method} {request.url}\n{self._log_headers(request.headers)}\n"
        body = request.content
        if secret_body and body:
            body = f"<request body withheld: {len(body)} bytes>".encode()
        self._log_file.write(head.encode() + body + b"\n\n")
        self._log_file.flush()

    def _log_response(self, response: httpx.Response, elapsed: float) -> None:
        if self._log_file is None:
            return
        head = (
            f"<<< {response.status_code} {response.reason_phrase} ({elapsed:.3f} s)\n"
            f"{self._log_headers(response.headers)}\n"
        )
        self._log_file.write(head.encode() + response.content + b"\n\n")
        self._log_file.flush()

    def _teardown(self) -> None:
        client, log_file = self._client, self._log_file
        self._client = None
        self._log_file = None
        try:
            if client is not None:
                client.close()
        finally:
            if log_file is not None:
                log_file.close()


__all__ = ["RESTTransport", "Verify", "mask_cookie_name"]
