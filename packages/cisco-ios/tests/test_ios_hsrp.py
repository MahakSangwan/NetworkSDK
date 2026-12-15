import re
from ipaddress import ip_address
from pathlib import Path

import pytest

from netsdk.cisco.ios import CiscoIOS, IOSHSRPGroup, IOSHSRPTrack, IOSSSHTransport
from netsdk.cisco.ios.parsers import parse_show_standby_all, redact_hsrp
from netsdk.core import Credentials, NotSupportedError, ParseError
from netsdk.core.testing import FakeCLI, FakeConnection

FIXTURES = Path(__file__).parent / "fixtures" / "show_standby_all"
GENIE = FIXTURES / "genieparser"
NTC = FIXTURES / "ntc_templates"
SAMPLES = sorted([*GENIE.glob("*.txt"), *NTC.glob("*.raw")])

CREDS = Credentials(username="ro", password="pw")
COMMAND = "show standby all"
#: The text key in cisco_ios_show_standby1.raw.
SAMPLE_KEY = "fweq12as"


def device_output(path: Path) -> str:
    """A sample as a device session returns it: genieparser's captures have
    artifacts a session doesn't (see the fixture README)."""
    text = path.read_text()
    text = re.sub(r"^.*%UNICON-INFO.*\n|^show standby all\n|^\S+#$", "", text, flags=re.MULTILINE)
    # iosxe_golden_output: one line lost its indentation.
    return text.replace("\nState is Active", "\n  State is Active")


def parse(text: str) -> list[IOSHSRPGroup]:
    # As the getter does: the parser reads redacted output.
    return parse_show_standby_all(redact_hsrp(text))


def group(**fields: object) -> IOSHSRPGroup:
    defaults: dict[str, object] = {
        "version": 1,
        "state": "Active",
        "active": True,
        "preempt": True,
        "hello_ms": 3000,
        "hold_ms": 10000,
        "name_origin": "default",
        "virtual_mac_origin": "v1 default",
    }
    return IOSHSRPGroup.model_validate(defaults | fields)


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: f"{p.parent.name}/{p.stem}")
def test_every_sample_gives_one_group_per_header(path: Path) -> None:
    text = device_output(path)
    headers = re.findall(r"^(\S+) - Group (\d+)", text, re.MULTILINE)
    groups = parse(text)
    assert [(g.interface, str(g.group_id)) for g in groups] == headers
    for g in groups:
        assert g.protocol == "hsrp"
        assert g.active == (g.state == "Active")
        assert g.preempt is not None
        assert g.priority is not None
        assert g.hello_ms
        assert g.hold_ms


def test_all_upstream_samples_are_covered() -> None:
    assert len(SAMPLES) == 10


def test_tracking_preempt_delays_and_names() -> None:
    assert parse(device_output(NTC / "cisco_ios_show_standby3.raw")) == [
        group(
            interface="Vlan111",
            group_id=1,
            virtual_addresses=(ip_address("192.168.77.62"),),
            state="Standby",
            active=False,
            priority=255,
            current_priority=255,
            preempt_min_delay_s=180,
            tracks=(IOSHSRPTrack(kind="object", target="1", state="Up", decrement=60),),
            name="hsrp-Vl111-1",
            virtual_mac="00:00:0c:07:ac:01",
        ),
        group(
            interface="BDI10",
            group_id=1,
            virtual_addresses=(ip_address("203.57.147.1"),),
            priority=240,
            current_priority=240,
            preempt_min_delay_s=180,
            tracks=(IOSHSRPTrack(kind="object", target="1", state="Up"),),
            name="hsrp-BD10-1",
            virtual_mac="00:00:0c:07:ac:01",
        ),
        group(
            interface="Vlan703",
            group_id=4,
            virtual_addresses=(ip_address("172.23.40.9"),),
            priority=200,
            current_priority=200,
            preempt_min_delay_s=180,
            tracks=(IOSHSRPTrack(kind="interface", target="Dialer0", state="Up", decrement=10),),
            # The older `IP redundancy name is` line.
            name="hsrp-Vl703-4",
            virtual_mac="00:00:0c:07:ac:04",
        ),
        group(
            interface="GigabitEthernet0/1.2951",
            group_id=1,
            version=2,
            virtual_addresses=(ip_address("111.222.230.17"),),
            priority=255,
            current_priority=255,
            preempt_min_delay_s=180,
            preempt_reload_delay_s=300,
            # `Track object 1 (unknown)`: the object isn't configured.
            tracks=(IOSHSRPTrack(kind="object", target="1"),),
            name="hsrp-Gi0/1.2951-1",
            virtual_mac="00:00:0c:9f:f0:01",
            virtual_mac_origin="v2 default",
        ),
    ]


