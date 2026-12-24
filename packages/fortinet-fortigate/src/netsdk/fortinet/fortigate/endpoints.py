"""FortiOS REST API endpoints this package may call (D55).

While the only account available can write, this list is the whole of
what the SDK can send: `FortiGateRESTTransport` refuses anything else
before it leaves the process. A new getter adds its paths here, after
they have been agreed and named to Mahak before the live test.
"""

from collections.abc import Mapping
from types import MappingProxyType

# -- session (the only non-GET requests) -------------------------------------

#: Login on FortiOS 7.6.3 and later; JSON `username` / `password`.
LOGIN_V2 = "/api/v2/authentication"
#: Login before 7.6.3; form `username` / `secretkey`.
LOGIN_LEGACY = "/logincheck"
LOGOUT = "/logout"

# -- reads (GET) --------------------------------------------------------------

#: Global: hostname, model, version, build, serial.
MONITOR_SYSTEM_STATUS = "/api/v2/monitor/system/status"
#: Global: the VDOM list.
CMDB_SYSTEM_VDOM = "/api/v2/cmdb/system/vdom"
#: Global: interface configuration (interfaces belong to the global config).
CMDB_SYSTEM_INTERFACE = "/api/v2/cmdb/system/interface"
#: Global: HA cluster members as this unit sees them (monitor, no config:
#: `cmdb/system/ha` is avoided because it holds the HA group password).
MONITOR_SYSTEM_HA_PEER = "/api/v2/monitor/system/ha-peer"
#: Per VDOM: live interface state (link, speed, duplex); `include_vlan`
#: adds VLAN interfaces.
MONITOR_SYSTEM_INTERFACE = "/api/v2/monitor/system/interface"
#: Per VDOM: LLDP neighbors learned on the VDOM's ports (approved 2026-12-23).
MONITOR_NETWORK_LLDP_NEIGHBORS = "/api/v2/monitor/network/lldp/neighbors"
#: Hardware switches and their member ports (approved 2026-12-24).
CMDB_SYSTEM_VIRTUAL_SWITCH = "/api/v2/cmdb/system/virtual-switch"
#: Per VDOM: the VDOM's settings object (opmode, ...).
CMDB_SYSTEM_SETTINGS = "/api/v2/cmdb/system/settings"

SESSION_REQUESTS = frozenset({("POST", LOGIN_V2), ("POST", LOGIN_LEGACY), ("POST", LOGOUT)})
_VDOM = frozenset({"vdom"})

#: Every path GET may read, with the query parameters it may carry.
READ_PATHS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        MONITOR_SYSTEM_STATUS: _VDOM,
        MONITOR_SYSTEM_HA_PEER: _VDOM,
        MONITOR_SYSTEM_INTERFACE: frozenset({"vdom", "include_vlan"}),
        MONITOR_NETWORK_LLDP_NEIGHBORS: _VDOM,
        CMDB_SYSTEM_VDOM: _VDOM,
        CMDB_SYSTEM_INTERFACE: _VDOM,
        CMDB_SYSTEM_VIRTUAL_SWITCH: _VDOM,
        CMDB_SYSTEM_SETTINGS: _VDOM,
    }
)
