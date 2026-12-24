import json
import logging
from ipaddress import ip_address
from pathlib import Path
from typing import Any

import httpx
import pytest

from netsdk.core import (
    CommandError,
    Credentials,
    NetSDKError,
    NotSupportedError,
    ParseError,
    SupportsNeighbors,
)
from netsdk.core.testing import FakeHTTP
from netsdk.fortinet.fortigate import FortiGate, FortiGateNeighbor, FortiGateRESTTransport
from netsdk.fortinet.fortigate.endpoints import (
    CMDB_SYSTEM_VDOM,
    LOGIN_V2,
    LOGOUT,
    MONITOR_NETWORK_LLDP_NEIGHBORS,
)
from netsdk.fortinet.fortigate.parsers import lldp_neighbors_key, parse_lldp_neighbors

#: Key layout from the live probe (7.6, 2026-12-23); values are made up.
FIXTURES = Path(__file__).parent / "fixtures"
LLDP = (FIXTURES / "monitor_network_lldp_neighbors_7.6.json").read_text()
VDOMS = (FIXTURES / "cmdb_system_vdom_7.6.8.json").read_text()  # CUST-A, root
EMPTY = json.dumps({**json.loads(LLDP), "results": [], "vdom": "CUST-A"})


def with_neighbor(**changes: Any) -> str:
    data = json.loads(LLDP)
    row = data["results"][0]
    for key, value in changes.items():
        if value is None:
            row.pop(key, None)
        else:
            row[key] = value
    return json.dumps(data)


def test_neighbor_as_advertised() -> None:
    assert parse_lldp_neighbors({"root": LLDP, "CUST-A": EMPTY}) == [
        FortiGateNeighbor(
            protocol="lldp",
            local_interface="port1",
            remote_name="core-sw1(FDO00000000)",
            remote_port="Ethernet1/41",
            remote_port_description="to-fw1 port1",
            remote_chassis_id="00:de:fb:00:00:01",
            remote_platform=None,
            remote_description="Cisco Nexus Operating System (NX-OS) Software 10.4(5)",
            management_addresses=(ip_address("192.0.2.21"),),
            capabilities=(),
            vdom="root",
        )
    ]


def test_empty_values_are_none() -> None:
    n = parse_lldp_neighbors({"root": with_neighbor(port_desc="", system_desc=None)})[0]
    assert (n.remote_port_description, n.remote_description) == (None, None)


def test_ipv6_and_bad_management_addresses(caplog: pytest.LogCaptureFixture) -> None:
    items = [
        {"address": "2001:db8::21", "type": "ipv6"},
        {"address": "not-an-ip", "type": "ipv4"},
        {"type": "ipv4"},
    ]
    with caplog.at_level(logging.WARNING):
        n = parse_lldp_neighbors({"root": with_neighbor(addresses=items)})[0]
    assert n.management_addresses == (ip_address("2001:db8::21"),)
    assert "management address #2 is not an IP address" in caplog.text
    assert "management address #3 is not an IP address" in caplog.text
    assert "not-an-ip" not in caplog.text


def test_missing_local_port_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        n = parse_lldp_neighbors({"root": with_neighbor(port_name=None)})[0]
    assert n.local_interface is None
    assert "a neighbor has no local port name" in caplog.text


