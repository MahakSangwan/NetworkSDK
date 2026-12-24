import json
import logging
from ipaddress import IPv4Interface
from pathlib import Path
from typing import Any

import httpx
import pytest

from netsdk.core import Credentials, ParseError, SupportsIPAddresses
from netsdk.core.testing import FakeHTTP
from netsdk.fortinet.fortigate import FortiGate, FortiGateIPAddress, FortiGateRESTTransport
from netsdk.fortinet.fortigate.endpoints import (
    CMDB_SYSTEM_INTERFACE,
    LOGIN_V2,
    LOGOUT,
    MONITOR_SYSTEM_INTERFACE,
)
from netsdk.fortinet.fortigate.parsers import (
    dynamic_vdoms,
    monitor_interface_key,
    parse_ip_addresses,
)

FIXTURES = Path(__file__).parent / "fixtures"
CMDB_BASE = json.loads((FIXTURES / "cmdb_system_interface_7.6.8.json").read_text())
ROOT_BASE = json.loads((FIXTURES / "monitor_system_interface_root_7.6.8.json").read_text())

#: Addresses per interface on top of the interface fixtures (made up).
CMDB_CHANGES: dict[str, dict[str, Any]] = {
    "port1": {
        "ip": "10.0.0.1 255.255.255.0",
        "secondary-IP": "enable",
        "secondaryip": [
            {"id": 1, "ip": "10.0.1.1 255.255.255.0", "allowaccess": "ping"},
            {"id": 2, "ip": "10.0.2.1 255.255.255.128", "allowaccess": ""},
        ],
    },
    "port3": {
        "ip": "10.9.9.1 255.255.255.0",
        "secondary-IP": "disable",
        "secondaryip": [{"id": 1, "ip": "10.9.8.1 255.255.255.0"}],
    },
    "vpn-hub": {"ip": "169.254.0.1 255.255.255.255"},
    "cust-a-v100": {"ip": "192.0.2.1 255.255.255.252", "vrf": 5},
}


def cmdb(**overrides: dict[str, Any]) -> str:
    data = json.loads(json.dumps(CMDB_BASE))
    for row in data["results"]:
        row.update(CMDB_CHANGES.get(row["name"], {}))
        row.update(overrides.get(row["name"].replace("-", "_"), {}))
    return json.dumps(data)


def root_monitor(ip: str = "198.51.100.7", mask: Any = 32) -> str:
    data = json.loads(json.dumps(ROOT_BASE))
    data["results"]["pppoe1"].update(ip=ip, mask=mask)
    return json.dumps(data)


def addr(interface: str, address: str, **kw: Any) -> FortiGateIPAddress:
    kw.setdefault("vdom", "root")
    kw.setdefault("mode", "static")
    return FortiGateIPAddress(interface=interface, address=IPv4Interface(address), **kw)


def test_one_record_per_address_primary_first() -> None:
    assert parse_ip_addresses(cmdb(), {"root": root_monitor()}) == [
        addr("port1", "10.0.0.1/24"),
        addr("port1", "10.0.1.1/24", secondary=True),
        addr("port1", "10.0.2.1/25", secondary=True),
        addr("port3", "10.9.9.1/24"),
        addr("vpn-hub", "169.254.0.1/32"),
        addr("cust-a-v100", "192.0.2.1/30", vdom="CUST-A", vrf="5"),
        addr("pppoe1", "198.51.100.7/32", mode="pppoe"),
    ]


def test_no_address_gives_no_record() -> None:
    names = {r.interface for r in parse_ip_addresses(cmdb(), {"root": root_monitor()})}
    assert {"port2", "agg1"}.isdisjoint(names)  # 0.0.0.0 0.0.0.0


def test_disabled_secondaries_are_not_reported() -> None:
    port3 = [r for r in parse_ip_addresses(cmdb(), {}) if r.interface == "port3"]
    assert [str(r.address) for r in port3] == ["10.9.9.1/24"]


def test_dynamic_interface_without_lease_or_monitor_has_none() -> None:
    assert not [r for r in parse_ip_addresses(cmdb(), {}) if r.interface == "pppoe1"]
    no_lease = parse_ip_addresses(cmdb(), {"root": root_monitor("0.0.0.0", 0)})
    assert not [r for r in no_lease if r.interface == "pppoe1"]


def test_dynamic_ignores_the_configured_address() -> None:
    text = cmdb(port2={"mode": "dhcp", "ip": "10.5.5.5 255.255.255.0"})
    data = json.loads(root_monitor())
    data["results"]["port2"].update(ip="203.0.113.9", mask=23)
    port2 = [
        r for r in parse_ip_addresses(text, {"root": json.dumps(data)}) if r.interface == "port2"
    ]
    assert port2 == [addr("port2", "203.0.113.9/23", mode="dhcp")]


def test_ha_management_address_is_a_marked_record_after_the_others() -> None:
    # Live 2026-12-24: one per unit, on the management port, same format as `ip`.
    text = cmdb(port1={"management-ip": "10.0.0.2 255.255.255.0"})
    port1 = [r for r in parse_ip_addresses(text, {}) if r.interface == "port1"]
    assert port1 == [
        addr("port1", "10.0.0.1/24"),
        addr("port1", "10.0.1.1/24", secondary=True),
        addr("port1", "10.0.2.1/25", secondary=True),
        addr("port1", "10.0.0.2/24", ha_management=True),
    ]


