import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from netsdk.core import Credentials, ParseError, SupportsInterfaces
from netsdk.core.testing import FakeHTTP
from netsdk.fortinet.fortigate import FortiGate, FortiGateInterface, FortiGateRESTTransport
from netsdk.fortinet.fortigate.endpoints import (
    CMDB_SYSTEM_INTERFACE,
    CMDB_SYSTEM_VIRTUAL_SWITCH,
    LOGIN_V2,
    LOGOUT,
    MONITOR_SYSTEM_INTERFACE,
)
from netsdk.fortinet.fortigate.parsers import (
    check_masked,
    mask_secrets,
    monitor_interface_key,
    parse_interfaces,
)

#: Layouts from the live interface probe (7.6.8/7.6.9, 2026-12-21): monitor
#: results keyed by name, VLANs only with include_vlan, no tunnels, duplex 0
#: on up links. Values are made up.
FIXTURES = Path(__file__).parent / "fixtures"
CMDB = (FIXTURES / "cmdb_system_interface_7.6.8.json").read_text()
ROOT = (FIXTURES / "monitor_system_interface_root_7.6.8.json").read_text()
CUST = (FIXTURES / "monitor_system_interface_cust-a_7.6.8.json").read_text()
MONITORS = {"root": ROOT, "CUST-A": CUST}
#: Key layout from live 7.6 HA pair (2026-12-24): `lan` with port2 and port3.
SWITCHES = (FIXTURES / "cmdb_system_virtual_switch_7.6.json").read_text()


def by_name(interfaces: list[FortiGateInterface]) -> dict[str, FortiGateInterface]:
    return {i.name: i for i in interfaces}


def cmdb_with(name: str, **changes: Any) -> str:
    data = json.loads(CMDB)
    for row in data["results"]:
        if row["name"] == name:
            row.update(changes)
    return json.dumps(data)


def test_every_configured_interface_in_order() -> None:
    names = [i.name for i in parse_interfaces(CMDB, MONITORS)]
    assert names == ["port1", "port2", "port3", "agg1", "vpn-hub", "cust-a-v100", "pppoe1"]


def test_physical_up_with_forced_speed() -> None:
    port1 = by_name(parse_interfaces(CMDB, MONITORS))["port1"]
    assert port1 == FortiGateInterface(
        name="port1",
        description="Core uplink",
        enabled=True,
        oper_up=True,
        mac_address="00:09:0f:aa:00:01",
        mtu=9000,
        speed=10_000_000,
        duplex="full",
        vdom="root",
        type="physical",
        alias="uplink",
        role="lan",
        vlan_id=None,
        parent=None,
        configured_speed="10000full",
    )


def test_admin_down_auto_has_no_speed() -> None:
    port2 = by_name(parse_interfaces(CMDB, MONITORS))["port2"]
    assert (port2.enabled, port2.oper_up, port2.speed, port2.duplex) == (False, False, None, None)


def test_up_link_with_duplex_zero_keeps_the_configured_duplex() -> None:
    # Monitor duplex 0 on an up link means "not reported", never half.
    port3 = by_name(parse_interfaces(CMDB, MONITORS))["port3"]
    assert (port3.oper_up, port3.speed, port3.duplex) == (True, 1_000_000, "full")
    auto = by_name(parse_interfaces(cmdb_with("port3", speed="auto"), MONITORS))["port3"]
    assert (auto.speed, auto.duplex) == (1_000_000, None)


def test_down_link_reports_the_configured_speed() -> None:
    text = cmdb_with("port2", speed="40000full", status="up")
    port2 = by_name(parse_interfaces(text, MONITORS))["port2"]
    assert (port2.oper_up, port2.speed, port2.duplex) == (False, 40_000_000, "full")


def test_tunnel_has_no_link_state() -> None:
    tunnel = by_name(parse_interfaces(CMDB, MONITORS))["vpn-hub"]
    assert (tunnel.oper_up, tunnel.mac_address, tunnel.type) == (None, None, "tunnel")
    assert tunnel.parent is None  # only VLANs get a parent


def test_vlan_from_another_vdom() -> None:
    vlan = by_name(parse_interfaces(CMDB, MONITORS))["cust-a-v100"]
    assert (vlan.vdom, vlan.vlan_id, vlan.parent, vlan.oper_up, vlan.speed) == (
        "CUST-A",
        100,
        "agg1",
        True,
        20_000_000,
    )


def test_without_the_vlan_vdom_read_the_vlan_has_no_state() -> None:
    vlan = by_name(parse_interfaces(CMDB, {"root": ROOT}))["cust-a-v100"]
    assert vlan.oper_up is None


