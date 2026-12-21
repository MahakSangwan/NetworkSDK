"""FortiOS REST API endpoints this package may call (D55).

While the only account available can write, this list is the whole of
what the SDK can send: `FortiGateRESTTransport` refuses anything else
before it leaves the process. A new getter adds its paths here, after
they have been agreed and named to Mahak before the live test.
"""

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
#: Per VDOM: the VDOM's settings object (opmode, ...).
CMDB_SYSTEM_SETTINGS = "/api/v2/cmdb/system/settings"

SESSION_REQUESTS = frozenset({("POST", LOGIN_V2), ("POST", LOGIN_LEGACY), ("POST", LOGOUT)})
READ_PATHS = frozenset(
    {
        MONITOR_SYSTEM_STATUS,
        MONITOR_SYSTEM_HA_PEER,
        CMDB_SYSTEM_VDOM,
        CMDB_SYSTEM_INTERFACE,
        CMDB_SYSTEM_SETTINGS,
    }
)
#: The only query parameter any read may carry.
READ_PARAMS = frozenset({"vdom"})
