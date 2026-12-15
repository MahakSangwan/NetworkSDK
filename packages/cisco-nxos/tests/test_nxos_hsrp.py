import json
import logging
from pathlib import Path
from typing import Any

import pytest

from netsdk.cisco.nxos import CiscoNXOS, NXOSHSRPGroup, NXOSSSHTransport
from netsdk.cisco.nxos.commands import SHOW_HSRP_ALL
from netsdk.cisco.nxos.parsers import check_hsrp_redacted, parse_show_hsrp_all, redact_hsrp
from netsdk.core import Credentials, FHRPGroup, NotSupportedError, ParseError
from netsdk.core.parsing import parse_json
from netsdk.core.testing import FakeConnection

CREDS = Credentials(username="ro", password="pw")


def group_105(interface: str, number: int, vip: str, state: str = "Active") -> dict[str, Any]:
    """A row with the fields 10.5 and 9.3 print (live layout probe,
    2026-12-15); values invented."""
    return {
        "sh_if_index": interface,
        "sh_group_num": str(number),
        "sh_group_type": "v4",
        "sh_group_version": "v1",
        "sh_group_state": state,
        "sh_prio": "110",
        "sh_cfg_prio": "110",
        "sh_fwd_lower_threshold": "1",
        "sh_fwd_upper_threshold": "110",
        "sh_can_forward": "enabled",
        "sh_preempt": "enabled",
        "sh_cur_hello": "3",
        "sh_cur_hello_attr": "sec",
        "sh_cur_hold": "10",
        "sh_cur_hold_attr": "sec",
        "sh_active_hello": "2.288000 sec",
        "sh_vip": vip,
        "sh_vip_attr": "config",
        "sh_active_router_addr": "local",
        "sh_active_router_prio": "110",
        "sh_active_router_timer": "0.000000",
        "sh_standby_router_addr": "192.0.2.3",
        "sh_standby_router_prio": "100",
        "sh_authentication_type": "text",
        "sh_authentication_data": "cisco",
        "sh_vmac": "0000.0c07.ac0a",
        "sh_vmac_attr": "Default MAC",
        "sh_num_of_state_changes": "2",
        "sh_num_of_total_state_changes": "2",
        "sh_last_state_change": "1185110",
        "sh_last_total_state_change": "1185110",
        "sh_num_track_obj": "0",
        "sh_ip_redund_name": f"hsrp-{interface}-{number}",
        "sh_ip_redund_name_attr": "Default",
    }


def group_73(interface: str, number: int, vip: str | None, state: str) -> dict[str, Any]:
    """7.3(11)N1(1): integers, no active hello or timer, always a reason."""
    row = group_105(interface, number, vip or "", state)
    for key in ("sh_active_hello", "sh_active_router_timer"):
        del row[key]
    for key in (
        "sh_prio",
        "sh_cfg_prio",
        "sh_fwd_lower_threshold",
        "sh_fwd_upper_threshold",
        "sh_cur_hello",
        "sh_cur_hold",
        "sh_active_router_prio",
        "sh_standby_router_prio",
        "sh_num_of_state_changes",
        "sh_num_of_total_state_changes",
        "sh_last_state_change",
        "sh_last_total_state_change",
        "sh_num_track_obj",
        "sh_group_num",
    ):
        row[key] = int(row[key])
    row["sh_state_reason"] = "Interface Down" if state == "Initial" else "Disabled"
    if vip is None:
        for key in ("sh_vip", "sh_vip_attr"):
            del row[key]
    return row


def output(*groups: dict[str, Any]) -> str:
    return json.dumps({"TABLE_grp_detail": {"ROW_grp_detail": list(groups)}})


def parse(text: str) -> list[NXOSHSRPGroup]:
    # As the getter does: the parser only ever sees redacted output.
    return parse_show_hsrp_all(redact_hsrp(text))


def test_105_groups() -> None:
    standby = group_105("Vlan20", 20, "192.0.2.254", "Standby") | {
        "sh_prio": "100",
        "sh_cfg_prio": "100",
        "sh_preempt": "disabled",
    }
    groups = parse(output(group_105("Vlan10", 10, "192.0.2.1"), standby))
    assert groups[0] == NXOSHSRPGroup(
        interface="Vlan10",
        group_id=10,
        virtual_addresses=("192.0.2.1",),
        priority=110,
        preempt=True,
        active=True,
        version=1,
        state="Active",
        current_priority=110,
        hello_ms=3000,
        hold_ms=10000,
        authentication="text",
        virtual_address_origin="config",
        name="hsrp-Vlan10-10",
        name_origin="Default",
        virtual_mac="00:00:0c:07:ac:0a",
        virtual_mac_origin="Default MAC",
    )
    assert isinstance(groups[0], FHRPGroup)
    assert groups[0].protocol == "hsrp"
    assert (groups[1].active, groups[1].state, groups[1].priority, groups[1].preempt) == (
        False,
        "Standby",
        100,
        False,
    )


