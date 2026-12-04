import logging
import re
from pathlib import Path

import pytest

from netsdk.cisco.ios import CiscoIOS, IOSSSHTransport, IOSStackMember
from netsdk.cisco.ios.parsers import parse_stack_members
from netsdk.core import Credentials, NotSupportedError, ParseError, SupportsStackMembers
from netsdk.core.testing import FakeCLI, FakeConnection

FIXTURES = Path(__file__).parent / "fixtures"
STACK = FIXTURES / "stack"
SHOW_SWITCH = FIXTURES / "show_switch" / "ntc_templates"
GENIE_VERSION = FIXTURES / "show_version" / "genieparser"
NTC_VERSION = FIXTURES / "show_version" / "ntc_templates"

CREDS = Credentials(username="ro", password="pw")


def stack_version(master: int) -> str:
    return (STACK / f"show_version_3750_stack_master{master}.raw").read_text()


def stack_switch(master: int) -> str:
    # Hand-written classic IOS layout (12.2(55)SE), matching the stack samples.
    rows = {
        1: "1       {role} 0000.5e00.5301     15     4       Ready               ",
        2: "2       {role} 0000.5e00.5302     1      4       Ready               ",
    }
    lines = [
        "Switch/Stack Mac Address : 0000.5e00.5301",
        "                                           H/W   Current",
        "Switch#  Role   Mac Address     Priority Version  State ",
        "----------------------------------------------------------",
    ]
    for number, row in rows.items():
        mark, role = ("*", "Master") if number == master else (" ", "Member")
        lines.append(mark + row.format(role=role))
    return "\r\n".join(lines) + "\r\n"


def member(number: int, *, master: bool, priority: int) -> IOSStackMember:
    return IOSStackMember(
        number=number,
        model="WS-C3750-24TS-S",
        serial_number=f"CAT0000A00{number}",
        master=master,
        priority=priority,
        role="Master" if master else "Member",
        ready=True,
        state="Ready",
        mac_address=f"00:00:5e:00:53:0{number}",
    )


@pytest.mark.parametrize("master", [1, 2])
def test_3750_stack(master: int) -> None:
    # Master 2 is the case where printed order and switch numbers differ:
    # its serial is in the top block, switch 1's in a `Switch 01` section.
    # Priorities belong to the switch numbers, whoever is master.
    assert parse_stack_members(stack_version(master), stack_switch(master)) == [
        member(1, master=master == 1, priority=15),
        member(2, master=master == 2, priority=1),
    ]


def test_member_models_come_from_the_model_number_lines() -> None:
    # Every member, master included, is spelled like its `Model number` line
    # ("WS-C3750-24TS-S"), not like the switch table or the master's `cisco
    # ...` line that Facts reads ("WS-C3750-24TS").
    members = parse_stack_members(stack_version(1), stack_switch(1))
    assert {m.model for m in members} == {"WS-C3750-24TS-S"}


def test_standalone_switch_is_its_own_only_member() -> None:
    version = (GENIE_VERSION / "ios_golden_output_ios.txt").read_text()
    switch = (SHOW_SWITCH / "cisco_ios_show_switch_detail1.raw").read_text()
    assert parse_stack_members(version, switch) == [
        IOSStackMember(
            number=1,
            model="WS-C3750X-24P-L",
            serial_number="FDO2028F1WK",
            master=True,
            priority=1,
            role="Master",
            ready=True,
            state="Ready",
            mac_address="a0:e0:af:1d:bb:80",
        )
    ]


def test_provisioned_member_that_is_not_present_is_skipped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # `switch 2 provision ...` without a switch 2: `show switch` lists it,
    # `show version` has no model or serial for it.
    version = (GENIE_VERSION / "ios_golden_output_ios_1.txt").read_text()
    switch = (SHOW_SWITCH / "cisco_ios_show_switch_detail01.raw").read_text()
    with caplog.at_level(logging.INFO):
        members = parse_stack_members(version, switch)
    # Genie misses this release's wider switch table; the member is still read.
    assert [(m.number, m.model, m.serial_number, m.master) for m in members] == [
        (1, "WS-C3750X-24S-E", "FDO1633Q14S", True)
    ]
    assert "switch 2 (Unprovisioned)" in caplog.text


def test_member_that_is_not_ready() -> None:
    switch = stack_switch(1).replace(
        "0000.5e00.5302     1      4       Ready", "0000.5e00.5302     1      4       Progressing"
    )
    second = parse_stack_members(stack_version(1), switch)[1]
    assert (second.ready, second.state) == (False, "Progressing")


def test_member_missing_from_show_switch_is_a_parse_error() -> None:
    switch = (SHOW_SWITCH / "cisco_ios_show_switch_detail1.raw").read_text()  # switch 1 only
    with pytest.raises(ParseError, match="does not list switch 2"):
        parse_stack_members(stack_version(1), switch)


def test_show_version_without_switch_table_is_a_parse_error() -> None:
    router = (NTC_VERSION / "cisco_ios_show_version_01.raw").read_text()  # Cisco 1801
    with pytest.raises(ParseError):
        parse_stack_members(router, stack_switch(1))


@pytest.mark.parametrize("path", sorted(SHOW_SWITCH.glob("*.raw")), ids=lambda p: p.stem)
def test_upstream_show_switch_layouts(path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # Classic and IOS-XE layouts, with and without stack ports. Paired with a
    # standalone show version, each gives its switch 1 (the master in every
    # sample); its other rows are skipped as not present, one log line each.
    text = path.read_text()
    rows = re.findall(r"^[ *](\d+)\s+(Master|Active|Standby|Member)\s", text, re.MULTILINE)
    version = (GENIE_VERSION / "ios_golden_output_ios.txt").read_text()
    with caplog.at_level(logging.INFO):
        [first] = parse_stack_members(version, text)
    assert (first.number, first.master, first.role) == (1, True, rows[0][1])
    assert first.ready
    assert len(caplog.records) == len(rows) - 1


def test_all_upstream_show_switch_samples_are_covered() -> None:
    assert len(list(SHOW_SWITCH.glob("*.raw"))) == 6


# -- device ----------------------------------------------------------------


class FastIOSTransport(IOSSSHTransport):
    prompt_wait = 0.2
    exit_wait = 0.2
    poll_interval = 0.001


def make_device(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, conn: FakeConnection) -> CiscoIOS:
    monkeypatch.setattr(FastIOSTransport, "_connect", lambda self, log_file: conn)
    monkeypatch.setattr(CiscoIOS, "transport_class", FastIOSTransport)
    return CiscoIOS("sw1.example", CREDS, timeout=1.0, session_log_dir=tmp_path)


def test_get_stack_members_sends_show_switch_then_show_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    conn = FakeCLI(
        {"show switch": [stack_switch(2)], "show version": [stack_version(2)]}, hostname="stack1"
    ).connection()
    with make_device(monkeypatch, tmp_path, conn) as device:
        assert isinstance(device, SupportsStackMembers)
        members = device.get_stack_members()
    assert [(m.number, m.master) for m in members] == [(1, False), (2, True)]
    assert conn.writes == ["show switch\n", "show version\n", "exit\n"]


def test_device_without_show_switch_is_not_supported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    conn = FakeCLI({}, hostname="r1").connection()  # unknown command -> % Invalid input
    with (
        make_device(monkeypatch, tmp_path, conn) as device,
        pytest.raises(NotSupportedError) as excinfo,
    ):
        device.get_stack_members()
    assert excinfo.value.host == "sw1.example"
    assert conn.writes == ["show switch\n", "exit\n"]
