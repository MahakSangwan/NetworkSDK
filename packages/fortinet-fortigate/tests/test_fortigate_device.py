import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from netsdk.core import (
    AuthenticationError,
    Credentials,
    DeviceConnectionError,
    RequestNotAllowedError,
)
from netsdk.core.testing import FakeHTTP
from netsdk.fortinet.fortigate import FortiGate, FortiGateRESTTransport
from netsdk.fortinet.fortigate.endpoints import (
    CMDB_SYSTEM_INTERFACE,
    CMDB_SYSTEM_SETTINGS,
    CMDB_SYSTEM_VDOM,
    CMDB_SYSTEM_VIRTUAL_SWITCH,
    LOGIN_LEGACY,
    LOGIN_V2,
    LOGOUT,
    MONITOR_NETWORK_LLDP_NEIGHBORS,
    MONITOR_SYSTEM_HA_PEER,
    MONITOR_SYSTEM_INTERFACE,
    MONITOR_SYSTEM_STATUS,
    READ_PATHS,
)

CREDS = Credentials(username="netops", password="Pa55-word!")
V2 = ("POST", LOGIN_V2)
LEGACY = ("POST", LOGIN_LEGACY)
OUT = ("POST", LOGOUT)
STATUS = ("GET", MONITOR_SYSTEM_STATUS)

V2_COOKIES = [
    ("Set-Cookie", "session_key_443_1a2b3c4d=sess-v2-secret; path=/; HttpOnly; secure"),
    ("Set-Cookie", "ccsrf_token_443_1a2b3c4d=csrf-v2-secret; path=/; secure"),
    ("Set-Cookie", "cmgmt_override_443_1a2b3c4d=0; path=/; secure"),
]
LEGACY_COOKIES = [
    ("Set-Cookie", "APSCOOKIE_3943997904=sess-legacy-secret; path=/; HttpOnly; secure"),
    ("Set-Cookie", 'ccsrftoken="csrf-legacy-secret"; path=/; secure'),
]


def v2_ok() -> httpx.Response:
    return httpx.Response(
        200, json={"status_message": "LOGIN_SUCCESS", "error": 0}, headers=V2_COOKIES
    )


def legacy_ok() -> httpx.Response:
    return httpx.Response(200, text="1", headers=LEGACY_COOKIES)


def status_body() -> httpx.Response:
    return httpx.Response(
        200,
        json={"http_method": "GET", "status": "success", "results": {"hostname": "fw"}},
    )


def routes(**overrides: httpx.Response) -> FakeHTTP:
    table: dict[tuple[str, str], httpx.Response | list[httpx.Response]] = {
        V2: v2_ok(),
        LEGACY: legacy_ok(),
        OUT: httpx.Response(200),
        STATUS: status_body(),
        ("GET", CMDB_SYSTEM_SETTINGS): httpx.Response(200, json={"vdom": "root"}),
    }
    for name, response in overrides.items():
        table[{"v2": V2, "legacy": LEGACY, "out": OUT, "status": STATUS}[name]] = response
    return FakeHTTP(table)


def make_device(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, http: FakeHTTP, **kwargs: Any
) -> FortiGate:
    class FakeNetTransport(FortiGateRESTTransport):
        def __init__(self, *args: Any, **kw: Any) -> None:
            super().__init__(*args, http_transport=http.transport, **kw)

    monkeypatch.setattr(FortiGate, "transport_class", FakeNetTransport)
    return FortiGate("fw1.example", CREDS, timeout=1.0, session_log_dir=tmp_path / "logs", **kwargs)


def header(http: FakeHTTP, index: int, name: str) -> str | None:
    value: str | None = http.requests[index].headers.get(name)
    return value


# -- v2 login (FortiOS 7.6.3+) ----------------------------------------------------


def test_v2_session_sends_exactly_login_reads_logout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    http = routes()
    with make_device(monkeypatch, tmp_path, http) as dev:
        assert dev.auth_method == "v2"
        body = dev.api_get(MONITOR_SYSTEM_STATUS)
        dev.api_get(CMDB_SYSTEM_SETTINGS, vdom="root")
    assert json.loads(body)["status"] == "success"
    assert http.sent == [
        V2,
        STATUS,
        ("GET", f"{CMDB_SYSTEM_SETTINGS}?vdom=root"),
        OUT,
    ]
    assert json.loads(http.requests[0].content) == {
        "username": "netops",
        "password": "Pa55-word!",
        "ack_pre_disclaimer": True,
        "ack_post_disclaimer": True,
    }
    assert header(http, 0, "content-type") == "application/json"
    assert dev.auth_method is None
    assert not dev.is_open