def test_73_integers_and_a_disabled_group_without_vip() -> None:
    groups = parse(
        output(
            group_73("Vlan10", 10, "192.0.2.1", "Initial"),
            group_73("Vlan30", 30, None, "Disabled"),
        )
    )
    assert [(g.group_id, g.state, g.state_reason, g.active) for g in groups] == [
        (10, "Initial", "Interface Down", False),
        (30, "Disabled", "Disabled", False),
    ]
    assert [g.virtual_addresses for g in groups] == [(groups[0].virtual_addresses[0],), ()]
    assert (groups[0].priority, groups[0].hello_ms, groups[0].hold_ms) == (110, 3000, 10000)
    assert groups[1].virtual_address_origin is None


def test_single_group_short_name_msec_timers_and_v2() -> None:
    row = group_105("Eth1/1", 1, "192.0.2.1") | {
        "sh_group_version": "v2",
        "sh_cur_hello": "250",
        "sh_cur_hello_attr": "msec",
        "sh_cur_hold": "750",
        "sh_cur_hold_attr": "msec",
    }
    data = json.dumps({"TABLE_grp_detail": {"ROW_grp_detail": row}})  # one row: an object
    [group] = parse(data)
    assert (group.interface, group.version, group.hello_ms, group.hold_ms) == (
        "Ethernet1/1",
        2,
        250,
        750,
    )


def test_no_groups_is_an_empty_list() -> None:
    assert parse_show_hsrp_all("") == []
    assert parse_show_hsrp_all("{}") == []


def test_unknown_fields_are_logged_by_name(caplog: pytest.LogCaptureFixture) -> None:
    row = group_105("Vlan10", 10, "192.0.2.1") | {"sh_vip_sec": "192.0.2.9"}
    with caplog.at_level(logging.WARNING):
        parse(output(row))
    assert "fields not read: sh_vip_sec" in caplog.text
    assert "192.0.2.9" not in caplog.text


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"sh_preempt": "maybe"}, "sh_preempt"),
        ({"sh_group_version": "v3"}, "sh_group_version"),
        ({"sh_cur_hello_attr": "min"}, "sh_cur_hello_attr"),
        ({"sh_cur_hello_attr": None}, "no unit"),
        ({"sh_cfg_prio": "high"}, "not a number"),
        ({"sh_cfg_prio": "300"}, "unexpected"),
        ({"sh_group_num": None}, "without an interface or number"),
        ({"sh_if_index": None}, "without an interface or number"),
    ],
)
def test_problems_are_parse_errors(changes: dict[str, Any], match: str) -> None:
    row = {
        k: v for k, v in (group_105("Vlan10", 10, "192.0.2.1") | changes).items() if v is not None
    }
    with pytest.raises(ParseError, match=match):
        parse_show_hsrp_all(redact_hsrp(output(row)))


def test_bad_virtual_ip_error_does_not_quote_it() -> None:
    row = group_105("Vlan10", 10, "10.9.8.7x")
    with pytest.raises(ParseError, match="not an address") as excinfo:
        parse_show_hsrp_all(redact_hsrp(output(row)))
    assert "10.9.8.7" not in str(excinfo.value)


# -- the authentication key ------------------------------------------------


def test_key_is_never_in_the_model() -> None:
    [group] = parse_show_hsrp_all(redact_hsrp(output(group_105("Vlan10", 10, "192.0.2.1"))))
    assert "cisco" not in group.model_dump_json()


def test_unredacted_key_is_a_parse_error() -> None:
    with pytest.raises(ParseError, match="not redacted"):
        parse_show_hsrp_all(output(group_105("Vlan10", 10, "192.0.2.1")))


def masked_keys(redacted: str, wrap_width: int | None = None) -> list[Any]:
    data = parse_json(SHOW_HSRP_ALL, redacted, wrap_width=wrap_width)
    return [r.get("sh_authentication_data") for r in data["TABLE_grp_detail"]["ROW_grp_detail"]]


@pytest.mark.parametrize(
    "key",
    ["cisco", 'se"cr\\et', "with spaces and , : { }", ""],
    ids=["plain", "escaped", "punctuation", "empty"],
)
def test_redaction_masks_every_key(key: str) -> None:
    rows = [
        group_105(f"Vlan{n}", n, f"192.0.2.{n}") | {"sh_authentication_data": key} for n in (1, 2)
    ]
    redacted = redact_hsrp(output(*rows))
    printed_length = len(json.dumps(key)) - 2  # escapes count as printed
    assert masked_keys(redacted) == ["*" * printed_length] * 2
    if key:
        assert json.dumps(key) not in redacted
    assert len(parse_show_hsrp_all(redacted)) == 2


def wrap(text: str, width: int) -> str:
    """One-line JSON hard-wrapped at the terminal width, as NX-OS prints it."""
    return "\n".join(text[i : i + width] for i in range(0, len(text), width)) + "\n"


