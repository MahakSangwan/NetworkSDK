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
    test_get_ha_members:
      GET  /api/v2/monitor/system/status   (facts, to compare against)
      GET  /api/v2/monitor/system/ha-peer
    test_interface_probe:
      GET  /api/v2/cmdb/system/vdom
      GET  /api/v2/cmdb/system/interface
      GET  /api/v2/monitor/system/interface?vdom=<each VDOM>
      GET  /api/v2/monitor/system/interface?vdom=<each VDOM>&include_vlan=true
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
    MONITOR_SYSTEM_INTERFACE,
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


@needs_device
def test_get_ha_members(shared: FortiGate) -> None:
    # Hostnames and serials stay hidden; local, primary, priority and
    # virtual cluster are printed.
    facts = shared.get_facts()
    members = shared.get_ha_members()
    print(f"\nHA members: {len(members)}" + (" (standalone)" if not members else ""))
    for i, m in enumerate(members):
        print(
            f"  #{i + 1}: local={m.local} primary={m.primary} priority={m.priority} "
            f"vcluster={m.vcluster_id}"
        )
    if not members:
        return
    local = [m for m in members if m.local]
    assert len(local) == 1, "exactly one member should be this unit"
    assert local[0].serial_number == facts.serial_number
    assert local[0].hostname == facts.hostname
    for vcluster in {m.vcluster_id for m in members}:
        primaries = [m for m in members if m.vcluster_id == vcluster and m.primary]
        assert len(primaries) == 1, f"virtual cluster {vcluster}: {len(primaries)} primaries"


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


#: cmdb interface fields whose values are config words, safe to print.
_CMDB_WORDS = ("type", "status", "speed", "mode", "role")
#: monitor interface fields whose values are printed if they're short words.
_MONITOR_WORDS = ("link", "duplex", "status", "type")
_SECRET_FIELDS = ("password", "eap-password", "pptp-password")


def _secret_kind(value: Any) -> str:
    if value is None:
        return "absent"
    if not isinstance(value, str):
        return _json_type(value)
    if not value:
        return "empty"
    if value.startswith("ENC"):
        return "ENC..."
    if set(value) == {"*"}:
        return "asterisks"
    return "other"


def _monitor_entries(results: Any) -> list[dict[str, Any]]:
    if isinstance(results, dict):
        return [v for v in results.values() if isinstance(v, dict)]
    if isinstance(results, list):
        return [v for v in results if isinstance(v, dict)]
    return []


def _print_monitor(label: str, data: dict[str, Any], cmdb_names: set[str]) -> None:
    results = data.get("results")
    entries = _monitor_entries(results)
    keyed = isinstance(results, dict)
    names: set[Any] = (
        set(results) if isinstance(results, dict) else {e.get("name") for e in entries}
    )
    print(
        f"    {label}: status={data.get('status')} results: {_results_shape(data)}"
        f"{' keyed by name' if keyed else ''}, entries: {len(entries)}, "
        f"names in cmdb: {len(names & cmdb_names)}/{len(names)}"
    )
    if not entries:
        return
    keys = sorted({k for e in entries for k in e})
    print(f"      keys ({len(keys)}):")
    for key in keys:
        values = [e[key] for e in entries if key in e]
        types = sorted({_json_type(v) for v in values})
        shown = ", ".join(types)
        bools = [v for v in values if isinstance(v, bool)]
        if bools:
            shown += f" (true {bools.count(True)}, false {bools.count(False)})"
        if key in _MONITOR_WORDS:
            words = sorted(
                {str(v) for v in values if isinstance(v, str | int) and len(str(v)) <= 12}
            )
            shown += f" values: {words[:12]}"
        print(f"        {key}: {shown} [{len(values)}/{len(entries)}]")


@needs_device
def test_interface_probe(shared: FortiGate) -> None:
    # Counts, key names, JSON types and config words only: no interface
    # names, addresses, MACs, descriptions or VDOM names.
    vdom_rows = _envelope(shared.api_get(CMDB_SYSTEM_VDOM)).get("results")
    assert isinstance(vdom_rows, list)
    vdoms = [row["name"] for row in vdom_rows if isinstance(row, dict) and row.get("name")]
    cmdb = _envelope(shared.api_get(CMDB_SYSTEM_INTERFACE)).get("results")
    assert isinstance(cmdb, list)
    rows = [r for r in cmdb if isinstance(r, dict)]
    cmdb_names = {r["name"] for r in rows if isinstance(r.get("name"), str)}
    print(f"\ninterface probe: {len(vdoms)} VDOM(s), {len(rows)} cmdb interfaces")
    for field in _CMDB_WORDS:
        counts = Counter(str(r.get(field)) for r in rows)
        print(f"  cmdb {field}: {dict(sorted(counts.items()))}")
    for field in _SECRET_FIELDS:
        counts = Counter(_secret_kind(r.get(field)) for r in rows)
        print(f"  cmdb {field}: {dict(sorted(counts.items()))}")
    for i, vdom in enumerate(vdoms):
        in_vdom = sum(1 for r in rows if r.get("vdom") == vdom)
        print(f"  VDOM #{i + 1} ({in_vdom} cmdb interfaces):")
        for label, params in (("monitor", None), ("monitor+vlan", {"include_vlan": "true"})):
            try:
                body = shared.api_get(MONITOR_SYSTEM_INTERFACE, vdom=vdom, params=params)
            except NetSDKError as exc:
                print(f"    {label}: {type(exc).__name__}: {exc.message}")
                continue
            _print_monitor(label, _envelope(body), cmdb_names)
