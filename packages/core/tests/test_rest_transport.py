import logging
import ssl
from collections.abc import Mapping
from pathlib import Path
from typing import ClassVar

import httpx
import pytest

from netsdk.core import (
    CommandError,
    Credentials,
    DeviceConnectionError,
    DeviceTimeoutError,
    NotSupportedError,
    RequestNotAllowedError,
)
from netsdk.core.testing import FakeHTTP
from netsdk.core.transports import Transport
from netsdk.core.transports.rest import RESTTransport, mask_cookie_name

CREDS = Credentials(username="ro", password="s3cret-pw")
LOGIN = ("POST", "/login")
LOGOUT = ("POST", "/logout")
THINGS = ("GET", "/api/things")


class DemoTransport(RESTTransport):
    session_requests: ClassVar[frozenset[tuple[str, str]]] = frozenset({LOGIN, LOGOUT})
    read_paths: ClassVar[Mapping[str, frozenset[str]]] = {
        "/api/things": frozenset({"scope"}),
        "/api/plain": frozenset(),
    }

    def _login(self) -> None:
        assert self.credentials.password is not None
        response = self._request(
            "POST",
            "/login",
            json={
                "user": self.credentials.username,
                "pw": self.credentials.password.get_secret_value(),
            },
            secret_body=True,
        )
        if response.status_code != 200:
            raise DeviceConnectionError("login failed", host=self.host)

    def _logout(self) -> None:
        self._request("POST", "/logout", headers={"X-CSRFTOKEN": "csrf-value-123"})


def logged_in() -> httpx.Response:
    return httpx.Response(
        200,
        json={"ok": True},
        headers=[
            ("Set-Cookie", "session_key_443_abcdef12=cookie-secret-1; path=/; HttpOnly; secure"),
            ("Set-Cookie", "ccsrf_token_443_abcdef12=csrf-value-123; path=/; secure"),
        ],
    )


def fake(**extra: httpx.Response | list[httpx.Response]) -> FakeHTTP:
    routes: dict[tuple[str, str], httpx.Response | list[httpx.Response]] = {
        LOGIN: logged_in(),
        LOGOUT: httpx.Response(200),
        THINGS: httpx.Response(200, json={"results": [1, 2]}),
    }
    for key, value in extra.items():
        routes[("GET", key)] = value
    return FakeHTTP(routes)


def make(tmp_path: Path, http: FakeHTTP, host: str = "fw1.example") -> DemoTransport:
    return DemoTransport(
        host, CREDS, session_log=tmp_path / "s.log", timeout=1.0, http_transport=http.transport
    )


@pytest.fixture
def http() -> FakeHTTP:
    return fake()


@pytest.fixture
def opened(tmp_path: Path, http: FakeHTTP) -> DemoTransport:
    transport = make(tmp_path, http)
    transport.open()
    return transport


def test_satisfies_transport_protocol(tmp_path: Path, http: FakeHTTP) -> None:
    assert isinstance(make(tmp_path, http), Transport)


def test_open_get_close_sends_exactly_login_get_logout(tmp_path: Path, http: FakeHTTP) -> None:
    transport = make(tmp_path, http)
    transport.open()
    transport.open()  # no-op
    assert transport.is_open
    assert transport.get("/api/things", params={"scope": "root"}) == '{"results":[1,2]}'
    transport.close()
    transport.close()  # no-op
    assert not transport.is_open
    assert http.sent == [LOGIN, ("GET", "/api/things?scope=root"), LOGOUT]


def test_cookies_from_login_are_sent_back(opened: DemoTransport, http: FakeHTTP) -> None:
    opened.get("/api/things")
    cookie = http.requests[-1].headers["cookie"]
    assert "session_key_443_abcdef12=cookie-secret-1" in cookie


def test_works_with_an_ip_address_host(tmp_path: Path, http: FakeHTTP) -> None:
    transport = make(tmp_path, http, host="192.0.2.10")
    transport.open()
    transport.get("/api/things")
    assert "session_key_443_abcdef12" in http.requests[-1].headers["cookie"]
    assert str(http.requests[-1].url).startswith("https://192.0.2.10/api/things")


def test_ipv6_host_is_bracketed(tmp_path: Path, http: FakeHTTP) -> None:
    assert make(tmp_path, http, host="2001:db8::1").base_url == "https://[2001:db8::1]:443"


@pytest.mark.parametrize("host", ["", "https://fw1", "fw1/api", "user@fw1", "fw1?x"])
def test_host_with_scheme_or_path_is_refused(tmp_path: Path, http: FakeHTTP, host: str) -> None:
    with pytest.raises(ValueError, match="host"):
        make(tmp_path, http, host=host)


