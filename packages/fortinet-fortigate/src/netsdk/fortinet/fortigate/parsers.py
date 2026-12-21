"""Map FortiOS REST API responses into models.

Responses are JSON, read with the standard library: no Genie or
ntc-templates (as D38 for NX-OS). Error messages name endpoints and keys,
never values.
"""

import json
import logging
from typing import Any

from netsdk.core import ParseError
from netsdk.fortinet.fortigate.endpoints import MONITOR_SYSTEM_STATUS
from netsdk.fortinet.fortigate.models import FortiGateFacts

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
