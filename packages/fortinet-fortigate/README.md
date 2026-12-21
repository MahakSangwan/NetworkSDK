# netsdk-fortinet-fortigate

netsdk SDK for Fortinet FortiGate firewalls, over the FortiOS REST API with a
username/password session login (D55). Pre-release: no getters yet.

Install from a release tag together with `netsdk-core`: see the
[root README](../../README.md#install).

```python
from netsdk.core import Credentials
from netsdk.fortinet.fortigate import FortiGate
from netsdk.fortinet.fortigate.endpoints import MONITOR_SYSTEM_STATUS

creds = Credentials(username="netops", password="...")
with FortiGate("192.0.2.1", creds, verify="/path/to/ca.pem") as fgt:
    body = fgt.api_get(MONITOR_SYSTEM_STATUS)  # raw JSON text
```

## What it sends

Only these requests, and nothing else: any other method, path or query
parameter raises `RequestNotAllowedError` before anything leaves the process.

| Request | When |
|---|---|
| `POST /api/v2/authentication` | Login (FortiOS 6.4.2+, required from 7.6.3), JSON `username`/`password`; with `accept_disclaimers=True` also `ack_pre_disclaimer`/`ack_post_disclaimer`. |
| `POST /logincheck` | Login with `auth="legacy"`, or `auth="auto"` when the v2 endpoint answers 404/405. |
| `POST /logout` | On close; the only request carrying the CSRF token. |
| `GET /api/v2/monitor/system/status` | `api_get()` |
| `GET /api/v2/cmdb/system/vdom` | `api_get()` |
| `GET /api/v2/cmdb/system/interface` | `api_get()` |
| `GET /api/v2/cmdb/system/settings` | `api_get(..., vdom=...)` |

The only query parameter is `vdom`. A rejected password is never retried and
never falls back to the legacy login: every failure counts towards the
FortiGate's admin lockout.

A FortiGate with an admin access disclaimer (pre- or post-login banner)
refuses the login with `LOGIN_ACCEPT_PRE_LOGIN_DISCLAIMER` /
`LOGIN_ACCEPT_POST_LOGIN_DISCLAIMER` unless `accept_disclaimers=True`, which
accepts it in the same single login request. Off by default: accepting a
banner is the caller's decision. Other refusals (`LOGIN_FAILED`,
`LOGIN_LOCKED_OUT`, two-factor, password change) are `AuthenticationError`s
that say so; netsdk never changes a password. Redirects are not followed, and proxy settings
from the environment are ignored.

`verify` is `True` (system CAs), a CA bundle path, or `False` (logged as a
warning). Every session is recorded under `session_logs/`: requests and
responses in full, with the password, cookie values and CSRF token masked.