@pytest.mark.parametrize("setting", ["5000auto", "10000auto", "auto"])
def test_negotiated_speed_settings_are_not_warned(
    caplog: pytest.LogCaptureFixture, setting: str
) -> None:
    # Live 2026-12-23: "5000auto" is auto-negotiation capped at 5000 Mbit/s.
    text = cmdb_with("port2", speed=setting)
    text = json.dumps(
        {
            **json.loads(text),
            "results": [
                {**row, "speed": setting} if row["name"] == "port3" else row
                for row in json.loads(text)["results"]
            ],
        }
    )
    with caplog.at_level(logging.WARNING):
        interfaces = by_name(parse_interfaces(text, MONITORS))
    assert (interfaces["port2"].speed, interfaces["port2"].duplex) == (None, None)  # down
    assert interfaces["port3"].speed == 1_000_000  # up: the live speed
    assert interfaces["port3"].configured_speed == setting
    assert "unknown speed setting" not in caplog.text


def test_unknown_speed_setting(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        port2 = by_name(parse_interfaces(cmdb_with("port2", speed="10000fd"), MONITORS))["port2"]
    assert port2.speed is None
    assert "unknown speed setting '10000fd'" in caplog.text


def test_monitor_only_interface_is_counted_not_named(caplog: pytest.LogCaptureFixture) -> None:
    data = json.loads(ROOT)
    data["results"]["ghost-if"] = dict(data["results"]["port1"], name="ghost-if")
    with caplog.at_level(logging.WARNING):
        parse_interfaces(CMDB, {"root": json.dumps(data), "CUST-A": CUST})
    assert "1 interface(s) in the monitor but not in the configuration" in caplog.text
    assert "ghost-if" not in caplog.text


@pytest.mark.parametrize(
    ("text", "monitors", "match"),
    [
        (cmdb_with("port1", status="admin-up"), MONITORS, "'status' is not up/down"),
        (cmdb_with("port1", vdom=""), MONITORS, "'vdom' missing or empty"),
        (json.dumps({**json.loads(CMDB), "results": {}}), MONITORS, "'results' is not a list"),
        (CMDB, {"root": json.dumps({**json.loads(ROOT), "results": []})}, "not an object"),
        (
            CMDB,
            {"root": ROOT.replace('"link": true', '"link": "up"', 1)},
            "'link' is not true/false",
        ),
    ],
)
def test_bad_responses(text: str, monitors: dict[str, str], match: str) -> None:
    with pytest.raises(ParseError, match=match):
        parse_interfaces(text, monitors)


# -- masking -------------------------------------------------------------------------


def test_mask_keeps_everything_but_secret_values() -> None:
    masked = mask_secrets(CMDB)
    assert "c2VjcmV0LXBwcG9lLXZhbHVl" not in masked
    assert '"password": "' + "*" * len("ENC c2VjcmV0LXBwcG9lLXZhbHVl") + '"' in masked
    assert '"eap-password": ""' in masked
    assert '"username": "isp-user"' in masked  # not a secret
    assert len(masked) == len(CMDB)
    check_masked(masked, CMDB_SYSTEM_INTERFACE)
    assert parse_interfaces(masked, MONITORS) == parse_interfaces(CMDB, MONITORS)


@pytest.mark.parametrize(
    "text",
    [
        '{"psksecret": "ENC x\\"y\\\\z", "a": "keep"}',
        '{\n  "pptp-password"\n  :\n  "ENC abc"\n}',
        '{"results": [{"Password": "x"}, {"auth-secret": "y"}]}',
    ],
)
def test_mask_handles_escapes_spacing_and_names(text: str) -> None:
    masked = mask_secrets(text)
    check_masked(masked, "p")
    for secret in ("ENC", '"x"', '"y"'):
        assert secret not in masked


def test_check_masked_refuses_a_missed_secret() -> None:
    with pytest.raises(ParseError, match="'password' is not masked") as excinfo:
        check_masked('{"results": [{"password": "ENC abc"}]}', CMDB_SYSTEM_INTERFACE)
    assert "ENC abc" not in str(excinfo.value)


# -- through the device ----------------------------------------------------------------


def make_device(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cmdb: str = CMDB
) -> tuple[FortiGate, FakeHTTP]:
    monitors = {"root": ROOT, "CUST-A": CUST}

    def monitor(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=monitors[request.url.params["vdom"]])

    http = FakeHTTP(
        {
            ("POST", LOGIN_V2): httpx.Response(
                200,
                json={"status_message": "LOGIN_SUCCESS"},
                headers=[("Set-Cookie", "session_key_443_1a2b3c4d=s; path=/")],
            ),
            ("POST", LOGOUT): httpx.Response(200),
            ("GET", CMDB_SYSTEM_INTERFACE): httpx.Response(200, text=cmdb),
            ("GET", MONITOR_SYSTEM_INTERFACE): monitor,
            ("GET", CMDB_SYSTEM_VIRTUAL_SWITCH): httpx.Response(200, text=SWITCHES),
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


def test_get_interfaces_requests(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dev, http = make_device(monkeypatch, tmp_path)
    assert isinstance(dev, SupportsInterfaces)
    with dev:
        interfaces = dev.get_interfaces()
    assert len(interfaces) == 7
    assert http.sent == [
        ("POST", LOGIN_V2),
        ("GET", CMDB_SYSTEM_INTERFACE),
        ("GET", f"{MONITOR_SYSTEM_INTERFACE}?include_vlan=true&vdom=CUST-A"),
        ("GET", f"{MONITOR_SYSTEM_INTERFACE}?include_vlan=true&vdom=root"),
        ("POST", LOGOUT),
    ]


def test_get_interfaces_raw_is_masked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dev, _ = make_device(monkeypatch, tmp_path)
    with dev:
        raw = dev.get_interfaces_raw()
    assert list(raw) == [
        CMDB_SYSTEM_INTERFACE,
        monitor_interface_key("CUST-A"),
        monitor_interface_key("root"),
    ]
    assert raw[CMDB_SYSTEM_INTERFACE] == mask_secrets(CMDB)
    assert "c2VjcmV0" not in raw[CMDB_SYSTEM_INTERFACE]
    assert raw[monitor_interface_key("root")] == ROOT


# -- switch members (D63) -------------------------------------------------------------


def cmdb_with_switches() -> str:
    """The fixture plus hardware switch `lan` and software switch `soft`,
    which has the VLAN `cust-a-v100` as its member."""
    data = json.loads(cmdb_with("cust-a-v100", switch="soft"))
    base = next(r for r in data["results"] if r["name"] == "port2")
    data["results"] += [
        {**base, "name": "lan", "type": "hard-switch"},
        {**base, "name": "soft", "type": "switch", "vdom": "CUST-A"},
    ]
    return json.dumps(data)


def switches_with(ports: Any, **extra: Any) -> str:
    data = json.loads(SWITCHES)
    data["results"][0].update(port=ports, **extra)
    return json.dumps(data)


def test_members_name_their_hardware_or_software_switch() -> None:
    interfaces = by_name(parse_interfaces(cmdb_with_switches(), MONITORS, SWITCHES))
    assert {n: i.switch for n, i in interfaces.items() if i.switch} == {
        "port2": "lan",
        "port3": "lan",
        "cust-a-v100": "soft",
    }
    assert interfaces["lan"].type == "hard-switch"


def test_unlisted_switch_port_is_counted_not_named(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        parse_interfaces(CMDB, MONITORS, switches_with([{"name": "ghost-port"}]))
    assert "1 switch port(s) not in the interface configuration" in caplog.text
    assert "ghost-port" not in caplog.text


@pytest.mark.parametrize(
    ("cmdb", "switches", "match"),
    [
        (CMDB, switches_with({}), "'port' is not a list"),
        (CMDB, switches_with(["port2"]), "a port is not an object"),
        (CMDB, switches_with([{"alias": "x"}]), "'name' missing or empty"),
        (CMDB, json.dumps({**json.loads(SWITCHES), "results": {}}), "'results' is not a list"),
        (cmdb_with("port2", switch="soft"), SWITCHES, "is in two different switches"),
        (
            CMDB,
            json.dumps(
                {
                    **json.loads(SWITCHES),
                    "results": [
                        {"name": "lan", "port": [{"name": "port2"}]},
                        {"name": "lan2", "port": [{"name": "port2"}]},
                    ],
                }
            ),
            "in more than one switch",
        ),
    ],
)
def test_bad_switches(cmdb: str, switches: str, match: str) -> None:
    with pytest.raises(ParseError, match=match):
        parse_interfaces(cmdb, MONITORS, switches)


def test_switches_are_read_only_when_there_is_a_hardware_switch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Without one: test_get_interfaces_requests. One read, no vdom.
    dev, http = make_device(monkeypatch, tmp_path, cmdb_with_switches())
    with dev:
        interfaces = by_name(dev.get_interfaces())
    assert interfaces["port3"].switch == "lan"
    assert http.sent == [
        ("POST", LOGIN_V2),
        ("GET", CMDB_SYSTEM_INTERFACE),
        ("GET", CMDB_SYSTEM_VIRTUAL_SWITCH),
        ("GET", f"{MONITOR_SYSTEM_INTERFACE}?include_vlan=true&vdom=CUST-A"),
        ("GET", f"{MONITOR_SYSTEM_INTERFACE}?include_vlan=true&vdom=root"),
        ("POST", LOGOUT),
    ]
