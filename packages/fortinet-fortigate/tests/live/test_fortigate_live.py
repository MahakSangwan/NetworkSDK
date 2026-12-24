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
    test_get_interfaces:
      GET  /api/v2/cmdb/system/interface
      GET  /api/v2/monitor/system/interface?include_vlan=true&vdom=<each VDOM
           that has interfaces>
    test_get_ip_addresses:
      GET  /api/v2/cmdb/system/interface
      GET  /api/v2/monitor/system/interface?include_vlan=true&vdom=<each VDOM
           with a DHCP/PPPoE interface>
      then get_interfaces_raw() (as test_get_interfaces) to check the monitor
      mask is a prefix length against static addresses
    test_get_aggregates:
      GET  /api/v2/cmdb/system/interface
      GET  /api/v2/monitor/system/interface?include_vlan=true&vdom=<each VDOM
           with an aggregate or redundant interface>
      then get_interfaces() (as test_get_interfaces) to check derived state
      against the VLANs on each aggregate
    test_get_vdoms:
      GET  /api/v2/cmdb/system/vdom
      GET  /api/v2/cmdb/system/interface   (every interface's VDOM is listed)
    test_vrrp_probe:
      GET  /api/v2/cmdb/system/interface   (the VRRP groups inside each record)
    test_get_neighbors:
      GET  /api/v2/cmdb/system/vdom
      GET  /api/v2/monitor/network/lldp/neighbors?vdom=<each VDOM>
      GET  /api/v2/cmdb/system/interface   (local ports are configured ones)
    test_lldp_503_probe (why some VMs answer 503; compare two firewalls):
      GET  /api/v2/monitor/system/status
      GET  /api/v2/monitor/system/ha-peer
      GET  /api/v2/cmdb/system/interface
      GET  /api/v2/cmdb/system/settings?vdom=<each VDOM with interfaces>
      GET  /api/v2/monitor/network/lldp/neighbors?vdom=<same>, twice, 10 s apart
    test_gaps_probe (HA management IPs and switch members, for 0.2.1):
      GET  /api/v2/monitor/system/ha-peer
      GET  /api/v2/cmdb/system/interface
    test_virtual_switch_probe (hardware switch members, for 0.2.1):
      GET  /api/v2/cmdb/system/interface
      GET  /api/v2/cmdb/system/virtual-switch
      GET  /api/v2/cmdb/system/virtual-switch?vdom=<each VDOM with interfaces>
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
import re
import socket
import sys
import time
from collections import Counter
from collections.abc import Iterator
from ipaddress import IPv4Address, IPv4Interface
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from netsdk.core import CommandError, Credentials, NetSDKError, NotSupportedError
from netsdk.core.transports.rest import Verify
from netsdk.fortinet.fortigate import AuthMode, FortiGate
from netsdk.fortinet.fortigate.endpoints import (
    CMDB_SYSTEM_INTERFACE,
    CMDB_SYSTEM_SETTINGS,
    CMDB_SYSTEM_VDOM,
    CMDB_SYSTEM_VIRTUAL_SWITCH,
    MONITOR_NETWORK_LLDP_NEIGHBORS,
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


def _require(ok: bool, message: str) -> None:
    """Fail with `message` only. A plain assert would let pytest print the
    objects compared (names, serials, addresses) into pasted output."""
    if not ok:
        pytest.fail(message, pytrace=False)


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
    if not isinstance(data, dict):
        pytest.fail(f"response is a JSON {type(data).__name__}, not an object", pytrace=False)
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
    if not isinstance(vdom_rows, list):
        pytest.fail(f"VDOM results: {_results_shape(vdoms_env)}", pytrace=False)
    vdoms = [row.get("name") for row in vdom_rows if isinstance(row, dict)]
    print(f"3. VDOMs: {len(vdoms)}, all named: {all(isinstance(v, str) and v for v in vdoms)}")
    print(f"   'root' among them: {'root' in vdoms}")

    ifaces_env = _envelope(dev.api_get(CMDB_SYSTEM_INTERFACE))
    iface_rows = ifaces_env.get("results")
    if not isinstance(iface_rows, list):
        pytest.fail(f"interface results: {_results_shape(ifaces_env)}", pytrace=False)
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
    _require(facts.vendor == "Fortinet", "vendor is not Fortinet")
    _require(facts.model == f"{facts.model_name}-{facts.model_number}", "model is not name-number")
    _require(facts.virtual is not None, "VM signals disagree: see the warning")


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
    _require(len(local) == 1, f"{len(local)} members are this unit, expected 1")
    _require(local[0].serial_number == facts.serial_number, "local serial differs from facts")
    _require(local[0].hostname == facts.hostname, "local hostname differs from facts")
    for vcluster in {m.vcluster_id for m in members}:
        primaries = [m for m in members if m.vcluster_id == vcluster and m.primary]
        _require(len(primaries) == 1, f"virtual cluster {vcluster}: {len(primaries)} primaries")


@needs_device
def test_get_interfaces(shared: FortiGate) -> None:
    # Counts and config words only: no names, MACs, descriptions or VDOM names.
    interfaces = shared.get_interfaces()
    vdoms = {i.vdom for i in interfaces}
    print(f"\ninterfaces: {len(interfaces)} in {len(vdoms)} VDOM(s)")
    by_type: dict[str, list[Any]] = {}
    for iface in interfaces:
        by_type.setdefault(str(iface.type), []).append(iface)
    for kind, group in sorted(by_type.items()):
        oper = Counter(str(i.oper_up) for i in group)
        speeds = sorted({i.speed for i in group if i.speed is not None})
        print(
            f"  {kind}: {len(group)}; enabled {sum(i.enabled for i in group)}; "
            f"oper_up {dict(sorted(oper.items()))}; "
            f"mac {sum(i.mac_address is not None for i in group)}; "
            f"duplex {dict(sorted(Counter(str(i.duplex) for i in group).items()))}; "
            f"speeds kbit/s {speeds[:8]}"
        )
    vlans = [i for i in interfaces if i.type == "vlan"]
    names = {i.name for i in interfaces}
    complete = sum(i.vlan_id is not None and i.parent is not None for i in vlans)
    known_parent = sum(i.parent in names for i in vlans)
    print(
        f"  vlans with id and parent: {complete}/{len(vlans)}; "
        f"parent configured: {known_parent}/{len(vlans)}"
    )
    # Monitor speed unit: an up link with a forced speed must report that speed.
    # Only fixed settings ("10000full"); "auto" and capped "5000auto" negotiate.
    forced = [
        i
        for i in interfaces
        if i.oper_up and re.fullmatch(r"\d+(full|half)", i.configured_speed or "")
    ]
    pairs = Counter(f"{i.configured_speed}->{i.speed}" for i in forced)
    print(f"  up links with a forced speed (configured->reported): {dict(sorted(pairs.items()))}")
    for i in forced:
        expected = int(str(i.configured_speed)[:-4]) * 1000
        _require(i.speed == expected, f"forced {i.configured_speed} reports {i.speed} kbit/s")

    raw = shared.get_interfaces_raw()
    cmdb_rows = _envelope(raw[CMDB_SYSTEM_INTERFACE])["results"]
    secrets = Counter(
        "masked" if v and set(v) == {"*"} else "empty" if v == "" else "OTHER"
        for row in cmdb_rows
        for k, v in row.items()
        if isinstance(v, str) and any(w in k.lower() for w in ("password", "secret", "psk"))
    )
    print(f"  raw secret fields: {dict(sorted(secrets.items()))}; monitor reads: {len(raw) - 1}")
    _require("OTHER" not in secrets, f"{secrets['OTHER']} secret field(s) not masked")
    _require(len(raw) - 1 == len(vdoms), f"{len(raw) - 1} monitor reads for {len(vdoms)} VDOMs")


@needs_device
def test_get_ip_addresses(shared: FortiGate) -> None:
    # Counts, prefix lengths and VRF numbers only: no addresses or names.
    records = shared.get_ip_addresses()
    management = [r for r in records if r.ha_management]
    primaries = [r for r in records if not r.secondary and not r.ha_management]
    print(
        f"\nIP addresses: {len(records)} ({len(primaries)} primary, "
        f"{sum(r.secondary for r in records)} secondary, "
        f"{len(management)} HA management) on "
        f"{len({r.interface for r in records})} interfaces in "
        f"{len({r.vdom for r in records})} VDOM(s)"
    )
    print(f"  by mode: {dict(sorted(Counter(str(r.mode) for r in records).items()))}")
    print(f"  VRFs: {dict(sorted(Counter(str(r.vrf) for r in records).items()))}")
    prefixes = Counter(r.address.network.prefixlen for r in records)
    print(f"  prefix lengths: {dict(sorted(prefixes.items()))}")
    _require(all(r.address.version == 4 for r in records), "a non-IPv4 address")
    for r in primaries:
        count = sum(1 for p in primaries if p.interface == r.interface)
        _require(count == 1, f"an interface has {count} primary addresses")

    # The monitor mask must be a prefix length: compare static primaries.
    raw = shared.get_interfaces_raw()
    monitor: dict[str, dict[str, Any]] = {}
    for key, text in raw.items():
        if key != CMDB_SYSTEM_INTERFACE:
            monitor.update(_envelope(text)["results"])
    configured = sum(
        _address_kind(row.get("management-ip")) == "address and netmask"
        for row in _envelope(raw[CMDB_SYSTEM_INTERFACE])["results"]
    )
    print(f"  HA management addresses reported/configured: {len(management)}/{configured}")
    _require(len(management) == configured, f"{configured - len(management)} not reported")
    # Which record is the address this unit was reached on? (No DNS query is
    # needed when NETSDK_FGT_HOST is an address.)
    try:
        reached = {info[4][0] for info in socket.getaddrinfo(HOST, PORT, socket.AF_INET)}
    except OSError:
        reached = set()
    hits = Counter(
        "HA management" if r.ha_management else "secondary" if r.secondary else "normal"
        for r in records
        if str(r.address.ip) in reached
    )
    print(f"  the address this session connected to is: {dict(hits) or 'not on any interface'}")
    static = [r for r in primaries if r.mode == "static" and r.interface in monitor]
    same = sum(
        f"{monitor[r.interface].get('ip')}/{monitor[r.interface].get('mask')}" == str(r.address)
        for r in static
    )
    print(f"  static primaries matching the monitor ip/mask: {same}/{len(static)}")
    _require(same == len(static), f"{len(static) - same} static primaries differ from the monitor")
    dynamic = [
        row
        for row in _envelope(raw[CMDB_SYSTEM_INTERFACE])["results"]
        if row.get("mode") in ("dhcp", "pppoe")
    ]
    with_lease = {r.interface for r in records if r.mode in ("dhcp", "pppoe")}
    print(f"  DHCP/PPPoE interfaces: {len(dynamic)}, with an address: {len(with_lease)}")


@needs_device
def test_get_aggregates(shared: FortiGate) -> None:
    # Counts and config words only: no names.
    aggregates = shared.get_aggregates()
    print(f"\naggregates: {len(aggregates)} in {len({a.vdom for a in aggregates})} VDOM(s)")
    print(f"  by type: {dict(sorted(Counter(a.type for a in aggregates).items()))}")
    modes = Counter(f"{a.lacp_mode}->{a.protocol}" for a in aggregates)
    print(f"  lacp-mode->protocol: {dict(sorted(modes.items()))}")
    print(f"  min-links: {dict(sorted(Counter(a.min_links for a in aggregates).items()))}")
    print(f"  members each: {dict(sorted(Counter(len(a.members) for a in aggregates).items()))}")
    links = Counter(str(m.link_up) for a in aggregates for m in a.members)
    print(f"  member link_up: {dict(sorted(links.items()))}")
    print(
        f"  oper_up (derived): {dict(sorted(Counter(str(a.oper_up) for a in aggregates).items()))}"
    )

    interfaces = {i.name: i for i in shared.get_interfaces()}
    members = [m.interface for a in aggregates for m in a.members]
    known = sum(m in interfaces for m in members)
    print(f"  members that are configured interfaces: {known}/{len(members)}")
    _require(known == len(members), f"{len(members) - known} members aren't configured interfaces")
    # A VLAN with link up on an aggregate means the aggregate is up.
    state = {a.name: a.oper_up for a in aggregates}
    vlans = [i for i in interfaces.values() if i.type == "vlan" and i.parent in state]
    up_on_down = [i for i in vlans if i.oper_up and not state[str(i.parent)]]
    print(
        f"  VLANs on aggregates: {len(vlans)}, up: {sum(bool(i.oper_up) for i in vlans)}, "
        f"up on an aggregate derived down: {len(up_on_down)}"
    )
    _require(not up_on_down, f"{len(up_on_down)} VLANs up on aggregates derived down")


@needs_device
def test_get_vdoms(shared: FortiGate) -> None:
    # Field names, types and counts only: no VDOM names.
    vdoms = shared.get_vdoms()
    rows = _envelope(shared.get_vdoms_raw()[CMDB_SYSTEM_VDOM])["results"]
    print(f"\nVDOMs: {len(vdoms)}, 'root' among them: {'root' in {v.name for v in vdoms}}")
    print(f"  record keys: {', '.join(sorted({k for r in rows for k in r}))}")
    print(f"  vdom_type: {dict(sorted(Counter(str(v.vdom_type) for v in vdoms).items()))}")
    print(f"  vcluster_id: {dict(sorted(Counter(str(v.vcluster_id) for v in vdoms).items()))}")
    same_short = sum(v.short_name == v.name for v in vdoms)
    print(f"  short name equals name: {same_short}/{len(vdoms)}")
    _require(len({v.name for v in vdoms}) == len(vdoms), "VDOM names are not unique")
    names = {v.name for v in vdoms}
    rows_if = _envelope(shared.api_get(CMDB_SYSTEM_INTERFACE))["results"]
    listed = sum(r.get("vdom") in names for r in rows_if)
    print(f"  interfaces in a listed VDOM: {listed}/{len(rows_if)}")
    _require(listed == len(rows_if), f"{len(rows_if) - listed} interfaces in no listed VDOM")


def _shape(value: Any) -> str:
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


#: VRRP group fields whose values are config words, safe to print.
_VRRP_WORDS = ("version", "status", "preempt", "accept-mode", "ignore-default-route")


@needs_device
def test_vrrp_probe(shared: FortiGate) -> None:
    # Key names, JSON types, counts and config words: no addresses or names.
    rows = _envelope(shared.api_get(CMDB_SYSTEM_INTERFACE))["results"]
    with_vrrp = [r for r in rows if r.get("vrrp")]
    groups = [g for r in with_vrrp for g in r["vrrp"] if isinstance(g, dict)]
    print(
        f"\nVRRP probe: {len(rows)} interfaces, 'vrrp' field types "
        f"{dict(sorted(Counter(_shape(r.get('vrrp')) for r in rows).items()))}"
    )
    print(f"  interfaces with VRRP: {len(with_vrrp)}, groups: {len(groups)}")
    types = Counter(str(r.get("type")) for r in with_vrrp)
    print(f"  by interface type: {dict(sorted(types.items()))}")
    vmac = Counter(str(r.get("vrrp-virtual-mac")) for r in with_vrrp)
    print(f"  vrrp-virtual-mac: {dict(sorted(vmac.items()))}")
    v6 = [r for r in rows if isinstance(r.get("ipv6"), dict) and r["ipv6"].get("vrrp6")]
    print(f"  interfaces with IPv6 VRRP (ipv6.vrrp6): {len(v6)}")
    keys = sorted({k for g in groups for k in g})
    for key in keys:
        values = [g[key] for g in groups if key in g]
        shown = ", ".join(sorted({_shape(v) for v in values}))
        if key in _VRRP_WORDS:
            shown += f" values {dict(sorted(Counter(str(v) for v in values).items()))}"
        if isinstance(values[0], list) and values[0] and isinstance(values[0][0], dict):
            shown += f" (item keys: {', '.join(sorted(values[0][0]))})"
        print(f"    {key}: {shown} [{len(values)}/{len(groups)}]")
    ids = Counter(g.get("vrid") for g in groups)
    print(f"  vrid reused on several interfaces: {sum(1 for n in ids.values() if n > 1)}")


@needs_device
def test_get_neighbors(shared: FortiGate) -> None:
    # Counts only: no names, ports, chassis IDs, addresses or VDOM names.
    try:
        neighbors = shared.get_neighbors()
    except NotSupportedError as exc:
        print(f"\nLLDP neighbors: NotSupportedError: {exc.message}")
        pytest.skip("this FortiGate doesn't serve LLDP data (HTTP 503)")
    vdoms = [v.name for v in shared.get_vdoms()] if neighbors else []
    per_vdom = Counter(n.vdom for n in neighbors)
    print(f"\nLLDP neighbors: {len(neighbors)}")
    print(
        "  per VDOM, by position: "
        + ", ".join(f"#{vdoms.index(v) + 1}={c}" for v, c in sorted(per_vdom.items()))
    )
    for field in (
        "local_interface",
        "remote_name",
        "remote_port",
        "remote_port_description",
        "remote_chassis_id",
        "remote_description",
    ):
        filled = sum(getattr(n, field) is not None for n in neighbors)
        print(f"  {field} set: {filled}/{len(neighbors)}")
    versions = Counter(f"ipv{a.version}" for n in neighbors for a in n.management_addresses)
    print(f"  management addresses: {dict(sorted(versions.items()))}")
    rows = _envelope(shared.api_get(CMDB_SYSTEM_INTERFACE))["results"]
    names = {r.get("name") for r in rows}
    known = sum(n.local_interface in names for n in neighbors)
    print(f"  local ports that are configured interfaces: {known}/{len(neighbors)}")
    _require(known == len(neighbors), f"{len(neighbors) - known} local ports not configured")


def _lldp_answer(dev: FortiGate, vdom: str) -> str:
    """One neighbor read as text: count, or the error without any values."""
    started = time.monotonic()
    try:
        data = _envelope(dev.api_get(MONITOR_NETWORK_LLDP_NEIGHBORS, vdom=vdom))
        answer = f"OK, results: {_results_shape(data)}"
    except CommandError as exc:
        try:
            body = json.loads(exc.output or "")
        except ValueError:
            body = None
        detail = "body is not a JSON object"
        if isinstance(body, dict):
            detail = f"error={body.get('error')} keys: {', '.join(sorted(body))}"
        answer = f"{exc.message.rsplit(': ', 1)[-1]}, {detail}"
    except NetSDKError as exc:
        answer = type(exc).__name__
    return f"{answer} ({time.monotonic() - started:.2f} s)"


@needs_device
def test_lldp_503_probe(shared: FortiGate) -> None:
    # Reports, never fails: config words, counts and error codes only.
    facts = shared.get_facts()
    members = shared.get_ha_members()
    role = "standalone"
    if members:
        role = "primary" if any(m.local and m.primary for m in members) else "secondary"
    print(
        f"\nLLDP 503 probe: {facts.model} {facts.os_version} build {facts.build}, "
        f"virtual={facts.virtual}, HA: {role}"
    )
    rows = _envelope(shared.api_get(CMDB_SYSTEM_INTERFACE))["results"]
    for field in ("lldp-reception", "lldp-transmission", "device-identification", "role"):
        print(f"  {field}: {dict(sorted(Counter(str(r.get(field)) for r in rows).items()))}")
    vdoms = sorted({r["vdom"] for r in rows if isinstance(r.get("vdom"), str)})
    for i, vdom in enumerate(vdoms):
        settings = _envelope(shared.api_get(CMDB_SYSTEM_SETTINGS, vdom=vdom)).get("results")
        words = settings if isinstance(settings, dict) else {}
        print(
            f"  VDOM #{i + 1} settings: lldp-reception={words.get('lldp-reception')} "
            f"lldp-transmission={words.get('lldp-transmission')} opmode={words.get('opmode')}"
        )
    for attempt in (1, 2):
        if attempt == 2:
            time.sleep(10)
        for i, vdom in enumerate(vdoms):
            print(f"  VDOM #{i + 1} read {attempt}: {_lldp_answer(shared, vdom)}")


def _address_kind(value: Any) -> str:
    """How an address field is written, never the address itself."""
    if not isinstance(value, str):
        return _shape(value)
    parts = value.split()
    try:
        if len(parts) == 2:
            zero = IPv4Interface("/".join(parts)).ip == IPv4Address("0.0.0.0")
            return "0.0.0.0 0.0.0.0" if zero else "address and netmask"
        if len(parts) == 1:
            IPv4Interface(value)
            return "address/prefix" if "/" in value else "address only"
    except ValueError:
        pass
    return "other" if value else "empty string"


@needs_device
def test_gaps_probe(shared: FortiGate) -> None:
    # Reports, never fails: counts, config words and field formats only.
    members = shared.get_ha_members()
    role = "standalone"
    if members:
        role = "primary" if any(m.local and m.primary for m in members) else "secondary"
    rows = _envelope(shared.api_get(CMDB_SYSTEM_INTERFACE))["results"]
    print(f"\ngaps probe: {len(rows)} interfaces, HA: {role}")

    kinds = Counter(_address_kind(r.get("management-ip")) for r in rows)
    print(f"  management-ip: {dict(sorted(kinds.items()))}")
    used = [r for r in rows if _address_kind(r.get("management-ip")).startswith("address")]
    for i, row in enumerate(used):
        own, extra = row.get("ip"), str(row["management-ip"])
        relation = "interface has no own address"
        if _address_kind(own) == "address and netmask":
            own_net = IPv4Interface("/".join(str(own).split())).network
            inside = IPv4Interface("/".join(extra.split())).ip in own_net
            relation = "inside" if inside else "outside"
            relation += " the interface's own subnet"
        print(
            f"    #{i + 1}: type={row.get('type')} mode={row.get('mode')} "
            f"dedicated-to={row.get('dedicated-to')} secondary-IP={row.get('secondary-IP')}: "
            f"{relation}"
        )
    dedicated = Counter(str(r.get("dedicated-to")) for r in rows)
    print(f"  dedicated-to: {dict(sorted(dedicated.items()))}")

    # Hardware and software switches, and whether their record lists members.
    print(f"  types: {dict(sorted(Counter(str(r.get('type')) for r in rows).items()))}")
    for kind in ("hard-switch", "switch", "vap-switch"):
        found = [r for r in rows if r.get("type") == kind]
        shapes = Counter(_shape(r.get("member")) for r in found)
        print(f"  {kind}: {len(found)}, 'member' field: {dict(sorted(shapes.items()))}")
    # `switch` ("Contained in switch") would name a port's switch right here.
    by_name = {r.get("name"): r for r in rows}
    held = [r for r in rows if r.get("switch")]
    print(f"  'switch' field: on {sum('switch' in r for r in rows)} interfaces, set on {len(held)}")
    print(f"    value formats: {dict(sorted(Counter(_shape(r['switch']) for r in held).items()))}")
    pairs = Counter(
        f"{r.get('type')} in {by_name[r['switch']].get('type')}"
        if isinstance(r["switch"], str) and r["switch"] in by_name
        else f"{r.get('type')} in an unlisted switch"
        for r in held
    )
    print(f"    member type in switch type: {dict(sorted(pairs.items()))}")


def _ports(switch: dict[str, Any]) -> list[dict[str, Any]]:
    ports = switch.get("port")
    return [p for p in ports if isinstance(p, dict)] if isinstance(ports, list) else []


@needs_device
def test_virtual_switch_probe(shared: FortiGate) -> None:
    # Reports, never fails: counts, field names, JSON types, interface types.
    rows = _envelope(shared.api_get(CMDB_SYSTEM_INTERFACE))["results"]
    kinds = {r.get("name"): r.get("type") for r in rows}
    vdoms = sorted({r["vdom"] for r in rows if isinstance(r.get("vdom"), str)})
    hard = sum(kind == "hard-switch" for kind in kinds.values())
    print(f"\nvirtual-switch probe: {len(rows)} interfaces, {hard} of type hard-switch")
    seen: dict[str, dict[str, Any]] = {}
    for i, vdom in enumerate([None, *vdoms]):
        label = "no vdom" if vdom is None else f"VDOM #{i}"
        try:
            data = _envelope(shared.api_get(CMDB_SYSTEM_VIRTUAL_SWITCH, vdom=vdom))
        except NetSDKError as exc:
            print(f"  {label}: {type(exc).__name__}: {exc.message}")
            continue
        results = data.get("results")
        found = [s for s in (results if isinstance(results, list) else []) if isinstance(s, dict)]
        new = sum(str(s.get("name")) not in seen for s in found)
        print(f"  {label}: results: {_results_shape(data)}, not seen before: {new}")
        for switch in found:
            seen.setdefault(str(switch.get("name")), switch)
    for i, (name, switch) in enumerate(sorted(seen.items())):
        print(f"  switch #{i + 1}: interface type of the same name: {kinds.get(name)}")
        for key in sorted(switch):
            print(f"    {key}: {_shape(switch[key])}")
        ports = _ports(switch)
        print(f"    port item keys: {', '.join(sorted({k for p in ports for k in p}))}")
        types = Counter(str(kinds.get(p.get("name"), "not listed")) for p in ports)
        print(f"    port interface types: {dict(sorted(types.items()))}")
    named = Counter(str(p.get("name")) for s in seen.values() for p in _ports(s))
    print(f"  ports in more than one switch: {sum(n > 1 for n in named.values())}")