def test_only_logout_carries_the_csrf_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    http = routes()
    with make_device(monkeypatch, tmp_path, http) as dev:
        dev.api_get(MONITOR_SYSTEM_STATUS)
    assert [header(http, i, "x-csrftoken") for i in range(len(http.sent))] == [
        None,
        None,
        "csrf-v2-secret",
    ]
    assert "session_key_443_1a2b3c4d=sess-v2-secret" in (header(http, 1, "cookie") or "")


@pytest.mark.parametrize("auth", ["auto", "v2"])
@pytest.mark.parametrize("status", [401, 403])
def test_rejected_password_is_one_attempt_no_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, auth: str, status: int
) -> None:
    http = routes(v2=httpx.Response(status))
    dev = make_device(monkeypatch, tmp_path, http, auth=auth)
    with pytest.raises(AuthenticationError, match=f"HTTP {status}"):
        dev.open()
    assert http.sent == [V2]
    assert not dev.is_open


def test_login_failed_message_is_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    http = routes(v2=httpx.Response(200, json={"status_message": "LOGIN_FAILED", "error": 1}))
    with pytest.raises(AuthenticationError, match="LOGIN_FAILED"):
        make_device(monkeypatch, tmp_path, http).open()
    assert http.sent == [V2]


def test_failed_login_that_set_a_session_cookie_logs_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    http = routes(v2=httpx.Response(200, json={"status_message": "ODD"}, headers=V2_COOKIES))
    with pytest.raises(AuthenticationError):
        make_device(monkeypatch, tmp_path, http).open()
    assert http.sent == [V2, OUT]
    assert header(http, 1, "x-csrftoken") == "csrf-v2-secret"


def test_v2_success_without_session_cookie_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    http = routes(v2=httpx.Response(200, json={"status_message": "LOGIN_SUCCESS"}))
    with pytest.raises(AuthenticationError, match="no session cookie"):
        make_device(monkeypatch, tmp_path, http).open()
    assert http.sent == [V2]


def test_v2_html_answer_is_refused_with_legacy_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    http = routes(v2=httpx.Response(200, text="<html>login</html>"))
    with pytest.raises(AuthenticationError, match="auth='legacy'"):
        make_device(monkeypatch, tmp_path, http).open()
    assert http.sent == [V2]


# -- legacy login (/logincheck) -------------------------------------------------


@pytest.mark.parametrize("status", [404, 405])
def test_auto_falls_back_to_legacy_only_when_v2_is_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: int
) -> None:
    http = routes(v2=httpx.Response(status))
    with make_device(monkeypatch, tmp_path, http) as dev:
        assert dev.auth_method == "legacy"
        dev.api_get(MONITOR_SYSTEM_STATUS)
    assert http.sent == [V2, LEGACY, STATUS, OUT]
    assert parse_qs(http.requests[1].content.decode()) == {
        "username": ["netops"],
        "secretkey": ["Pa55-word!"],
    }
    # The quotes around the legacy cookie value are not part of the token.
    assert header(http, 3, "x-csrftoken") == "csrf-legacy-secret"


def test_v2_mode_never_tries_legacy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    http = routes(v2=httpx.Response(404))
    with pytest.raises(AuthenticationError, match="HTTP 404"):
        make_device(monkeypatch, tmp_path, http, auth="v2").open()
    assert http.sent == [V2]