def test_secondary_virtual_ips_and_text_authentication() -> None:
    [vlan76] = parse(device_output(NTC / "cisco_ios_show_standby1.raw"))
    assert vlan76 == group(
        interface="Vlan76",
        group_id=76,
        virtual_addresses=tuple(
            ip_address(a)
            for a in [
                "128.88.163.190",
                "128.88.8.129",
                "128.88.8.190",
                "128.88.163.158",
                "192.168.73.94",
            ]
        ),
        state="Standby",
        active=False,
        priority=250,
        current_priority=250,
        authentication="text",
        preempt_min_delay_s=180,
        preempt_reload_delay_s=300,
        name="hsrp-Vl76-76",
        virtual_mac="00:00:0c:07:ac:4c",
    )


def test_version_2_all_preempt_delays_and_a_disabled_group() -> None:
    first, disabled, _ = parse(device_output(GENIE / "ios_golden_output.txt"))
    assert first == group(
        interface="GigabitEthernet1/0/1",
        group_id=0,
        version=2,
        virtual_addresses=(ip_address("192.168.1.254"),),
        priority=100,  # printed `(default 100)`
        current_priority=100,
        hello_ms=5000,
        hold_ms=20000,
        authentication="md5",
        preempt_min_delay_s=5,
        preempt_reload_delay_s=10,
        preempt_sync_delay_s=20,
        tracks=(IOSHSRPTrack(kind="object", target="1"),),
        name="hsrp-Gi1/0/1-0",
        virtual_mac="00:00:0c:ff:90:9f",
        virtual_mac_origin="v2 default",
    )
    assert disabled == group(
        interface="GigabitEthernet1/0/2",
        group_id=10,
        virtual_addresses=(),  # `Virtual IP address is unknown`
        state="Disabled",
        active=False,
        priority=110,
        current_priority=110,
        authentication="md5",
        name="hsrp-Gi1/0/2-10",
        virtual_mac="00:00:0c:ff:b3:11",
    )


def test_preemption_disabled() -> None:
    _, vlan700 = parse(device_output(NTC / "cisco_ios_show_standby2.raw"))
    assert (vlan700.preempt, vlan700.preempt_min_delay_s) == (False, None)


# -- what the released template gets wrong (D54) ----------------------------

LOWERED = """\
Vlan10 - Group 10
  State is Standby
    3 state changes, last state change 00:01:12
    Track object 1 state Down decrement 20
    Track object 2 state Up decrement 30
  Virtual IP address is 192.0.2.1
  Active virtual MAC address is 0000.0c07.ac0a (MAC Not In Use)
    Local virtual MAC address is 0000.0c07.ac0a (v1 default)
  Hello time 250 msec, hold time 750 msec
    Next hello sent in 0.120 secs
  Authentication MD5, key-chain "HSRP"
  Preemption enabled, delay reload 300 secs
  Active router is 192.0.2.3, priority 100 (expires in 0.512 sec)
  Standby router is local
  Priority 80 (configured 100)
  Group name is "core" (cfgd)
WHITESPACE
Vlan20 - Group 20 (version 2)
  State is Init (virtual IP in wrong subnet)
  Virtual IP address is 198.51.100.1
  Active virtual MAC address is unknown (MAC Not In Use)
    Local virtual MAC address is 0000.0c9f.f014 (v2 default)
  Hello time 3 sec, hold time 10 sec
  Preemption disabled
  Active router is unknown
  Standby router is unknown
  Priority 100 (default 100)
  Group name is "hsrp-Vl20-20" (default)
""".replace("WHITESPACE", "   ")  # a whitespace-only line


def test_lowered_priority_msec_timers_and_two_tracks() -> None:
    vlan10, vlan20 = parse(LOWERED)
    assert (vlan10.priority, vlan10.current_priority) == (100, 80)
    assert (vlan10.hello_ms, vlan10.hold_ms) == (250, 750)
    assert vlan10.tracks == (
        IOSHSRPTrack(kind="object", target="1", state="Down", decrement=20),
        IOSHSRPTrack(kind="object", target="2", state="Up", decrement=30),
    )
    assert (vlan10.preempt_min_delay_s, vlan10.preempt_reload_delay_s) == (None, 300)
    assert (vlan10.name, vlan10.name_origin) == ("core", "cfgd")
    assert (vlan20.state, vlan20.state_reason) == ("Init", "virtual IP in wrong subnet")
    assert not vlan20.active


def test_released_template_still_misreads_priority_and_tracks() -> None:
    # Why the corrected copy exists. When this fails, a released ntc-templates
    # has the fix: delete the copy (D54).
    from ntc_templates.parse import parse_output

    text = LOWERED.replace("   \n", "")  # it rejects whitespace-only lines
    vlan10 = parse_output(platform="cisco_ios", command="show standby", data=text)[0]
    assert vlan10["priority"] == "80"
    assert vlan10["track_item"] == "2"


# -- errors ------------------------------------------------------------------