def test_unknown_fields_are_named_not_valued(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        parse_lldp_neighbors({"root": with_neighbor(capability="secret-caps")})
    assert "unknown neighbor field 'capability'" in caplog.text
    assert "secret-caps" not in caplog.text


@pytest.mark.parametrize(
    ("text", "match"),
    [
        (json.dumps({**json.loads(LLDP), "results": {}}), "'results' is not a list"),
        (json.dumps({**json.loads(LLDP), "results": ["x"]}), "a neighbor is not an object"),
        (with_neighbor(addresses={}), "'addresses' is not a list"),
    ],
)
def test_bad_responses(text: str, match: str) -> None:
    with pytest.raises(ParseError, match=match):
        parse_lldp_neighbors({"root": text})


def test_get_neighbors_reads_every_vdom(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def lldp(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=LLDP if request.url.params["vdom"] == "root" else EMPTY)

    http = FakeHTTP(
        {
            ("POST", LOGIN_V2): httpx.Response(
                200,
                json={"status_message": "LOGIN_SUCCESS"},
                headers=[("Set-Cookie", "session_key_443_1a2b3c4d=s; path=/")],
            ),
            ("POST", LOGOUT): httpx.Response(200),
            ("GET", CMDB_SYSTEM_VDOM): httpx.Response(200, text=VDOMS),
            ("GET", MONITOR_NETWORK_LLDP_NEIGHBORS): lldp,
        }
    )

    class FakeNetTransport(FortiGateRESTTransport):
        def __init__(self, *args: Any, **kw: Any) -> None:
            super().__init__(*args, http_transport=http.transport, **kw)

    monkeypatch.setattr(FortiGate, "transport_class", FakeNetTransport)
    dev = FortiGate(
        "fw1.example", Credentials(username="u", password="p"), session_log_dir=tmp_path
    )
    assert isinstance(dev, SupportsNeighbors)
    with dev:
        neighbors = dev.get_neighbors()
        raw = dev.get_neighbors_raw()
    assert [(n.vdom, n.local_interface) for n in neighbors] == [("root", "port1")]
    assert list(raw) == [CMDB_SYSTEM_VDOM, lldp_neighbors_key("CUST-A"), lldp_neighbors_key("root")]
    assert http.sent == [
        ("POST", LOGIN_V2),
        *[
            ("GET", CMDB_SYSTEM_VDOM),
            ("GET", f"{MONITOR_NETWORK_LLDP_NEIGHBORS}?vdom=CUST-A"),
            ("GET", f"{MONITOR_NETWORK_LLDP_NEIGHBORS}?vdom=root"),
        ]
        * 2,
        ("POST", LOGOUT),
    ]


#: Key layout of the live 503 (7.6.9 VM pair, 2026-12-24); values made up.
UNAVAILABLE = {
    "http_method": "GET",
    "vdom": "CUST-A",
    "path": "network",
    "name": "lldp",
    "action": "neighbors",
    "status": "error",
    "http_status": 503,
    "serial": "FGVMAZ0000000000",
    "version": "v7.6.9",
    "build": 3752,
}


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(503, json=UNAVAILABLE), NotSupportedError),
        (httpx.Response(503, text="<html>busy</html>"), CommandError),
        (httpx.Response(500, json={**UNAVAILABLE, "http_status": 500}), CommandError),
    ],
)
def test_only_the_fortios_503_means_not_available(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    response: httpx.Response,
    error: type[NetSDKError],
) -> None:
    http = FakeHTTP(
        {
            ("POST", LOGIN_V2): httpx.Response(
                200,
                json={"status_message": "LOGIN_SUCCESS"},
                headers=[("Set-Cookie", "session_key_443_1a2b3c4d=s; path=/")],
            ),
            ("POST", LOGOUT): httpx.Response(200),
            ("GET", CMDB_SYSTEM_VDOM): httpx.Response(200, text=VDOMS),
            ("GET", MONITOR_NETWORK_LLDP_NEIGHBORS): response,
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
        with pytest.raises(error) as excinfo:
            dev.get_neighbors()
        assert type(excinfo.value) is error
        assert dev.get_vdoms()  # the session is still usable
    assert excinfo.value.host == "fw1.example"
    assert "FGVMAZ" not in str(excinfo.value)
    # One neighbor read: no retry, and no reads of the remaining VDOMs.
    assert [p for _, p in http.sent].count(f"{MONITOR_NETWORK_LLDP_NEIGHBORS}?vdom=CUST-A") == 1
    assert len(http.sent) == 5
