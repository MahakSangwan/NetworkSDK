"""Live tests against a real FortiGate (D55). Run manually: `pytest -m live -s`.

The account used today can WRITE. The SDK can only send the requests
agreed for these tests. All tests share one session; in order:

    POST /api/v2/authentication            login (v2), or /logincheck when
                                           NETSDK_FGT_AUTH=legacy
    test_probe:
      GET  /api/v2/monitor/system/status   key names, version, build
      GET  /api/v2/cmdb/system/vdom        VDOM count
      GET  /api/v2/cmdb/system/interface   interface count, field names
      GET  /api/v2/cmdb/system/settings?vdom=<each VDOM>
      GET  /api/v2/cmdb/system/settings    no vdom: which VDOM is the default
    test_get_facts:
      GET  /api/v2/monitor/system/status
    test_ha_peer_probe:
      GET  /api/v2/monitor/system/status   (facts, to compare against)
      GET  /api/v2/monitor/system/ha-peer  shape, key names and types, booleans
    POST /logout

There is no failed-login test: admin lockout is strict. Each request is
printed before it is sent. Printed output has no hostnames, serials,
addresses or VDOM names: it gets pasted back for review. Configuration
comes from environment variables:

    NETSDK_FGT_HOST         FortiGate to probe (required)
    NETSDK_FGT_PORT         HTTPS port (default 443)
    NETSDK_USERNAME         account (required)
    NETSDK_PASSWORD         password (required)
    NETSDK_FGT_VERIFY       1 (default): verify the certificate; 0: don't;
                            anything else: path to a CA bundle
    NETSDK_FGT_AUTH         auto (default), v2 or legacy
    NETSDK_FGT_ACCEPT_DISCLAIMERS
                            1 (default): accept a pre/post-login disclaimer
                            in the login request; 0: don't (a FortiGate with
                            one then refuses with LOGIN_ACCEPT_..._DISCLAIMER)
    NETSDK_SESSION_LOG_DIR  where session logs go (default "session_logs")
"""

import json
import logging
import os
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from netsdk.core import Credentials, NetSDKError
from netsdk.core.transports.rest import Verify
from netsdk.fortinet.fortigate import AuthMode, FortiGate
from netsdk.fortinet.fortigate.endpoints import (
    CMDB_SYSTEM_INTERFACE,
    CMDB_SYSTEM_SETTINGS,
    CMDB_SYSTEM_VDOM,
    MONITOR_SYSTEM_HA_PEER,
    MONITOR_SYSTEM_STATUS,
)

pytestmark = pytest.mark.live


def _env(name: str) -> str | None:
    return os.environ.get(name) or None


HOST = _env("NETSDK_FGT_HOST")
PORT = int(_env("NETSDK_FGT_PORT") or 443)
USERNAME = _env("NETSDK_USERNAME")
PASSWORD = _env("NETSDK_PASSWORD")
VERIFY_SETTING = _env("NETSDK_FGT_VERIFY") or "1"
AUTH = _env("NETSDK_FGT_AUTH") or "auto"
ACCEPT_DISCLAIMERS = _env("NETSDK_FGT_ACCEPT_DISCLAIMERS") != "0"
LOG_DIR = Path(_env("NETSDK_SESSION_LOG_DIR") or "session_logs")

needs_device = pytest.mark.skipif(
    not (HOST and USERNAME and PASSWORD),
    reason="set NETSDK_FGT_HOST, NETSDK_USERNAME and NETSDK_PASSWORD",
)


def _verify() -> Verify:
    if VERIFY_SETTING == "1":
        return True
    if VERIFY_SETTING == "0":
        return False
    return VERIFY_SETTING


class _HostHidden(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        text = f"  [{record.levelname}] {record.getMessage()}"
        return text.replace(HOST, "<host>") if HOST else text


def _envelope(body: str) -> dict[str, Any]:
    data = json.loads(body)
    assert isinstance(data, dict), f"response is a JSON {type(data).__name__}, not an object"
    return data


def _results_shape(envelope: dict[str, Any]) -> str:
    results = envelope.get("results")
    if isinstance(results, list):
        return f"list of {len(results)}"
    if isinstance(results, dict):
        return "object"
    return type(results).__name__


@pytest.fixture(scope="module")
def shared() -> Iterator[FortiGate]:
    assert HOST
    assert USERNAME
    assert PASSWORD
    if AUTH not in ("auto", "v2", "legacy"):
        pytest.fail("NETSDK_FGT_AUTH must be auto, v2 or legacy")
    auth: AuthMode = AUTH  # type: ignore[assignment]
    creds = Credentials(username=USERNAME, password=SecretStr(PASSWORD))

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_HostHidden())
    netsdk_log = logging.getLogger("netsdk")
    old_level = netsdk_log.level
    netsdk_log.addHandler(handler)
    netsdk_log.setLevel(logging.INFO)
    print(
        f"\nverify={VERIFY_SETTING!r} auth={AUTH!r} accept_disclaimers={ACCEPT_DISCLAIMERS}; "
        "each request is logged before it is sent:"
    )
    try:
        dev = FortiGate(
            HOST,
            creds,
            port=PORT,
            timeout=60.0,
            session_log_dir=LOG_DIR,
            verify=_verify(),
            auth=auth,
            accept_disclaimers=ACCEPT_DISCLAIMERS,
        )
        with dev:
            print(f"logged in with: {dev.auth_method}")
            yield dev
            print("\nlogging out:")
        assert dev.session_log is not None
        print(f"session log: {LOG_DIR}/{dev.session_log.name.replace(HOST, '<host>')}")
    finally:
        netsdk_log.removeHandler(handler)
        netsdk_log.setLevel(old_level)