def test_no_hsrp_gives_no_groups() -> None:
    assert parse_show_standby_all("") == []
    assert parse_show_standby_all("\n") == []


def test_unknown_line_is_a_parse_error() -> None:
    text = LOWERED.replace("  Preemption disabled", "  Preemption disabled, something new")
    with pytest.raises(ParseError, match="show standby all"):
        parse(text)


def test_unknown_preemption_word_is_a_parse_error() -> None:
    text = LOWERED.replace("  Preemption disabled", "  Preemption pending")
    with pytest.raises(ParseError, match="Vlan20 group 20 preemption is 'pending'"):
        parse(text)


def test_virtual_ip_that_is_not_an_address_is_a_parse_error() -> None:
    text = LOWERED.replace("is 198.51.100.1", "is 198.51.100.300")
    with pytest.raises(ParseError, match="not an address") as excinfo:
        parse(text)
    assert "198.51.100.300" not in str(excinfo.value)


# -- the authentication key is never handed out -------------------------------


@pytest.mark.parametrize(
    ("line", "masked"),
    [
        ('  Authentication text, string "fweq12as"', "  Authentication text, string **********"),
        (
            '  Authentication MD5, key-string "s3 cr\\"t"',
            "  Authentication MD5, key-string " + "*" * len('"s3 cr\\"t"'),
        ),
        (
            '  Authentication MD5, key-chain "HSRP-KEYS"',
            "  Authentication MD5, key-chain ***********",
        ),
        ("  Authentication MD5, key-string", "  Authentication MD5, key-string"),
        # Older releases print the text key without `string`.
        ('  Authentication text "cisco"', "  Authentication text *******"),
        ('  Authentication text, string "k"   \r', "  Authentication text, string ***   \r"),
    ],
)
def test_redaction_masks_every_character_after_the_key_word(line: str, masked: str) -> None:
    before = "Vlan1 - Group 1\n  State is Active\n"
    after = "  Preemption enabled\n"
    assert redact_hsrp(before + line + "\n" + after) == before + masked + "\n" + after


def test_redaction_keeps_the_length_and_the_type() -> None:
    text = device_output(NTC / "cisco_ios_show_standby1.raw")
    redacted = redact_hsrp(text)
    assert SAMPLE_KEY in text
    assert SAMPLE_KEY not in redacted
    assert len(redacted) == len(text)
    assert [line for line in text.splitlines() if "Authentication" not in line] == [
        line for line in redacted.splitlines() if "Authentication" not in line
    ]
    assert parse_show_standby_all(redacted)[0].authentication == "text"


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: f"{p.parent.name}/{p.stem}")
def test_no_sample_keeps_anything_after_the_key_word(path: Path) -> None:
    for line in redact_hsrp(device_output(path)).splitlines():
        match = re.match(
            r"\s*Authentication\s+\w+(?:, (?:key-chain|key-string|string))?\s*(.*)", line
        )
        if match:
            assert set(match.group(1)) <= {"*"}, line


# -- device ----------------------------------------------------------------


class FastIOSTransport(IOSSSHTransport):
    prompt_wait = 0.2
    exit_wait = 0.2
    poll_interval = 0.001


def make_device(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, conn: FakeConnection) -> CiscoIOS:
    monkeypatch.setattr(FastIOSTransport, "_connect", lambda self, log_file: conn)
    monkeypatch.setattr(CiscoIOS, "transport_class", FastIOSTransport)
    return CiscoIOS("r1.example", CREDS, timeout=1.0, session_log_dir=tmp_path)


def test_get_hsrp_groups_sends_show_standby_all(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    text = device_output(NTC / "cisco_ios_show_standby1.raw").replace("\n", "\r\n")
    conn = FakeCLI({COMMAND: [text]}, hostname="r1").connection()
    with make_device(monkeypatch, tmp_path, conn) as device:
        [vlan76] = device.get_hsrp_groups()
        raw = device.get_hsrp_groups_raw()
    assert vlan76.interface == "Vlan76"
    assert list(raw) == [COMMAND]
    assert SAMPLE_KEY not in raw[COMMAND]
    assert "  Authentication text, string **********" in raw[COMMAND]
    assert conn.writes == [f"{COMMAND}\n", f"{COMMAND}\n", "exit\n"]


def test_no_groups_configured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    conn = FakeCLI({COMMAND: [""]}, hostname="r1").connection()
    with make_device(monkeypatch, tmp_path, conn) as device:
        assert device.get_hsrp_groups() == []


def test_device_without_show_standby_is_not_supported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    conn = FakeCLI({}, hostname="sw1").connection()  # unknown command -> % Invalid input
    with (
        make_device(monkeypatch, tmp_path, conn) as device,
        pytest.raises(NotSupportedError) as excinfo,
    ):
        device.get_hsrp_groups()
    assert excinfo.value.host == "r1.example"
    assert conn.writes == [f"{COMMAND}\n", "exit\n"]
