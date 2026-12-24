"""Map FortiOS REST API responses into models.

Responses are JSON, read with the standard library: no Genie or
ntc-templates (as D38 for NX-OS). Error messages name endpoints and keys,
never values.
"""

import json
import logging
import re
from collections.abc import Mapping
from ipaddress import IPv4Address, IPv4Interface, IPv6Address, ip_address
from typing import Any

from netsdk.core import ParseError
from netsdk.core.formats import Duplex
from netsdk.fortinet.fortigate.endpoints import (
    CMDB_SYSTEM_INTERFACE,
    CMDB_SYSTEM_VDOM,
    CMDB_SYSTEM_VIRTUAL_SWITCH,
    MONITOR_NETWORK_LLDP_NEIGHBORS,
    MONITOR_SYSTEM_HA_PEER,
    MONITOR_SYSTEM_INTERFACE,
    MONITOR_SYSTEM_STATUS,
)
from netsdk.fortinet.fortigate.models import (
    FortiGateAggregate,
    FortiGateAggregateMember,
    FortiGateFacts,
    FortiGateHAMember,
    FortiGateInterface,
    FortiGateIPAddress,
    FortiGateNeighbor,
    FortiGateVDOM,
)

log = logging.getLogger(__name__)


def envelope(text: str, path: str) -> dict[str, Any]:
    """The response object, checked: JSON object with `status` `success`."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ParseError(f"{path}: response is not JSON") from exc
    if not isinstance(data, dict):
        raise ParseError(f"{path}: response is a JSON {type(data).__name__}, not an object")
    if data.get("status") != "success":
        raise ParseError(f"{path}: status is {data.get('status')!r}, not 'success'")
    return data


def results_object(data: dict[str, Any], path: str) -> dict[str, Any]:
    results = data.get("results")
    if not isinstance(results, dict):
        raise ParseError(f"{path}: 'results' is not an object")
    return results


def required_text(data: dict[str, Any], key: str, path: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ParseError(f"{path}: '{key}' missing or empty")
    return value


def optional_text(data: dict[str, Any], key: str) -> str | None:
    value = data.get(key)
    return value if isinstance(value, str) and value.strip() else None


def is_virtual(serial: str, model_code: str | None, model_number: str) -> bool | None:
    """FortiGate-VM or hardware, from how FortiOS names VMs.

    True only when every signal says VM, False only when none does; a
    missing model code is no signal. Disagreement is logged (no values)
    and None.
    """
    signals = [serial.upper().startswith("FGVM"), model_number.upper().startswith("VM")]
    if model_code is not None:
        signals.append(model_code.upper().startswith("FGVM"))
    if all(signals):
        return True
    if not any(signals):
        return False
    log.warning(
        "%s: serial, model code and model number disagree on whether this is a VM; "
        "'virtual' is None",
        MONITOR_SYSTEM_STATUS,
    )
    return None


def parse_system_status(text: str) -> FortiGateFacts:
    """`GET /api/v2/monitor/system/status` into facts."""
    path = MONITOR_SYSTEM_STATUS
    data = envelope(text, path)
    results = results_object(data, path)
    model_name = required_text(results, "model_name", path)
    model_number = required_text(results, "model_number", path)
    serial = required_text(data, "serial", path)
    model_code = optional_text(results, "model")
    build = data.get("build")
    if isinstance(build, str) and build.isdigit():
        build = int(build)
    if build is not None and (isinstance(build, bool) or not isinstance(build, int) or build < 0):
        log.warning("%s: 'build' is not a build number; ignored", path)
        build = None
    return FortiGateFacts(
        hostname=required_text(results, "hostname", path),
        vendor="Fortinet",
        model=f"{model_name}-{model_number}",
        serial_number=serial,
        os_version=required_text(data, "version", path),
        uptime=None,
        build=build,
        model_code=model_code,
        model_name=model_name,
        model_number=model_number,
        virtual=is_virtual(serial, model_code, model_number),
    )


#: Keys seen in `monitor/system/ha-peer` members (live 7.6.8/7.6.9, 2026-12-21).
_HA_MEMBER_KEYS = frozenset(
    {"serial_no", "hostname", "priority", "vcluster_id", "primary", "master"}
)


def _optional_int(data: dict[str, Any], key: str, path: str) -> int | None:
    value = data.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        log.warning("%s: '%s' is not an integer; ignored", path, key)
        return None
    return value


def _flag(data: dict[str, Any], key: str, path: str) -> bool | None:
    value = data.get(key)
    if value is None or isinstance(value, bool):
        return value
    raise ParseError(f"{path}: '{key}' is not true/false")


def parse_ha_peer(text: str) -> list[FortiGateHAMember]:
    """`GET /api/v2/monitor/system/ha-peer` into HA members; [] when standalone."""
    path = MONITOR_SYSTEM_HA_PEER
    data = envelope(text, path)
    rows = data.get("results")
    if not isinstance(rows, list):
        raise ParseError(f"{path}: 'results' is not a list")
    local_serial = required_text(data, "serial", path)
    members = []
    for row in rows:
        if not isinstance(row, dict):
            raise ParseError(f"{path}: a member is not an object")
        for key in sorted(set(row) - _HA_MEMBER_KEYS):
            log.warning("%s: unknown member field %r", path, key)
        primary = _flag(row, "primary", path)
        master = _flag(row, "master", path)
        if primary is not None and master is not None and primary != master:
            log.warning("%s: 'primary' and 'master' disagree; using 'primary'", path)
        serial = required_text(row, "serial_no", path)
        members.append(
            FortiGateHAMember(
                serial_number=serial,
                hostname=required_text(row, "hostname", path),
                priority=_optional_int(row, "priority", path),
                vcluster_id=_optional_int(row, "vcluster_id", path),
                primary=bool(primary if primary is not None else master),
                local=serial == local_serial,
            )
        )
    if members:
        if sum(m.local for m in members) == 0:
            log.warning("%s: no member is the unit this session reached", path)
        clusters: dict[int | None, int] = {}
        for m in members:
            clusters[m.vcluster_id] = clusters.get(m.vcluster_id, 0) + m.primary
        for vcluster, primaries in sorted(clusters.items(), key=lambda kv: str(kv[0])):
            if primaries != 1:
                log.warning(
                    "%s: virtual cluster %s has %d primary units", path, vcluster, primaries
                )
    return members


# -- interfaces (D58) -----------------------------------------------------------

#: JSON keys whose values are secrets: any key naming a password, secret or PSK.
_SECRET_KEY = r'"(?P<key>[A-Za-z0-9_-]*(?:password|secret|psk)[A-Za-z0-9_-]*)"'
_SECRET_RE = re.compile(_SECRET_KEY + r'(?P<sep>\s*:\s*)"(?P<value>(?:[^"\\]|\\.)*)"', re.I)
_SECRET_NAME_RE = re.compile(r"password|secret|psk", re.I)
_CONFIGURED_SPEED_RE = re.compile(r"^(?P<mbps>\d+)(?P<duplex>full|half)$")
#: Auto-negotiation capped at a speed ("5000auto", live 2026-12-23): no fixed speed.
_CAPPED_AUTO_RE = re.compile(r"^\d+auto$")
#: Monitor `duplex`: 1 is full; 0 is seen on links that are up on VMs, so it
#: means "not reported", never half.
_MONITOR_FULL_DUPLEX = 1


def mask_secrets(text: str) -> str:
    """Replace every character of each secret-named JSON string value with
    `*`, keeping its length; everything else stays as received."""

    def mask(match: re.Match[str]) -> str:
        return f'"{match["key"]}"{match["sep"]}"{"*" * len(match["value"])}"'

    return _SECRET_RE.sub(mask, text)


def check_masked(text: str, path: str) -> None:
    """Raise unless every secret-named string in the JSON is empty or `*`."""

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                if _SECRET_NAME_RE.search(key) and isinstance(inner, str) and set(inner) - {"*"}:
                    raise ParseError(f"{path}: field {key!r} is not masked")
                walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    try:
        walk(json.loads(text))
    except ValueError as exc:
        raise ParseError(f"{path}: response is not JSON") from exc


def monitor_interface_key(vdom: str) -> str:
    """Raw-output key of one VDOM's monitor read, as the request is sent."""
    return f"{MONITOR_SYSTEM_INTERFACE}?include_vlan=true&vdom={vdom}"