@pytest.mark.parametrize("width", [80, 200, 255])
# Keys that occur nowhere else in the output.
@pytest.mark.parametrize("key", ["Zx9", "Q", "QQ-a-much-longer-authentication-key-QQ"])
def test_redaction_keeps_terminal_wraps_readable(width: int, key: str) -> None:
    # Live 2026-12-15: replacing keys with "<redacted>" changed the length of
    # their line, so the next wrap on it read as damage ("field name broken
    # across lines"). The mask keeps every line's length. Many rows, so wraps
    # fall inside key names, keys and other values.
    rows = [
        group_105(f"Vlan{n}", n, f"192.0.2.{n}") | {"sh_authentication_data": key * (n % 3 + 1)}
        for n in range(1, 25)
    ]
    printed = wrap(output(*rows), width)
    redacted = redact_hsrp(printed)
    assert [len(line) for line in redacted.split("\n")] == [
        len(line) for line in printed.split("\n")
    ]
    assert key not in redacted.replace("\n", "")
    groups = parse_show_hsrp_all(redacted, wrap_width=width)
    assert [g.interface for g in groups] == [f"Vlan{n}" for n in range(1, 25)]
    assert all(set(k) == {"*"} for k in masked_keys(redacted, width))


SECRET = 'Zq\\"x9'  # printed as Zq\\\"x9: an escaped quote inside the key


def test_redaction_finds_the_key_wherever_a_line_breaks() -> None:
    # A break at every position of the field: in the name, next to its
    # quotes, around the colon, in the value, right after the backslash.
    text = output(group_105("Vlan10", 10, "192.0.2.1") | {"sh_authentication_data": SECRET})
    start = text.index('"sh_authentication_data"')
    end = text.index('"', text.index(": ", start) + 3 + len(json.dumps(SECRET)) - 2) + 1
    for position in range(start, end + 1):
        broken = text[:position] + "\n" + text[position:]
        redacted = redact_hsrp(broken)
        assert len(redacted) == len(broken), position
        assert "Zq" not in redacted, position
        assert "x9" not in redacted, position


def test_every_terminal_width() -> None:
    rows = [
        group_105(f"Vlan{n}", n, f"192.0.2.{n}") | {"sh_authentication_data": SECRET * (n % 4)}
        for n in range(1, 13)
    ]
    text = output(*rows)
    for width in range(60, 256):
        redacted = redact_hsrp(wrap(text, width))
        assert "Zq" not in redacted, width
        check_hsrp_redacted(redacted, wrap_width=width)
        assert len(parse_show_hsrp_all(redacted, wrap_width=width)) == 12, width


def test_check_rejects_an_unmasked_key() -> None:
    text = output(group_105("Vlan10", 10, "192.0.2.1"))
    with pytest.raises(ParseError, match="not redacted"):
        check_hsrp_redacted(text)
    check_hsrp_redacted(redact_hsrp(text))
    check_hsrp_redacted("")


def test_redaction_leaves_everything_else_as_printed() -> None:
    text = output(group_105("Vlan10", 10, "192.0.2.1"))
    assert redact_hsrp(text).replace('"*****"', '"cisco"') == text


# -- device ----------------------------------------------------------------


class FastNXOSTransport(NXOSSSHTransport):
    prompt_wait = 0.2
    exit_wait = 0.2
    poll_interval = 0.001


def make_device(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, conn: FakeConnection) -> CiscoNXOS:
    monkeypatch.setattr(FastNXOSTransport, "_connect", lambda self, log_file: conn)
    monkeypatch.setattr(CiscoNXOS, "transport_class", FastNXOSTransport)
    return CiscoNXOS("sw1.example", CREDS, timeout=1.0, session_log_dir=tmp_path)


def switch(reply: str) -> FakeConnection:
    def responder(data: str) -> list[str]:
        command = data.rstrip("\n")
        if command == "exit":
            conn.remote_conn.closed = True
            return ["exit\r\n"]
        return [f"{command}\r\n", reply, "sw1# "]

    conn = FakeConnection(responder, ["sw1# "])
    return conn


def test_get_hsrp_groups_sends_only_show_hsrp_all_and_redacts_raw(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = "s3cr3t-key"
    row = group_105("Vlan10", 10, "192.0.2.1") | {"sh_authentication_data": secret}
    conn = switch(output(row) + "\r\n")
    with make_device(monkeypatch, tmp_path, conn) as device:
        [group] = device.get_hsrp_groups()
        raw = device.get_hsrp_groups_raw()
    assert (group.interface, group.group_id, group.active) == ("Vlan10", 10, True)
    assert list(raw) == [SHOW_HSRP_ALL]
    assert secret not in raw[SHOW_HSRP_ALL]
    assert f'"sh_authentication_data": "{"*" * len(secret)}"' in raw[SHOW_HSRP_ALL]
    assert conn.writes == [f"{SHOW_HSRP_ALL}\n", f"{SHOW_HSRP_ALL}\n", "exit\n"]


def test_hsrp_off_is_not_supported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    conn = switch("                 ^\r\n% Invalid command at '^' marker.\r\n")
    with (
        make_device(monkeypatch, tmp_path, conn) as device,
        pytest.raises(NotSupportedError, match="HSRP"),
    ):
        device.get_hsrp_groups()
