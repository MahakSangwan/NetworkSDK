import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from netsdk.core import Credentials, ParseError
from netsdk.core.testing import FakeHTTP
from netsdk.fortinet.fortigate import FortiGate, FortiGateRESTTransport, FortiGateVDOM
from netsdk.fortinet.fortigate.endpoints import CMDB_SYSTEM_VDOM, LOGIN_V2, LOGOUT
from netsdk.fortinet.fortigate.parsers import parse_vdoms

#: Field names assumed (D61), values made up; live-checked by the first run.
VDOMS = (Path(__file__).parent / "fixtures" / "cmdb_system_vdom_7.6.8.json").read_text()


def with_rows(rows: list[Any]) -> str:
    return json.dumps({**json.loads(VDOMS), "results": rows})


def test_every_vdom_in_order() -> None:
    assert parse_vdoms(VDOMS) == [
        FortiGateVDOM(name="CUST-A", short_name="CUST-A", vdom_type="traffic", vcluster_id=0),
        FortiGateVDOM(name="root", short_name="root", vdom_type="admin", vcluster_id=0),
    ]


def test_name_only_is_enough(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert parse_vdoms(with_rows([{"name": "root"}])) == [FortiGateVDOM(name="root")]
    assert caplog.text == ""


def test_unknown_fields_are_named_once_not_valued(caplog: pytest.LogCaptureFixture) -> None:
    rows = [{"name": "a", "ngfw-mode": "secret-1"}, {"name": "b", "ngfw-mode": "secret-2"}]
    with caplog.at_level(logging.WARNING):
        parse_vdoms(with_rows(rows))
    assert caplog.text.count("unknown VDOM field 'ngfw-mode'") == 1
    assert "secret" not in caplog.text


@pytest.mark.parametrize(
    ("rows", "match"),
    [
        ([{"short-name": "x"}], "'name' missing or empty"),
        (["root"], "a VDOM is not an object"),
        ({}, "'results' is not a list"),
    ],
)
def test_bad_responses(rows: Any, match: str) -> None:
    with pytest.raises(ParseError, match=match):
        parse_vdoms(with_rows(rows))


def test_get_vdoms_sends_one_get(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    http = FakeHTTP(
        {
            ("POST", LOGIN_V2): httpx.Response(
                200,
                json={"status_message": "LOGIN_SUCCESS"},
                headers=[("Set-Cookie", "session_key_443_1a2b3c4d=s; path=/")],
            ),
            ("POST", LOGOUT): httpx.Response(200),
            ("GET", CMDB_SYSTEM_VDOM): httpx.Response(200, text=VDOMS),
        }
    )

    class FakeNetTransport(FortiGateRESTTransport):
        def __init__(self, *args: Any, **kw: Any) -> None:
            super().__init__(*args, http_transport=http.transport, **kw)

    monkeypatch.setattr(FortiGate, "transport_class", FakeNetTransport)
    dev = FortiGate(
        "fw1.example", Credentials(username="u", password="p"), session_log_dir=tmp_path
    )
    with dev:
        assert [v.name for v in dev.get_vdoms()] == ["CUST-A", "root"]
        assert dev.get_vdoms_raw() == {CMDB_SYSTEM_VDOM: VDOMS}
    assert http.sent == [
        ("POST", LOGIN_V2),
        ("GET", CMDB_SYSTEM_VDOM),
        ("GET", CMDB_SYSTEM_VDOM),
        ("POST", LOGOUT),
    ]
