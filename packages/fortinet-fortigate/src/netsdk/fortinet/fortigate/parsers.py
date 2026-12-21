"""Map FortiOS REST API responses into models.

Responses are JSON, read with the standard library: no Genie or
ntc-templates (as D38 for NX-OS). Error messages name endpoints and keys,
never values.
"""

import json
import logging
from typing import Any

from netsdk.core import ParseError
from netsdk.fortinet.fortigate.endpoints import MONITOR_SYSTEM_HA_PEER, MONITOR_SYSTEM_STATUS
from netsdk.fortinet.fortigate.models import FortiGateFacts, FortiGateHAMember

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