def test_user_agent_and_no_env_trust(opened: DemoTransport, http: FakeHTTP) -> None:
    assert opened._client is not None
    assert opened._client.trust_env is False
    assert opened._client.follow_redirects is False
    assert http.requests[0].headers["user-agent"] == "netsdk"


# -- the allowlist: nothing outside it is ever sent -----------------------------


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "post", "put", "delete"])
@pytest.mark.parametrize("path", ["/api/things", "/api/other", "/login/x", "/", "/logout?x=1"])
def test_writes_outside_the_allowlist_are_never_sent(
    opened: DemoTransport, http: FakeHTTP, method: str, path: str
) -> None:
    before = list(http.sent)
    with pytest.raises(RequestNotAllowedError, match="nothing was sent"):
        opened._request(method, path, json={"name": "x"})
    assert http.sent == before


@pytest.mark.parametrize("method", ["HEAD", "OPTIONS", "TRACE", "CONNECT"])
def test_other_methods_are_never_sent(opened: DemoTransport, http: FakeHTTP, method: str) -> None:
    before = list(http.sent)
    with pytest.raises(RequestNotAllowedError):
        opened._request(method, "/api/things")
    assert http.sent == before


@pytest.mark.parametrize(
    "path",
    [
        "/api/other",
        "/api/things/",
        "/api/things?scope=x",
        "/api/things#x",
        "/api/things/../other",
        "//evil.example/api/things",
        "https://evil.example/api/things",
        "api/things",
        "/API/things",
        "/login",
    ],
)
def test_get_outside_the_allowlist_is_never_sent(
    opened: DemoTransport, http: FakeHTTP, path: str
) -> None:
    before = list(http.sent)
    with pytest.raises(RequestNotAllowedError):
        opened.get(path)
    assert http.sent == before


def test_params_are_allowed_per_path(opened: DemoTransport, http: FakeHTTP) -> None:
    before = list(http.sent)
    with pytest.raises(RequestNotAllowedError, match="scope"):
        opened.get("/api/plain", params={"scope": "root"})
    assert http.sent == before


def test_get_with_unknown_param_is_never_sent(opened: DemoTransport, http: FakeHTTP) -> None:
    before = list(http.sent)
    with pytest.raises(RequestNotAllowedError, match="action"):
        opened.get("/api/things", params={"scope": "root", "action": "default"})
    assert http.sent == before


@pytest.mark.parametrize(
    "kwargs",
    [{"json": {"a": 1}}, {"data": {"a": "1"}}, {"headers": {"X-CSRFTOKEN": "t"}}],
)
def test_get_with_body_or_headers_is_never_sent(
    opened: DemoTransport, http: FakeHTTP, kwargs: dict[str, object]
) -> None:
    before = list(http.sent)
    with pytest.raises(RequestNotAllowedError):
        opened._request("GET", "/api/things", **kwargs)  # type: ignore[arg-type]
    assert http.sent == before


def test_session_request_with_params_is_never_sent(opened: DemoTransport, http: FakeHTTP) -> None:
    before = list(http.sent)
    with pytest.raises(RequestNotAllowedError):
        opened._request("POST", "/logout", params={"scope": "x"})
    assert http.sent == before


def test_allowlist_is_checked_before_the_open_check(tmp_path: Path, http: FakeHTTP) -> None:
    with pytest.raises(RequestNotAllowedError):
        make(tmp_path, http)._request("DELETE", "/api/things")
    assert http.sent == []


def test_get_on_closed_transport(tmp_path: Path, http: FakeHTTP) -> None:
    with pytest.raises(DeviceConnectionError, match="not open"):
        make(tmp_path, http).get("/api/things")
    assert http.sent == []


# -- responses ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "error", "match"),
    [
        (401, DeviceConnectionError, "reopen"),
        (403, CommandError, "access denied"),
        (404, NotSupportedError, "not found"),
        (500, CommandError, "HTTP 500"),
        (302, CommandError, "HTTP 302"),
    ],
)
def test_error_statuses(tmp_path: Path, status: int, error: type[Exception], match: str) -> None:
    http = fake(**{"/api/things": httpx.Response(status, headers={"Location": "/api/things"})})
    transport = make(tmp_path, http)
    transport.open()
    with pytest.raises(error, match=match):
        transport.get("/api/things")
    # Exactly one GET: redirects are not followed, nothing is retried.
    assert http.sent == [LOGIN, ("GET", "/api/things")]