def test_legacy_mode_never_tries_v2(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    http = routes()
    with make_device(monkeypatch, tmp_path, http, auth="legacy") as dev:
        assert dev.auth_method == "legacy"
    assert http.sent == [LEGACY, OUT]


def test_legacy_without_session_cookie_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    http = routes(legacy=httpx.Response(200, text="0"))
    with pytest.raises(AuthenticationError, match="no session cookie"):
        make_device(monkeypatch, tmp_path, http, auth="legacy").open()
    assert http.sent == [LEGACY]


# -- nothing outside the allowlist ------------------------------------------------


ALL_PATHS = sorted({*READ_PATHS, LOGIN_V2, LOGIN_LEGACY, LOGOUT, "/api/v2/cmdb/firewall/policy"})


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("path", ALL_PATHS)
def test_no_write_can_be_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, method: str, path: str
) -> None:
    http = routes()
    with make_device(monkeypatch, tmp_path, http) as dev:
        assert dev._transport is not None
        allowed = (method, path) in {V2, LEGACY, OUT}
        if not allowed:
            with pytest.raises(RequestNotAllowedError):
                dev._transport._request(method, path, json={"name": "x"})
            assert http.sent == [V2]


@pytest.mark.parametrize(
    "path",
    [
        "/api/v2/monitor/system/config/backup",
        "/api/v2/cmdb/firewall/policy",
        "/api/v2/monitor/system/status/",
        f"{MONITOR_SYSTEM_STATUS}?scope=global",
        LOGOUT,
        LOGIN_V2,
    ],
)
def test_api_get_is_limited_to_the_read_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str
) -> None:
    http = routes()
    with make_device(monkeypatch, tmp_path, http) as dev, pytest.raises(RequestNotAllowedError):
        dev.api_get(path)
    assert http.sent == [V2, OUT]


def test_api_get_reads_every_listed_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    http = routes()
    for path in (
        CMDB_SYSTEM_VDOM,
        CMDB_SYSTEM_INTERFACE,
        MONITOR_SYSTEM_HA_PEER,
        MONITOR_SYSTEM_INTERFACE,
        MONITOR_NETWORK_LLDP_NEIGHBORS,
        CMDB_SYSTEM_VIRTUAL_SWITCH,
    ):
        http.routes[("GET", path)] = httpx.Response(200, json={"results": []})
    with make_device(monkeypatch, tmp_path, http) as dev:
        for path in sorted(READ_PATHS):
            dev.api_get(path)
    assert http.sent == [V2, *[("GET", p) for p in sorted(READ_PATHS)], OUT]


def test_include_vlan_only_where_listed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    http = routes()
    http.routes[("GET", MONITOR_SYSTEM_INTERFACE)] = httpx.Response(200, json={})
    with make_device(monkeypatch, tmp_path, http) as dev:
        dev.api_get(MONITOR_SYSTEM_INTERFACE, vdom="root", params={"include_vlan": "true"})
        with pytest.raises(RequestNotAllowedError, match="include_vlan"):
            dev.api_get(CMDB_SYSTEM_SETTINGS, vdom="root", params={"include_vlan": "true"})
        with pytest.raises(RequestNotAllowedError, match="action"):
            dev.api_get(MONITOR_SYSTEM_INTERFACE, params={"action": "x"})
        with pytest.raises(ValueError, match="vdom="):
            dev.api_get(MONITOR_SYSTEM_INTERFACE, params={"vdom": "root"})
    assert http.sent == [
        V2,
        ("GET", f"{MONITOR_SYSTEM_INTERFACE}?include_vlan=true&vdom=root"),
        OUT,
    ]


def test_empty_vdom_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    http = routes()
    with make_device(monkeypatch, tmp_path, http) as dev, pytest.raises(ValueError, match="vdom"):
        dev.api_get(CMDB_SYSTEM_SETTINGS, vdom="")
    assert http.sent == [V2, OUT]