def test_ha_management_address_alone_or_without_a_lease() -> None:
    text = cmdb(
        port2={"management-ip": "10.0.0.3 255.255.255.0"},
        pppoe1={"management-ip": "10.0.0.4 255.255.255.0"},
    )
    records = [r for r in parse_ip_addresses(text, {}) if r.ha_management]
    assert records == [
        addr("port2", "10.0.0.3/24", ha_management=True),
        addr("pppoe1", "10.0.0.4/24", mode="pppoe", ha_management=True),
    ]


def test_unset_ha_management_address_gives_no_record() -> None:
    text = cmdb(port1={"management-ip": "0.0.0.0 0.0.0.0"})
    assert parse_ip_addresses(text, {}) == parse_ip_addresses(cmdb(), {})


def test_dynamic_vdoms() -> None:
    assert dynamic_vdoms(cmdb()) == ["root"]
    assert dynamic_vdoms(cmdb(cust_a_v100={"mode": "dhcp"})) == ["CUST-A", "root"]


def test_unknown_mode_is_read_as_static(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        records = parse_ip_addresses(cmdb(port3={"mode": "ipam"}), {})
    assert addr("port3", "10.9.9.1/24", mode="ipam") in records
    assert "unknown mode 'ipam'" in caplog.text


def test_odd_vrf_is_none(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        records = parse_ip_addresses(cmdb(cust_a_v100={"vrf": "5"}), {})
    assert [r.vrf for r in records if r.interface == "cust-a-v100"] == [None]
    assert "'vrf' is not a VRF number" in caplog.text


@pytest.mark.parametrize(
    ("text", "monitors", "match"),
    [
        (cmdb(port1={"ip": "10.0.0.1"}), {}, "'ip': not an address and netmask"),
        (cmdb(port1={"ip": "10.0.0.1 255.0.255.0"}), {}, "'ip': not an address and netmask"),
        (cmdb(port1={"ip": 5}), {}, "'ip': not an address and netmask"),
        (
            cmdb(port1={"secondaryip": [{"ip": "x y"}]}),
            {},
            "secondary 'ip': not an address and netmask",
        ),
        (cmdb(port1={"secondaryip": {}}), {}, "'secondaryip' is not a list"),
        (cmdb(port1={"management-ip": "10.0.0.1"}), {}, "'management-ip': not an address and"),
        (cmdb(), {"root": root_monitor(mask="255.255.255.255")}, "not an address and prefix"),
        (cmdb(), {"root": root_monitor(mask=33)}, "not an address and prefix"),
        (cmdb(), {"root": root_monitor(ip="x")}, "not an address and prefix"),
    ],
)
def test_bad_addresses_name_the_interface_not_the_value(
    text: str, monitors: dict[str, str], match: str
) -> None:
    with pytest.raises(ParseError, match=match) as excinfo:
        parse_ip_addresses(text, monitors)
    assert "10.0.0.1" not in str(excinfo.value)


def make_device(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[FortiGate, FakeHTTP]:
    http = FakeHTTP(
        {
            ("POST", LOGIN_V2): httpx.Response(
                200,
                json={"status_message": "LOGIN_SUCCESS"},
                headers=[("Set-Cookie", "session_key_443_1a2b3c4d=s; path=/")],
            ),
            ("POST", LOGOUT): httpx.Response(200),
            ("GET", CMDB_SYSTEM_INTERFACE): httpx.Response(200, text=cmdb()),
            ("GET", MONITOR_SYSTEM_INTERFACE): httpx.Response(200, text=root_monitor()),
        }
    )

    class FakeNetTransport(FortiGateRESTTransport):
        def __init__(self, *args: Any, **kw: Any) -> None:
            super().__init__(*args, http_transport=http.transport, **kw)

    monkeypatch.setattr(FortiGate, "transport_class", FakeNetTransport)
    dev = FortiGate(
        "fw1.example", Credentials(username="u", password="p"), session_log_dir=tmp_path
    )
    return dev, http


def test_monitor_is_read_only_for_vdoms_with_dynamic_interfaces(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dev, http = make_device(monkeypatch, tmp_path)
    assert isinstance(dev, SupportsIPAddresses)
    with dev:
        records = dev.get_ip_addresses()
        raw = dev.get_ip_addresses_raw()
    assert len(records) == 7
    assert list(raw) == [CMDB_SYSTEM_INTERFACE, monitor_interface_key("root")]
    assert "c2VjcmV0" not in raw[CMDB_SYSTEM_INTERFACE]  # masked like get_interfaces_raw()
    assert http.sent == [
        ("POST", LOGIN_V2),
        *[
            ("GET", CMDB_SYSTEM_INTERFACE),
            ("GET", f"{MONITOR_SYSTEM_INTERFACE}?include_vlan=true&vdom=root"),
        ]
        * 2,
        ("POST", LOGOUT),
    ]