def _configured_speed(value: str | None, name: str) -> tuple[int | None, Duplex | None]:
    if value is None or value == "auto" or _CAPPED_AUTO_RE.match(value):
        return None, None
    match = _CONFIGURED_SPEED_RE.match(value)
    if match is None:
        log.warning(
            "%s: interface %s: unknown speed setting %r", CMDB_SYSTEM_INTERFACE, name, value
        )
        return None, None
    duplex: Duplex = "full" if match["duplex"] == "full" else "half"
    return int(match["mbps"]) * 1_000, duplex


def _monitor_entries(text: str, path: str) -> dict[str, dict[str, Any]]:
    data = envelope(text, path)
    results = data.get("results")
    if not isinstance(results, dict):
        raise ParseError(f"{path}: 'results' is not an object")
    entries = {}
    for name, entry in results.items():
        if not isinstance(entry, dict):
            raise ParseError(f"{path}: an interface entry is not an object")
        entries[name] = entry
    return entries


def has_hardware_switch(cmdb_text: str) -> bool:
    """Whether any configured interface is a hardware switch."""
    rows = envelope(cmdb_text, CMDB_SYSTEM_INTERFACE).get("results")
    return isinstance(rows, list) and any(
        isinstance(row, dict) and row.get("type") == "hard-switch" for row in rows
    )