def test_api_get_on_closed_device(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    http = routes()
    with pytest.raises(DeviceConnectionError, match="not open"):
        make_device(monkeypatch, tmp_path, http).api_get(MONITOR_SYSTEM_STATUS)
    assert http.sent == []


# -- construction, logout, logs --------------------------------------------------------


def test_password_is_required() -> None:
    key_only = Credentials(username="netops", key_file=Path("/nonexistent/key"))
    with pytest.raises(ValueError, match="password"):
        FortiGate("fw1.example", key_only)


def test_auth_mode_is_checked() -> None:
    with pytest.raises(ValueError, match="auth"):
        FortiGate("fw1.example", CREDS, auth="token")  # type: ignore[arg-type]


def test_verify_off_warns_once_per_device(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    http = routes()
    dev = make_device(monkeypatch, tmp_path, http, verify=False)
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            dev.open()
            dev.close()
    assert caplog.text.count("verification is off") == 1


def test_logout_error_status_is_a_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    http = routes(out=httpx.Response(500))
    dev = make_device(monkeypatch, tmp_path, http)
    dev.open()
    with caplog.at_level(logging.WARNING):
        dev.close()
    assert "logout returned HTTP 500" in caplog.text
    assert not dev.is_open


def test_close_without_open_sends_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    http = routes()
    make_device(monkeypatch, tmp_path, http).close()
    assert http.sent == []


def test_session_log_has_no_secrets(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    http = routes()
    with make_device(monkeypatch, tmp_path, http) as dev:
        dev.api_get(MONITOR_SYSTEM_STATUS)
    assert dev.session_log is not None
    text = dev.session_log.read_text()
    for secret in ("Pa55-word!", "sess-v2-secret", "csrf-v2-secret"):
        assert secret not in text
    assert "session_key_443_1a2b3c4d=<masked>" in text
    assert '"hostname":"fw"' in text


def test_info_log_masks_cookie_hashes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    http = routes()
    with caplog.at_level(logging.INFO, logger="netsdk"), make_device(monkeypatch, tmp_path, http):
        pass
    assert (
        "logged in (v2), cookies: ccsrf_token_443_<hash>, cmgmt_override_443_<hash>, "
        "session_key_443_<hash>" in caplog.text
    )
    assert "1a2b3c4d" not in caplog.text
    assert "logged out (HTTP 200)" in caplog.text


# -- disclaimers and other login outcomes ---------------------------------------------


def test_disclaimers_are_acknowledged_in_the_one_login_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    banner = "Authorized use only. Corp-Secret-Banner-Text"
    http = routes(
        v2=httpx.Response(
            200,
            json={"status_message": "LOGIN_SUCCESS", "pre_login_disclaimer": banner},
            headers=V2_COOKIES,
        )
    )
    with (
        caplog.at_level(logging.INFO, logger="netsdk"),
        make_device(monkeypatch, tmp_path, http) as dev,
    ):
        assert dev.auth_method == "v2"
    assert http.sent == [V2, OUT]
    assert json.loads(http.requests[0].content) == {
        "username": "netops",
        "password": "Pa55-word!",
        "ack_pre_disclaimer": True,
        "ack_post_disclaimer": True,
    }
    assert f"accepted the pre-login disclaimer ({len(banner)} characters)" in caplog.text
    assert "Corp-Secret" not in caplog.text


@pytest.mark.parametrize("kind", ["PRE", "POST"])
def test_disclaimer_is_not_accepted_when_turned_off_and_never_retried(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    message = f"LOGIN_ACCEPT_{kind}_LOGIN_DISCLAIMER"
    http = routes(v2=httpx.Response(200, json={"status_message": message}))
    with pytest.raises(AuthenticationError, match="accept_disclaimers=True") as excinfo:
        make_device(monkeypatch, tmp_path, http, accept_disclaimers=False).open()
    assert message in str(excinfo.value)
    assert "auth='legacy'" not in str(excinfo.value)
    assert http.sent == [V2]
    assert "ack_pre_disclaimer" not in json.loads(http.requests[0].content)


def test_disclaimer_still_asked_after_acknowledging(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    http = routes(
        v2=httpx.Response(200, json={"status_message": "LOGIN_ACCEPT_PRE_LOGIN_DISCLAIMER"})
    )
    with pytest.raises(AuthenticationError, match="did not take"):
        make_device(monkeypatch, tmp_path, http).open()
    assert http.sent == [V2]


@pytest.mark.parametrize(
    ("message", "explained"),
    [
        ("LOGIN_FAILED", "username or password rejected"),
        ("LOGIN_LOCKED_OUT", "locked out"),
        ("LOGIN_TFA", "two-factor"),
        ("LOGIN_CHANGE_PWD_NEEDED", "never does that"),
    ],
)
def test_known_login_failures_are_explained_without_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, message: str, explained: str
) -> None:
    http = routes(v2=httpx.Response(200, json={"status_message": message}))
    with pytest.raises(AuthenticationError, match=explained) as excinfo:
        make_device(monkeypatch, tmp_path, http).open()
    assert "auth='legacy'" not in str(excinfo.value)
    assert http.sent == [V2]
