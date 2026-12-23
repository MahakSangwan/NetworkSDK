import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from netsdk.core import LAG, Credentials, ParseError
from netsdk.core.testing import FakeHTTP
from netsdk.fortinet.fortigate import (
    FortiGate,
    FortiGateAggregate,
    FortiGateAggregateMember,
    FortiGateRESTTransport,
)
from netsdk.fortinet.fortigate.endpoints import (
    CMDB_SYSTEM_INTERFACE,
    LOGIN_V2,
    LOGOUT,
    MONITOR_SYSTEM_INTERFACE,
)
from netsdk.fortinet.fortigate.parsers import (
    aggregate_vdoms,
    monitor_interface_key,
    parse_aggregates,
)

FIXTURES = Path(__file__).parent / "fixtures"
CMDB_BASE = json.loads((FIXTURES / "cmdb_system_interface_7.6.8.json").read_text())
ROOT = (FIXTURES / "monitor_system_interface_root_7.6.8.json").read_text()
MONITORS = {"root": ROOT}  # port1 and port3 up, port2 down


def member(port: str) -> dict[str, str]:
    return {"interface-name": port, "q_origin_key": port}


def cmdb(agg1: dict[str, Any] | None = None, extra: list[dict[str, Any]] | None = None) -> str:
    data = json.loads(json.dumps(CMDB_BASE))
    for row in data["results"]:
        if row["name"] == "agg1":
            row.update(
                {
                    "member": [member("port1"), member("port3")],
                    "lacp-mode": "active",
                    "min-links": 1,
                }
            )
            row.update(agg1 or {})
    data["results"] += extra or []
    return json.dumps(data)


def redundant(name: str = "red1", ports: tuple[str, ...] = ("port2", "port3")) -> dict[str, Any]:
    return {
        "name": name,
        "vdom": "root",
        "type": "redundant",
        "status": "up",
        "member": [member(p) for p in ports],
        "lacp-mode": "active",
        "min-links": 1,
    }


def by_name(aggregates: list[FortiGateAggregate]) -> dict[str, FortiGateAggregate]:
    return {a.name: a for a in aggregates}


def test_lacp_aggregate() -> None:
    assert parse_aggregates(cmdb(), MONITORS) == [
        FortiGateAggregate(
            name="agg1",
            oper_up=True,
            protocol="lacp",
            members=(
                FortiGateAggregateMember(interface="port1", bundled=None, link_up=True),
                FortiGateAggregateMember(interface="port3", bundled=None, link_up=True),
            ),
            vdom="root",
            type="aggregate",
            lacp_mode="active",
            min_links=1,
        )
    ]
    assert isinstance(parse_aggregates(cmdb(), MONITORS)[0], LAG)


@pytest.mark.parametrize(
    ("changes", "up"),
    [
        ({"min-links": 2}, True),  # both members up
        ({"member": [member("port1"), member("port2")], "min-links": 2}, False),
        ({"member": [member("port1"), member("port2")], "min-links": 1}, True),
        ({"member": [member("port2")]}, False),
        ({"member": []}, False),
    ],
)
def test_oper_up_is_derived_from_min_links(changes: dict[str, Any], up: bool) -> None:
    assert parse_aggregates(cmdb(changes), MONITORS)[0].oper_up is up


@pytest.mark.parametrize(("mode", "protocol"), [("passive", "lacp"), ("static", "static")])
def test_protocol(mode: str, protocol: str) -> None:
    assert parse_aggregates(cmdb({"lacp-mode": mode}), MONITORS)[0].protocol == protocol


def test_unknown_lacp_mode(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        agg = parse_aggregates(cmdb({"lacp-mode": "fast"}), MONITORS)[0]
    assert (agg.protocol, agg.lacp_mode) == (None, "fast")
    assert "unknown lacp-mode 'fast'" in caplog.text


def test_redundant_interfaces_are_included() -> None:
    red = by_name(parse_aggregates(cmdb(extra=[redundant()]), MONITORS))["red1"]
    assert (red.type, red.protocol, red.lacp_mode, red.min_links) == ("redundant", None, None, 1)
    assert [m.link_up for m in red.members] == [False, True]
    assert red.oper_up is True  # one member up is enough


def test_member_without_link_state_counts_as_down(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        agg = parse_aggregates(cmdb({"member": [member("vpn-hub")]}), MONITORS)[0]
    assert (agg.members[0].link_up, agg.oper_up) == (None, False)
    assert "aggregate agg1: a member has no link state" in caplog.text
    assert "vpn-hub" not in caplog.text


def test_bad_min_links(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert parse_aggregates(cmdb({"min-links": 0}), MONITORS)[0].min_links == 1
    assert "'min-links' is not a count" in caplog.text


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"member": {}}, "'member' is not a list"),
        ({"member": ["port1"]}, "a member is not an object"),
        ({"member": [{"name": "port1"}]}, "member: 'interface-name' missing or empty"),
    ],
)
def test_bad_members(changes: dict[str, Any], match: str) -> None:
    with pytest.raises(ParseError, match=match):
        parse_aggregates(cmdb(changes), MONITORS)


def test_no_aggregates() -> None:
    data = json.loads(cmdb())
    data["results"] = [r for r in data["results"] if r["type"] != "aggregate"]
    assert parse_aggregates(json.dumps(data), MONITORS) == []
    assert aggregate_vdoms(json.dumps(data)) == []


def test_get_aggregates_reads_only_vdoms_with_aggregates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    http = FakeHTTP(
        {
            ("POST", LOGIN_V2): httpx.Response(
                200,
                json={"status_message": "LOGIN_SUCCESS"},
                headers=[("Set-Cookie", "session_key_443_1a2b3c4d=s; path=/")],
            ),
            ("POST", LOGOUT): httpx.Response(200),
            ("GET", CMDB_SYSTEM_INTERFACE): httpx.Response(200, text=cmdb()),
            ("GET", MONITOR_SYSTEM_INTERFACE): httpx.Response(200, text=ROOT),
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
        aggregates = dev.get_aggregates()
        raw = dev.get_aggregates_raw()
    assert [a.name for a in aggregates] == ["agg1"]
    assert list(raw) == [CMDB_SYSTEM_INTERFACE, monitor_interface_key("root")]
    assert http.sent == [
        ("POST", LOGIN_V2),
        *[
            ("GET", CMDB_SYSTEM_INTERFACE),
            ("GET", f"{MONITOR_SYSTEM_INTERFACE}?include_vlan=true&vdom=root"),
        ]
        * 2,
        ("POST", LOGOUT),
    ]