def test_403_keeps_the_body(tmp_path: Path) -> None:
    http = fake(**{"/api/things": httpx.Response(403, text="denied body")})
    transport = make(tmp_path, http)
    transport.open()
    with pytest.raises(CommandError) as excinfo:
        transport.get("/api/things")
    assert excinfo.value.command == "GET /api/things"
    assert excinfo.value.output == "denied body"


def raising(exc: Exception) -> FakeHTTP:
    http = fake()

    def handler(request: httpx.Request) -> httpx.Response:
        http.requests.append(request)
        if request.url.path == "/api/things":
            raise exc
        return http.routes[(request.method, request.url.path)]  # type: ignore[return-value]

    http.transport = httpx.MockTransport(handler)
    return http


def test_timeout(tmp_path: Path) -> None:
    http = raising(httpx.ReadTimeout("slow"))
    transport = make(tmp_path, http)
    transport.open()
    with pytest.raises(DeviceTimeoutError, match="timed out"):
        transport.get("/api/things")
    assert [r.url.path for r in http.requests] == ["/login", "/api/things"]


def test_connection_error(tmp_path: Path) -> None:
    http = raising(httpx.ConnectError("refused"))
    transport = make(tmp_path, http)
    transport.open()
    with pytest.raises(DeviceConnectionError, match="refused"):
        transport.get("/api/things")


def test_certificate_failure_names_the_verify_option(tmp_path: Path) -> None:
    cause = ssl.SSLCertVerificationError("self-signed certificate")
    err = httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]")
    err.__cause__ = cause
    http = raising(err)
    transport = make(tmp_path, http)
    transport.open()
    with pytest.raises(DeviceConnectionError, match="verify=False"):
        transport.get("/api/things")


def test_missing_ca_bundle_fails_before_anything_opens(tmp_path: Path, http: FakeHTTP) -> None:
    transport = DemoTransport(
        "fw1.example",
        CREDS,
        session_log=tmp_path / "s.log",
        verify=tmp_path / "missing.pem",
        http_transport=http.transport,
    )
    with pytest.raises(FileNotFoundError):
        transport.open()
    assert not transport.is_open
    assert not (tmp_path / "s.log").exists()
    assert http.sent == []


def test_failed_login_closes_without_logout(tmp_path: Path) -> None:
    http = FakeHTTP({LOGIN: httpx.Response(401)})
    transport = make(tmp_path, http)
    with pytest.raises(DeviceConnectionError, match="login failed"):
        transport.open()
    assert not transport.is_open
    assert http.sent == [LOGIN]


def test_failed_logout_is_a_warning_and_still_closes(
    opened: DemoTransport, http: FakeHTTP, caplog: pytest.LogCaptureFixture
) -> None:
    http.routes[LOGOUT] = httpx.Response(500)

    def broken() -> None:
        raise DeviceConnectionError("boom")

    opened._logout = broken  # type: ignore[method-assign]
    with caplog.at_level(logging.WARNING):
        opened.close()
    assert not opened.is_open
    assert "logout failed" in caplog.text


# -- session log --------------------------------------------------------------------


def test_session_log_masks_secrets_and_keeps_bodies(tmp_path: Path, http: FakeHTTP) -> None:
    transport = make(tmp_path, http)
    transport.open()
    transport.get("/api/things", params={"scope": "root"})
    transport.close()
    text = (tmp_path / "s.log").read_text()
    for secret in ("s3cret-pw", "cookie-secret-1", "csrf-value-123"):
        assert secret not in text
    assert "<request body withheld:" in text
    assert "set-cookie: session_key_443_abcdef12=<masked>; path=/; HttpOnly; secure" in text
    assert "session_key_443_abcdef12=<masked>; ccsrf_token_443_abcdef12=<masked>" in text
    assert "x-csrftoken: <masked>" in text
    assert ">>> " in text
    assert "GET https://fw1.example/api/things?scope=root" in text
    assert "<<< 200 OK" in text
    assert '{"results":[1,2]}' in text


def test_info_log_names_params_not_values(
    opened: DemoTransport, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="netsdk"):
        opened.get("/api/things", params={"scope": "secret-vdom-name"})
    assert "GET /api/things [params: scope]" in caplog.text
    assert "secret-vdom-name" not in caplog.text


def test_mask_cookie_name() -> None:
    assert mask_cookie_name("session_key_443_9f3a0b1c2d") == "session_key_443_<hash>"
    assert mask_cookie_name("APSCOOKIE_3943997904") == "APSCOOKIE_<hash>"
    assert mask_cookie_name("ccsrftoken") == "ccsrftoken"
