import copy
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from netsdk.core import Credentials, ParseError
from netsdk.core.testing import FakeHTTP
from netsdk.fortinet.fortigate import FortiGate, FortiGateHAMember, FortiGateRESTTransport
from netsdk.fortinet.fortigate.endpoints import LOGIN_V2, LOGOUT, MONITOR_SYSTEM_HA_PEER
from netsdk.fortinet.fortigate.parsers import parse_ha_peer

#: Layouts from live 7.6.8/7.6.9 HA pairs and a standalone box (2026-12-21);
#: values are made up.
FIXTURES = Path(__file__).parent / "fixtures"
ON_PRIMARY = (FIXTURES / "ha_peer_on_primary_7.6.json").read_text()
ON_SECONDARY = (FIXTURES / "ha_peer_on_secondary_7.6.json").read_text()
STANDALONE = (FIXTURES / "ha_peer_standalone_7.6.json").read_text()

A = FortiGateHAMember(
    serial_number="FGVMAZ0000000001",
    hostname="FW-HA-A",
    priority=200,
    vcluster_id=0,
    primary=True,
    local=True,
)
B = FortiGateHAMember(
    serial_number="FGVMAZ0000000002",
    hostname="FW-HA-B",
    priority=100,
    vcluster_id=0,
    primary=False,
    local=False,
)


def changed(text: str, member: int, **changes: Any) -> str:
    data = json.loads(text)
    row = data["results"][member]
    for key, value in changes.items():
        if value is None:
            row.pop(key, None)
        else:
            row[key] = value
    return json.dumps(data)


def test_connected_to_the_primary() -> None:
    assert parse_ha_peer(ON_PRIMARY) == [A, B]


def test_connected_to_the_secondary() -> None:
    assert parse_ha_peer(ON_SECONDARY) == [
        B.model_copy(update={"local": True}),
        A.model_copy(update={"local": False}),
    ]


def test_standalone_is_empty() -> None:
    assert parse_ha_peer(STANDALONE) == []


def test_master_alone_marks_the_primary(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        members = parse_ha_peer(changed(ON_PRIMARY, 0, primary=None))
    assert members[0].primary is True
    assert caplog.text == ""


def test_primary_wins_over_master(caplog: pytest.LogCaptureFixture) -> None:
    text = changed(changed(ON_PRIMARY, 0, master=False), 1, primary=None)
    with caplog.at_level(logging.WARNING):
        members = parse_ha_peer(text)
    assert [m.primary for m in members] == [True, False]
    assert "'primary' and 'master' disagree" in caplog.text


def test_unknown_member_field_is_named_not_valued(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        parse_ha_peer(changed(ON_PRIMARY, 1, sync_status="secret-value"))
    assert "unknown member field 'sync_status'" in caplog.text
    assert "secret-value" not in caplog.text


@pytest.mark.parametrize(
    ("text", "warning"),
    [
        (changed(ON_PRIMARY, 0, primary=None, master=None), "has 0 primary units"),
        (changed(ON_PRIMARY, 1, primary=True), "has 2 primary units"),
    ],
)
def test_primary_count_is_a_warning_not_an_error(
    caplog: pytest.LogCaptureFixture, text: str, warning: str
) -> None:
    with caplog.at_level(logging.WARNING):
        assert len(parse_ha_peer(text)) == 2
    assert warning in caplog.text


def test_primary_is_counted_per_virtual_cluster(caplog: pytest.LogCaptureFixture) -> None:
    data = json.loads(ON_PRIMARY)
    second = copy.deepcopy(data["results"])
    for row in second:
        row["vcluster_id"] = 1
    data["results"] += second
    with caplog.at_level(logging.WARNING):
        members = parse_ha_peer(json.dumps(data))
    assert len(members) == 4
    assert caplog.text == ""


def test_no_local_member_is_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    data = json.loads(ON_PRIMARY)
    data["serial"] = "FG100FTK99999999"
    with caplog.at_level(logging.WARNING):
        members = parse_ha_peer(json.dumps(data))
    assert not any(m.local for m in members)
    assert "no member is the unit this session reached" in caplog.text
    assert "FG100FTK99999999" not in caplog.text


@pytest.mark.parametrize("priority", ["200", 2.5, True])
def test_odd_priority_is_none(caplog: pytest.LogCaptureFixture, priority: object) -> None:
    with caplog.at_level(logging.WARNING):
        assert parse_ha_peer(changed(ON_PRIMARY, 0, priority=priority))[0].priority is None
    assert "'priority' is not an integer" in caplog.text


@pytest.mark.parametrize(
    ("text", "match"),
    [
        (changed(ON_PRIMARY, 1, serial_no=None), "'serial_no' missing or empty"),
        (changed(ON_PRIMARY, 1, hostname=""), "'hostname' missing or empty"),
        (changed(ON_PRIMARY, 0, primary="yes"), "'primary' is not true/false"),
        (json.dumps({**json.loads(ON_PRIMARY), "results": {}}), "'results' is not a list"),
        (json.dumps({**json.loads(ON_PRIMARY), "results": [1]}), "a member is not an object"),
        (json.dumps({**json.loads(ON_PRIMARY), "serial": None}), "'serial' missing or empty"),
        (json.dumps({**json.loads(ON_PRIMARY), "status": "error"}), "status is 'error'"),
    ],
)
def test_bad_responses(text: str, match: str) -> None:
    with pytest.raises(ParseError, match=match) as excinfo:
        parse_ha_peer(text)
    for value in ("FGVMAZ", "FW-HA-"):
        assert value not in str(excinfo.value)


def test_get_ha_members_sends_one_get(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    http = FakeHTTP(
        {
            ("POST", LOGIN_V2): httpx.Response(
                200,
                json={"status_message": "LOGIN_SUCCESS"},
                headers=[("Set-Cookie", "session_key_443_1a2b3c4d=s; path=/")],
            ),
            ("POST", LOGOUT): httpx.Response(200),
            ("GET", MONITOR_SYSTEM_HA_PEER): httpx.Response(200, text=ON_SECONDARY),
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
        members = dev.get_ha_members()
        raw = dev.get_ha_members_raw()
    assert [m.local for m in members] == [True, False]
    assert raw == {MONITOR_SYSTEM_HA_PEER: ON_SECONDARY}
    assert http.sent == [
        ("POST", LOGIN_V2),
        ("GET", MONITOR_SYSTEM_HA_PEER),
        ("GET", MONITOR_SYSTEM_HA_PEER),
        ("POST", LOGOUT),
    ]