def _hardware_switch_ports(text: str) -> dict[str, str]:
    """`cmdb/system/virtual-switch`: member port name -> switch name."""
    path = CMDB_SYSTEM_VIRTUAL_SWITCH
    rows = envelope(text, path).get("results")
    if not isinstance(rows, list):
        raise ParseError(f"{path}: 'results' is not a list")
    ports: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ParseError(f"{path}: a switch is not an object")
        switch = required_text(row, "name", path)
        items = row.get("port", [])
        if not isinstance(items, list):
            raise ParseError(f"{path}: switch {switch}: 'port' is not a list")
        for item in items:
            if not isinstance(item, dict):
                raise ParseError(f"{path}: switch {switch}: a port is not an object")
            port = required_text(item, "name", f"{path}: switch {switch}: port")
            if ports.setdefault(port, switch) != switch:
                raise ParseError(f"{path}: port {port} is in more than one switch")
    return ports


def parse_interfaces(
    cmdb_text: str, monitor_texts: Mapping[str, str], switch_text: str | None = None
) -> list[FortiGateInterface]:
    """`cmdb/system/interface` plus each VDOM's `monitor/system/interface`
    (`include_vlan=true`), joined by name; `monitor_texts` maps VDOM to body.
    `switch_text` is `cmdb/system/virtual-switch`, when there is a hardware
    switch: its ports don't name it, software switch members do."""
    cmdb_path = CMDB_SYSTEM_INTERFACE
    data = envelope(cmdb_text, cmdb_path)
    rows = data.get("results")
    if not isinstance(rows, list):
        raise ParseError(f"{cmdb_path}: 'results' is not a list")
    live: dict[str, dict[str, Any]] = {}
    for text in monitor_texts.values():
        live.update(_monitor_entries(text, MONITOR_SYSTEM_INTERFACE))

    switch_ports = _hardware_switch_ports(switch_text) if switch_text is not None else {}

    interfaces = []
    for row in rows:
        if not isinstance(row, dict):
            raise ParseError(f"{cmdb_path}: an interface is not an object")
        name = required_text(row, "name", cmdb_path)
        status = row.get("status")
        if status not in ("up", "down"):
            raise ParseError(f"{cmdb_path}: interface {name}: 'status' is not up/down")
        state = live.pop(name, None)
        link = state.get("link") if state is not None else None
        if link is not None and not isinstance(link, bool):
            raise ParseError(
                f"{MONITOR_SYSTEM_INTERFACE}: interface {name}: 'link' is not true/false"
            )

        configured = optional_text(row, "speed")
        speed, duplex = _configured_speed(configured, name)
        if state is not None and link:
            live_speed = state.get("speed")
            if (
                isinstance(live_speed, int | float)
                and not isinstance(live_speed, bool)
                and live_speed > 0
            ):
                speed = int(live_speed * 1_000)
            if state.get("duplex") == _MONITOR_FULL_DUPLEX:
                duplex = "full"

        mac = None
        if state is not None and isinstance(state.get("mac"), str) and state["mac"]:
            mac = state["mac"]
        switch = switch_ports.pop(name, None)
        software = optional_text(row, "switch")
        if switch is not None and software is not None and switch != software:
            raise ParseError(f"{cmdb_path}: interface {name} is in two different switches")
        vlan_id = row.get("vlanid") if row.get("type") == "vlan" else None
        mtu = row.get("mtu")

        interfaces.append(
            FortiGateInterface(
                name=name,
                description=optional_text(row, "description"),
                enabled=status == "up",
                oper_up=link,
                mac_address=mac,
                mtu=mtu if isinstance(mtu, int) and not isinstance(mtu, bool) and mtu > 0 else None,
                speed=speed,
                duplex=duplex,
                vdom=required_text(row, "vdom", cmdb_path),
                type=optional_text(row, "type"),
                alias=optional_text(row, "alias"),
                role=optional_text(row, "role"),
                vlan_id=vlan_id if isinstance(vlan_id, int) and 1 <= vlan_id <= 4094 else None,
                parent=optional_text(row, "interface") if row.get("type") == "vlan" else None,
                configured_speed=configured,
                switch=switch or software,
            )
        )
    if live:
        log.warning(
            "%s: %d interface(s) in the monitor but not in the configuration; ignored",
            MONITOR_SYSTEM_INTERFACE,
            len(live),
        )
    if switch_ports:
        log.warning(
            "%s: %d switch port(s) not in the interface configuration; ignored",
            CMDB_SYSTEM_VIRTUAL_SWITCH,
            len(switch_ports),
        )
    return interfaces


