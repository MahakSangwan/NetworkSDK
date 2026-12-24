# netsdk-fortinet-fortigate

netsdk SDK for Fortinet FortiGate firewalls, over the FortiOS REST API with a
username/password session login (D55). Live-verified on
FortiOS 7.6.8 and 7.6.9, hardware and Azure VMs; not tested on 7.4.

Install from a release tag together with `netsdk-core`: see the
[root README](../../README.md#install).

```python
from netsdk.core import Credentials
from netsdk.fortinet.fortigate import FortiGate
from netsdk.fortinet.fortigate.endpoints import MONITOR_SYSTEM_STATUS

creds = Credentials(username="netops", password="...")
with FortiGate("192.0.2.1", creds, verify="/path/to/ca.pem") as fgt:
    facts = fgt.get_facts()  # FortiGateFacts model
    raw = fgt.get_facts_raw()  # {"/api/v2/monitor/system/status": "..."}
    body = fgt.api_get(MONITOR_SYSTEM_STATUS)  # raw JSON text
```

| Getter | Endpoints | Notes |
|---|---|---|
| `get_facts()` | `GET /api/v2/monitor/system/status` | Hostname, model (`FortiGate-100F`, `FortiGate-VM64-AZURE`), serial, version (`v7.6.8`), build, `virtual` (FortiGate-VM or hardware). The unit the session reaches (in a cluster, see `get_ha_members()`). No uptime. |
| `get_ha_members()` | `GET /api/v2/monitor/system/ha-peer` | Every HA cluster unit, this one included: serial, hostname, priority, virtual cluster, `primary`, `local`. Empty when standalone. |
| `get_interfaces()` | `GET /api/v2/cmdb/system/interface`, `GET /api/v2/cmdb/system/virtual-switch` when there is a hardware switch, then `GET /api/v2/monitor/system/interface?include_vlan=true&vdom=X` per VDOM | Every configured interface: admin state, description, MTU, VDOM, type, alias, role, VLAN ID and parent, and the hardware or software switch it is a member of (`switch`); link state, MAC, speed and duplex from the monitor. Tunnels have no link state (`oper_up` None). `get_interfaces_raw()` masks password, secret and PSK values with `*`. |
| `get_ip_addresses()` | `GET /api/v2/cmdb/system/interface`, then `GET /api/v2/monitor/system/interface?include_vlan=true&vdom=X` for VDOMs with DHCP/PPPoE interfaces | IPv4, one record per address (primary, then secondaries) with VDOM, VRF (None for VRF 0) and addressing mode. Static: as configured; DHCP/PPPoE: the current address. `0.0.0.0` gives none. An interface's HA management address (`management-ip`) is a separate, non-secondary record with `ha_management=True`: it is the connected unit's own, while the interface's normal address is shared by the HA units. |
| `get_aggregates()` | `GET /api/v2/cmdb/system/interface`, then `GET /api/v2/monitor/system/interface?include_vlan=true&vdom=X` for VDOMs with aggregates | Aggregate and redundant interfaces on the core `LAG` model: members with their link state (`bundled` is None: FortiOS doesn't say), LACP mode and protocol, min-links. `oper_up` is derived: at least `min_links` members up. |
| `get_vdoms()` | `GET /api/v2/cmdb/system/vdom` | Every VDOM: name, short name, type (traffic/admin), virtual cluster. |
| `get_neighbors()` | `GET /api/v2/cmdb/system/vdom`, then `GET /api/v2/monitor/network/lldp/neighbors?vdom=X` per VDOM | LLDP neighbors on the core `Neighbor` model, remote values as advertised, with the VDOM. `NotSupportedError` when FortiOS answers HTTP 503 (seen on some VMs): treat it as unknown, not as no neighbors. |

## What it sends

Only these requests, and nothing else: any other method, path or query
parameter raises `RequestNotAllowedError` before anything leaves the process.

| Request | When |
|---|---|
| `POST /api/v2/authentication` | Login (FortiOS 6.4.2+, required from 7.6.3), JSON `username`/`password`/`ack_pre_disclaimer`/`ack_post_disclaimer` (the last two only with `accept_disclaimers`, the default). |
| `POST /logincheck` | Login with `auth="legacy"`, or `auth="auto"` when the v2 endpoint answers 404/405. |
| `POST /logout` | On close; the only request carrying the CSRF token. |
| `GET /api/v2/monitor/system/status` | `get_facts()`, `api_get()` |
| `GET /api/v2/monitor/system/ha-peer` | `get_ha_members()`, `api_get()` |
| `GET /api/v2/monitor/system/interface` | `get_interfaces()`, `get_ip_addresses()`, `get_aggregates()`, `api_get(..., vdom=..., params={"include_vlan": "true"})` |
| `GET /api/v2/monitor/network/lldp/neighbors` | `get_neighbors()`, `api_get(..., vdom=...)` |
| `GET /api/v2/cmdb/system/vdom` | `get_vdoms()`, `get_neighbors()`, `api_get()` |
| `GET /api/v2/cmdb/system/interface` | `get_interfaces()`, `get_ip_addresses()`, `get_aggregates()`, `api_get()` (secrets not masked) |
| `GET /api/v2/cmdb/system/virtual-switch` | `get_interfaces()`, `api_get()` |
| `GET /api/v2/cmdb/system/settings` | `api_get(..., vdom=...)` |

Every path takes `vdom`; `include_vlan` is allowed on
`monitor/system/interface` only. A rejected password is never retried and
never falls back to the legacy login: every failure counts towards the
FortiGate's admin lockout.

An admin access disclaimer (pre- or post-login banner) is accepted in the
same single login request (`accept_disclaimers=True`, the default). With `accept_disclaimers=False` such a FortiGate
refuses the login with `LOGIN_ACCEPT_PRE_LOGIN_DISCLAIMER` /
`LOGIN_ACCEPT_POST_LOGIN_DISCLAIMER`. Other refusals (`LOGIN_FAILED`,
`LOGIN_LOCKED_OUT`, two-factor, password change) are `AuthenticationError`s
that say so; netsdk never changes a password. Redirects are not followed,
and proxy settings from the environment are ignored.

`verify` is `True` (system CAs), a CA bundle path, or `False` (logged as a
warning). Every session is recorded under `session_logs/`: requests and
responses in full, with the password, cookie values and CSRF token masked.