@needs_device
def test_probe(shared: FortiGate) -> None:
    dev = shared
    status = _envelope(dev.api_get(MONITOR_SYSTEM_STATUS))
    print(f"2. status envelope keys: {', '.join(sorted(status))}")
    print(f"   status results: {_results_shape(status)}")
    if isinstance(status.get("results"), dict):
        print(f"   status results keys: {', '.join(sorted(status['results']))}")
    print(f"   version: {status.get('version')}, build: {status.get('build')}")

    vdoms_env = _envelope(dev.api_get(CMDB_SYSTEM_VDOM))
    vdom_rows = vdoms_env.get("results")
    assert isinstance(vdom_rows, list), f"VDOM results: {_results_shape(vdoms_env)}"
    vdoms = [row.get("name") for row in vdom_rows if isinstance(row, dict)]
    print(f"3. VDOMs: {len(vdoms)}, all named: {all(isinstance(v, str) and v for v in vdoms)}")
    print(f"   'root' among them: {'root' in vdoms}")

    ifaces_env = _envelope(dev.api_get(CMDB_SYSTEM_INTERFACE))
    iface_rows = ifaces_env.get("results")
    assert isinstance(iface_rows, list), f"interface results: {_results_shape(ifaces_env)}"
    print(f"4. interfaces: {len(iface_rows)}")
    if iface_rows:
        print(
            f"   first record's fields ({len(iface_rows[0])}): {', '.join(sorted(iface_rows[0]))}"
        )
    per_vdom = Counter(row.get("vdom") for row in iface_rows)
    print(
        "   interfaces per VDOM, by VDOM position: "
        + ", ".join(f"#{i + 1}={per_vdom.get(name, 0)}" for i, name in enumerate(vdoms))
        + f"; not in a listed VDOM: {sum(n for v, n in per_vdom.items() if v not in vdoms)}"
    )

    print("5. settings per VDOM, by position:")
    for i, name in enumerate(vdoms):
        try:
            settings = _envelope(dev.api_get(CMDB_SYSTEM_SETTINGS, vdom=name))
        except NetSDKError as exc:
            print(f"   #{i + 1}: {type(exc).__name__}: {exc.message}")
            continue
        print(
            f"   #{i + 1}: status={settings.get('status')} http_status="
            f"{settings.get('http_status')} vdom matches: {settings.get('vdom') == name} "
            f"results: {_results_shape(settings)}"
        )

    default = _envelope(dev.api_get(CMDB_SYSTEM_SETTINGS))
    reported = default.get("vdom")
    print(
        f"6. settings without vdom: status={default.get('status')}, "
        f"reported VDOM is root: {reported == 'root'}, is VDOM #"
        f"{vdoms.index(reported) + 1 if reported in vdoms else '-'}"
    )


@needs_device
def test_get_facts(shared: FortiGate) -> None:
    facts = shared.get_facts()
    shown = facts.model_dump(exclude={"hostname", "serial_number"})
    # The first 4 characters are the model family (e.g. FGVM on VMs), not identifying.
    print(f"\nhostname: set\nserial_number: set, prefix {facts.serial_number[:4]!r}")
    print("\n".join(f"{name}: {value}" for name, value in shown.items()))
    assert facts.vendor == "Fortinet"
    assert facts.model == f"{facts.model_name}-{facts.model_number}"
    assert facts.virtual is not None, "VM signals disagree: see the warning"


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int | float):
        return "number"
    if isinstance(value, str):
        return "string" if value else "empty string"
    if isinstance(value, list):
        return f"list of {len(value)}"
    return "object"


@needs_device
def test_ha_peer_probe(shared: FortiGate) -> None:
    # Shapes only: key names, JSON types, booleans; never strings or numbers.
    facts = shared.get_facts()
    print("\nHA peer probe:")
    try:
        data = _envelope(shared.api_get(MONITOR_SYSTEM_HA_PEER))
    except NetSDKError as exc:
        print(f"  {type(exc).__name__}: {exc.message}")
        return
    print(f"  envelope keys: {', '.join(sorted(data))}")
    print(f"  status={data.get('status')} http_status={data.get('http_status')}")
    results = data.get("results")
    print(f"  results: {_results_shape(data)}")
    members = results if isinstance(results, list) else [results] if results else []
    for i, member in enumerate(members):
        if not isinstance(member, dict):
            print(f"  #{i + 1}: {_json_type(member)}")
            continue
        print(f"  #{i + 1}: {len(member)} keys")
        for key in sorted(member):
            value = member[key]
            shown = str(value).lower() if isinstance(value, bool) else _json_type(value)
            if isinstance(value, dict | list):
                inner = value if isinstance(value, dict) else (value[0] if value else {})
                if isinstance(inner, dict) and inner:
                    shown += f" (keys: {', '.join(sorted(inner))})"
            print(f"      {key}: {shown}")
        same_serial = [k for k, v in member.items() if v == facts.serial_number]
        same_host = [k for k, v in member.items() if v == facts.hostname]
        print(
            f"      equals facts serial in: {same_serial or '-'}; "
            f"equals facts hostname in: {same_host or '-'}"
        )