# -- IP addresses (D59) -----------------------------------------------------------

#: Addressing modes whose address is leased, read from the monitor.
DYNAMIC_MODES = frozenset({"dhcp", "pppoe"})
_NO_ADDRESS = IPv4Address("0.0.0.0")


def _cmdb_address(value: Any, where: str) -> IPv4Interface | None:
    """cmdb `"a.b.c.d m.m.m.m"`; None for `0.0.0.0 0.0.0.0` (no address)."""
    if not isinstance(value, str):
        raise ParseError(f"{where}: not an address and netmask")
    parts = value.split()
    try:
        if len(parts) != 2:
            raise ValueError
        address = IPv4Interface(f"{parts[0]}/{parts[1]}")
    except ValueError as exc:
        raise ParseError(f"{where}: not an address and netmask") from exc
    return None if address.ip == _NO_ADDRESS else address


def _monitor_address(entry: dict[str, Any], where: str) -> IPv4Interface | None:
    """Monitor `ip` with `mask` as a prefix length; None for 0.0.0.0."""
    ip, mask = entry.get("ip"), entry.get("mask")
    if (
        not isinstance(ip, str)
        or not isinstance(mask, int)
        or isinstance(mask, bool)
        or not 0 <= mask <= 32
    ):
        raise ParseError(f"{where}: not an address and prefix length")
    try:
        address = IPv4Interface(f"{ip}/{mask}")
    except ValueError as exc:
        raise ParseError(f"{where}: not an address and prefix length") from exc
    return None if address.ip == _NO_ADDRESS else address


