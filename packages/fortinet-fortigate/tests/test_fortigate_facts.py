import copy
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from netsdk.core import Credentials, ParseError, SupportsFacts
from netsdk.core.testing import FakeHTTP
from netsdk.fortinet.fortigate import FortiGate, FortiGateFacts, FortiGateRESTTransport
from netsdk.fortinet.fortigate.endpoints import LOGIN_V2, LOGOUT, MONITOR_SYSTEM_STATUS
from netsdk.fortinet.fortigate.parsers import parse_system_status

#: Key layout from live 7.6.8 and 7.6.9 (2026-12-21); values are made up.
STATUS = json.loads(
    (Path(__file__).parent / "fixtures" / "monitor_system_status_7.6.8.json").read_text()
)
COOKIES = [
    ("Set-Cookie", "session_key_443_1a2b3c4d=s; path=/"),
    ("Set-Cookie", "ccsrf_token_443_1a2b3c4d=c; path=/"),
]


def status_with(**changes: Any) -> str:
    data = copy.deepcopy(STATUS)
    for key, value in changes.items():
        target = data["results"] if key.startswith("r_") else data
        name = key.removeprefix("r_")
        if value is None:
            target.pop(name, None)
        else:
            target[name] = value
    return json.dumps(data)


def test_facts_from_system_status() -> None:
    facts = parse_system_status(json.dumps(STATUS))
    assert facts == FortiGateFacts(
        hostname="FW-TEST-01",
        vendor="Fortinet",
        model="FortiGate-100F",
        serial_number="FG100FTK00000000",
        os_version="v7.6.8",
        uptime=None,
        build=3744,
        model_code="FGT100F",
        model_name="FortiGate",
        model_number="100F",
        virtual=False,
    )


#: Live layouts 2026-12-21 (values other than the model fields made up).
@pytest.mark.parametrize(
    ("serial", "code", "number", "virtual"),
    [
        ("FGVMAZ0000000000", "FGVMAZ", "VM64-AZURE", True),
        ("FG10E00000000000", "FG10E0", "1100E", False),
        ("FG121G0000000000", "FG121G", "121G", False),
        ("FGVM020000000000", None, "VM64", True),
        ("FW60F00000000000", "FWF60F", "60F", False),
    ],
)
def test_virtual(serial: str, code: str | None, number: str, virtual: bool) -> None:
    facts = parse_system_status(status_with(serial=serial, r_model=code, r_model_number=number))
    assert facts.virtual is virtual
    assert facts.model == f"FortiGate-{number}"


@pytest.mark.parametrize(
    ("serial", "code", "number"),
    [
        ("FGVMAZ0000000000", "FGVMAZ", "100F"),
        ("FG100F0000000000", "FGVMAZ", "VM64-AZURE"),
        ("FG100F0000000000", None, "VM64"),
    ],
)
def test_disagreeing_vm_signals_are_none_and_logged(
    caplog: pytest.LogCaptureFixture, serial: str, code: str | None, number: str
) -> None:
    with caplog.at_level(logging.WARNING):
        facts = parse_system_status(status_with(serial=serial, r_model=code, r_model_number=number))
    assert facts.virtual is None
    assert "disagree" in caplog.text
    assert serial not in caplog.text


def test_build_as_digit_string() -> None:
    assert parse_system_status(status_with(build="3752")).build == 3752


@pytest.mark.parametrize("build", ["abc", -1, True, 3.5])
def test_odd_build_is_logged_and_none(caplog: pytest.LogCaptureFixture, build: object) -> None:
    with caplog.at_level(logging.WARNING):
        assert parse_system_status(status_with(build=build)).build is None
    assert "'build' is not a build number" in caplog.text


def test_missing_build_and_model_code_are_none() -> None:
    facts = parse_system_status(status_with(build=None, r_model=None))
    assert facts.build is None
    assert facts.model_code is None


@pytest.mark.parametrize(
    ("change", "key"),
    [
        ({"r_hostname": None}, "hostname"),
        ({"r_hostname": "  "}, "hostname"),
        ({"serial": None}, "serial"),
        ({"version": None}, "version"),
        ({"r_model_name": None}, "model_name"),
        ({"r_model_number": 100}, "model_number"),
    ],
)
def test_missing_required_value_names_the_key_not_values(change: dict[str, Any], key: str) -> None:
    with pytest.raises(ParseError, match=f"'{key}' missing or empty") as excinfo:
        parse_system_status(status_with(**change))
    for secret in ("FW-TEST-01", "FG100FTK00000000"):
        assert secret not in str(excinfo.value)


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("<html>", "not JSON"),
        ("[]", "JSON list, not an object"),
        (status_with(status="error"), "status is 'error'"),
        (status_with(results=[1]), "'results' is not an object"),
    ],
)
def test_bad_envelope(text: str, match: str) -> None:
    with pytest.raises(ParseError, match=match):
        parse_system_status(text)


# -- through the device ---------------------------------------------------------------


def make_device(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: str
) -> tuple[FortiGate, FakeHTTP]:
    http = FakeHTTP(
        {
            ("POST", LOGIN_V2): httpx.Response(
                200, json={"status_message": "LOGIN_SUCCESS"}, headers=COOKIES
            ),
            ("POST", LOGOUT): httpx.Response(200),
            ("GET", MONITOR_SYSTEM_STATUS): httpx.Response(200, text=body),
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


def test_get_facts_sends_one_get(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    body = json.dumps(STATUS)
    dev, http = make_device(monkeypatch, tmp_path, body)
    assert isinstance(dev, SupportsFacts)
    with dev:
        facts = dev.get_facts()
        raw = dev.get_facts_raw()
    assert facts.model == "FortiGate-100F"
    assert raw == {MONITOR_SYSTEM_STATUS: body}
    assert http.sent == [
        ("POST", LOGIN_V2),
        ("GET", MONITOR_SYSTEM_STATUS),
        ("GET", MONITOR_SYSTEM_STATUS),
        ("POST", LOGOUT),
    ]


def test_parse_error_names_the_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dev, _ = make_device(monkeypatch, tmp_path, status_with(serial=None))
    with dev, pytest.raises(ParseError) as excinfo:
        dev.get_facts()
    assert excinfo.value.host == "fw1.example"