def _vrf(row: dict[str, Any], name: str) -> str | None:
    value = row.get("vrf", 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        log.warning(
            "%s: interface %s: 'vrf' is not a VRF number; None", CMDB_SYSTEM_INTERFACE, name
        )
        return None
    return None if value == 0 else str(value)


def dynamic_vdoms(cmdb_text: str) -> list[str]:
    """VDOMs with a DHCP or PPPoE interface, whose monitor get_ip_addresses() reads."""
    rows = envelope(cmdb_text, CMDB_SYSTEM_INTERFACE).get("results")
    if not isinstance(rows, list):
        raise ParseError(f"{CMDB_SYSTEM_INTERFACE}: 'results' is not a list")
    return sorted(
        {
            r["vdom"]
            for r in rows
            if isinstance(r, dict)
            and r.get("mode") in DYNAMIC_MODES
            and isinstance(r.get("vdom"), str)
        }
    )


def parse_ip_addresses(
    cmdb_text: str, monitor_texts: Mapping[str, str]
) -> list[FortiGateIPAddress]:
    """IPv4 addresses, one record per address: each interface's primary,
    then its secondaries (D30), then its HA management address (D59).
    `monitor_texts` maps VDOM to the monitor body for VDOMs with DHCP/PPPoE
    interfaces."""
    path = CMDB_SYSTEM_INTERFACE
    data = envelope(cmdb_text, path)
    rows = data.get("results")
    if not isinstance(rows, list):
        raise ParseError(f"{path}: 'results' is not a list")
    live: dict[str, dict[str, Any]] = {}
    for text in monitor_texts.values():
        live.update(_monitor_entries(text, MONITOR_SYSTEM_INTERFACE))

    records = []
    for row in rows:
        if not isinstance(row, dict):
            raise ParseError(f"{path}: an interface is not an object")
        name = required_text(row, "name", path)
        vdom = required_text(row, "vdom", path)
        mode = optional_text(row, "mode")
        common = {"interface": name, "vrf": _vrf(row, name), "vdom": vdom, "mode": mode}
        if mode is not None and mode not in DYNAMIC_MODES and mode != "static":
            log.warning("%s: interface %s: unknown mode %r; read as static", path, name, mode)

        if mode in DYNAMIC_MODES:
            entry = live.get(name)
            primary = (
                _monitor_address(entry, f"{MONITOR_SYSTEM_INTERFACE}: interface {name}")
                if entry is not None
                else None
            )
        else:
            primary = _cmdb_address(
                row.get("ip", "0.0.0.0 0.0.0.0"), f"{path}: interface {name}: 'ip'"
            )
        if primary is not None:
            records.append(FortiGateIPAddress(address=primary, secondary=False, **common))

        secondaries = row.get("secondaryip", []) if row.get("secondary-IP") == "enable" else []
        if not isinstance(secondaries, list):
            raise ParseError(f"{path}: interface {name}: 'secondaryip' is not a list")
        for item in secondaries:
            if not isinstance(item, dict):
                raise ParseError(f"{path}: interface {name}: a secondary IP is not an object")
            address = _cmdb_address(item.get("ip"), f"{path}: interface {name}: secondary 'ip'")
            if address is not None:
                records.append(FortiGateIPAddress(address=address, secondary=True, **common))

        management = _cmdb_address(
            row.get("management-ip", "0.0.0.0 0.0.0.0"),
            f"{path}: interface {name}: 'management-ip'",
        )
        if management is not None:
            records.append(FortiGateIPAddress(address=management, ha_management=True, **common))
    return records


# -- aggregates (D60) -----------------------------------------------------------

#: Interface types get_aggregates() reports.
AGGREGATE_TYPES = frozenset({"aggregate", "redundant"})
_LACP_PROTOCOLS = {"active": "lacp", "passive": "lacp", "static": "static"}


def aggregate_vdoms(cmdb_text: str) -> list[str]:
    """VDOMs with an aggregate or redundant interface, whose monitor is read."""
    rows = envelope(cmdb_text, CMDB_SYSTEM_INTERFACE).get("results")
    if not isinstance(rows, list):
        raise ParseError(f"{CMDB_SYSTEM_INTERFACE}: 'results' is not a list")
    return sorted(
        {
            r["vdom"]
            for r in rows
            if isinstance(r, dict)
            and r.get("type") in AGGREGATE_TYPES
            and isinstance(r.get("vdom"), str)
        }
    )


def parse_aggregates(cmdb_text: str, monitor_texts: Mapping[str, str]) -> list[FortiGateAggregate]:
    """Aggregate and redundant interfaces with members and member link state."""
    path = CMDB_SYSTEM_INTERFACE
    data = envelope(cmdb_text, path)
    rows = data.get("results")
    if not isinstance(rows, list):
        raise ParseError(f"{path}: 'results' is not a list")
    live: dict[str, dict[str, Any]] = {}
    for text in monitor_texts.values():
        live.update(_monitor_entries(text, MONITOR_SYSTEM_INTERFACE))

    aggregates = []
    for row in rows:
        if not isinstance(row, dict) or row.get("type") not in AGGREGATE_TYPES:
            continue
        name = required_text(row, "name", path)
        kind = row["type"]
        items = row.get("member", [])
        if not isinstance(items, list):
            raise ParseError(f"{path}: interface {name}: 'member' is not a list")
        members = []
        for item in items:
            if not isinstance(item, dict):
                raise ParseError(f"{path}: interface {name}: a member is not an object")
            port = required_text(item, "interface-name", f"{path}: interface {name}: member")
            link = live.get(port, {}).get("link")
            if link is not None and not isinstance(link, bool):
                raise ParseError(
                    f"{MONITOR_SYSTEM_INTERFACE}: interface {port}: 'link' is not true/false"
                )
            if link is None:
                log.warning("%s: aggregate %s: a member has no link state", path, name)
            members.append(FortiGateAggregateMember(interface=port, bundled=None, link_up=link))

        lacp_mode = optional_text(row, "lacp-mode") if kind == "aggregate" else None
        protocol = None
        if lacp_mode is not None:
            protocol = _LACP_PROTOCOLS.get(lacp_mode)
            if protocol is None:
                log.warning("%s: aggregate %s: unknown lacp-mode %r", path, name, lacp_mode)
        min_links = row.get("min-links", 1) if kind == "aggregate" else 1
        if isinstance(min_links, bool) or not isinstance(min_links, int) or min_links < 1:
            log.warning("%s: aggregate %s: 'min-links' is not a count; using 1", path, name)
            min_links = 1
        up = sum(m.link_up is True for m in members)
        aggregates.append(
            FortiGateAggregate(
                name=name,
                oper_up=up >= min_links,
                protocol=protocol,
                members=tuple(members),
                vdom=required_text(row, "vdom", path),
                type=kind,
                lacp_mode=lacp_mode,
                min_links=min_links,
            )
        )
    return aggregates


# -- VDOMs (D61) --------------------------------------------------------------------

#: Fields get_vdoms() knows; others are logged by name so new layouts show.
_VDOM_KEYS = frozenset({"name", "q_origin_key", "short-name", "vdom-type", "vcluster-id", "flag"})


def parse_vdoms(text: str) -> list[FortiGateVDOM]:
    """`GET /api/v2/cmdb/system/vdom`: every VDOM in the order listed."""
    path = CMDB_SYSTEM_VDOM
    rows = envelope(text, path).get("results")
    if not isinstance(rows, list):
        raise ParseError(f"{path}: 'results' is not a list")
    unknown: set[str] = set()
    vdoms = []
    for row in rows:
        if not isinstance(row, dict):
            raise ParseError(f"{path}: a VDOM is not an object")
        unknown |= set(row) - _VDOM_KEYS
        vdoms.append(
            FortiGateVDOM(
                name=required_text(row, "name", path),
                short_name=optional_text(row, "short-name"),
                vdom_type=optional_text(row, "vdom-type"),
                vcluster_id=_optional_int(row, "vcluster-id", path),
            )
        )
    for key in sorted(unknown):
        log.warning("%s: unknown VDOM field %r", path, key)
    return vdoms


# -- LLDP neighbors (D62) -----------------------------------------------------------

#: Fields seen live (7.6, 2026-12-23); others are logged by name.
_LLDP_KEYS = frozenset(
    {
        "port",
        "port_name",
        "port_id",
        "port_desc",
        "chassis_id",
        "mac",
        "system_name",
        "system_desc",
        "addresses",
        "ttl",
    }
)


def is_unavailable(body: str | None) -> bool:
    """Whether an error body is FortiOS's own HTTP 503 answer, rather than
    a 503 from something else (no FortiOS envelope)."""
    try:
        data = json.loads(body or "")
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("http_status") == 503


def lldp_neighbors_key(vdom: str) -> str:
    """Raw-output key of one VDOM's neighbor read, as the request is sent."""
    return f"{MONITOR_NETWORK_LLDP_NEIGHBORS}?vdom={vdom}"


def parse_lldp_neighbors(texts: Mapping[str, str]) -> list[FortiGateNeighbor]:
    """`monitor/network/lldp/neighbors` per VDOM (`texts`: VDOM -> body)."""
    path = MONITOR_NETWORK_LLDP_NEIGHBORS
    neighbors = []
    unknown: set[str] = set()
    for vdom, text in texts.items():
        rows = envelope(text, path).get("results")
        if not isinstance(rows, list):
            raise ParseError(f"{path}: 'results' is not a list")
        for row in rows:
            if not isinstance(row, dict):
                raise ParseError(f"{path}: a neighbor is not an object")
            unknown |= set(row) - _LLDP_KEYS
            local = optional_text(row, "port_name")
            if local is None:
                log.warning("%s: a neighbor has no local port name", path)
            addresses: list[IPv4Address | IPv6Address] = []
            items = row.get("addresses", [])
            if not isinstance(items, list):
                raise ParseError(f"{path}: 'addresses' is not a list")
            for i, item in enumerate(items):
                value = item.get("address") if isinstance(item, dict) else None
                try:
                    addresses.append(ip_address(value))  # type: ignore[arg-type]
                except ValueError:
                    log.warning("%s: management address #%d is not an IP address", path, i + 1)
            neighbors.append(
                FortiGateNeighbor(
                    protocol="lldp",
                    local_interface=local,
                    remote_name=optional_text(row, "system_name"),
                    remote_port=optional_text(row, "port_id"),
                    remote_port_description=optional_text(row, "port_desc"),
                    remote_chassis_id=optional_text(row, "chassis_id"),
                    remote_description=optional_text(row, "system_desc"),
                    management_addresses=tuple(addresses),
                    vdom=vdom,
                )
            )
    for key in sorted(unknown):
        log.warning("%s: unknown neighbor field %r", path, key)
    return neighbors
