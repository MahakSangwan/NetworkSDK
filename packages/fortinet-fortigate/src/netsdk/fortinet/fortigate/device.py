"""Fortinet FortiGate device, reached over the FortiOS REST API (D55)."""

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from os import PathLike
from pathlib import Path
from typing import ClassVar

from netsdk.core import (
    CommandError,
    Credentials,
    Device,
    DeviceConnectionError,
    NetSDKError,
    NotSupportedError,
)
from netsdk.core.device import DEFAULT_SESSION_LOG_DIR
from netsdk.core.transports.rest import Verify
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
    FortiGateFacts,
    FortiGateHAMember,
    FortiGateInterface,
    FortiGateIPAddress,
    FortiGateNeighbor,
    FortiGateVDOM,
)
from netsdk.fortinet.fortigate.parsers import (
    aggregate_vdoms,
    check_masked,
    dynamic_vdoms,
    envelope,
    has_hardware_switch,
    is_unavailable,
    lldp_neighbors_key,
    mask_secrets,
    monitor_interface_key,
    parse_aggregates,
    parse_ha_peer,
    parse_interfaces,
    parse_ip_addresses,
    parse_lldp_neighbors,
    parse_system_status,
    parse_vdoms,
)
from netsdk.fortinet.fortigate.transport import AuthMethod, AuthMode, FortiGateRESTTransport

log = logging.getLogger(__name__)


class FortiGate(Device):
    """A FortiGate firewall, read through its REST API with a session login.

    Only the requests listed in `netsdk.fortinet.fortigate.endpoints` can be
    sent; everything else raises `RequestNotAllowedError` before leaving the
    process (D55).

    `verify` is `True` (system CAs), a CA bundle path, or `False` to skip
    certificate verification (logged as a warning). `auth` picks the login:
    `"v2"` (FortiOS 6.4.2+, required from 7.6.3), `"legacy"` (`/logincheck`,
    older FortiOS), or `"auto"`: v2, falling back to legacy only if the v2
    endpoint doesn't exist. A rejected login is never retried.

    `accept_disclaimers` (default True) accepts a pre- and post-login
    disclaimer (admin access banner) as part of the one v2 login; pass False
    where a banner must not be accepted automatically.
    """

    transport_class: ClassVar[type[FortiGateRESTTransport]] = FortiGateRESTTransport

    def __init__(
        self,
        host: str,
        credentials: Credentials,
        *,
        port: int = 443,
        timeout: float = 30.0,
        session_log_dir: str | PathLike[str] = DEFAULT_SESSION_LOG_DIR,
        verify: Verify = True,
        auth: AuthMode = "auto",
        accept_disclaimers: bool = True,
    ) -> None:
        super().__init__(
            host, credentials, port=port, timeout=timeout, session_log_dir=session_log_dir
        )
        if credentials.password is None:
            raise ValueError("FortiGate login needs a password")
        if auth not in ("auto", "v2", "legacy"):
            raise ValueError("auth must be 'auto', 'v2' or 'legacy'")
        self.verify = verify
        self.auth = auth
        self.accept_disclaimers = accept_disclaimers
        self._transport: FortiGateRESTTransport | None = None
        self._session_log: Path | None = None
        self._warned_verify = False

    @property
    def is_open(self) -> bool:
        return self._transport is not None and self._transport.is_open

    @property
    def auth_method(self) -> AuthMethod | None:
        """`"v2"` or `"legacy"`: how the open session logged in."""
        return self._transport.auth_method if self._transport is not None else None

    @property
    def session_log(self) -> Path | None:
        """Log file of the current or most recent session, also after close()
        or a failed open(). None until open() is first called."""
        return self._session_log

    def open(self) -> None:
        if self.is_open:
            return
        if self.verify is False and not self._warned_verify:
            log.warning("%s: TLS certificate verification is off", self.host)
            self._warned_verify = True
        self._session_log = self.new_session_log_path()
        transport = self.transport_class(
            self.host,
            self.credentials,
            session_log=self._session_log,
            port=self.port or 443,
            timeout=self.timeout,
            verify=self.verify,
            auth=self.auth,
            accept_disclaimers=self.accept_disclaimers,
        )
        transport.open()
        self._transport = transport

    def close(self) -> None:
        if self._transport is not None:
            try:
                self._transport.close()
            finally:
                self._transport = None

    def api_get(
        self, path: str, *, vdom: str | None = None, params: Mapping[str, str] | None = None
    ) -> str:
        """GET one REST API path and return the body text as received.

        The raw escape hatch for what getters don't cover, limited to the
        allowlisted paths in `endpoints.READ_PATHS`, each with its own
        query parameters, while the only account available can write (D55).
        `vdom` is sent as `?vdom=`; other parameters go in `params`.
        """
        if self._transport is None or not self._transport.is_open:
            raise DeviceConnectionError(
                "device is not open; call open() or use it as a context manager", host=self.host
            )
        if vdom is not None and not vdom:
            raise ValueError("vdom must not be empty")
        if params is not None and "vdom" in params:
            raise ValueError("pass the VDOM as vdom=, not in params")
        query = dict(params or {})
        if vdom is not None:
            query["vdom"] = vdom
        return self._transport.get(path, params=query or None)

    # -- getters ------------------------------------------------------------

    def get_facts(self) -> FortiGateFacts:
        """Hostname, model, serial, FortiOS version and build of the unit
        this session is connected to (in a cluster: see get_ha_members())."""
        raw = self.get_facts_raw()
        with self._attributed():
            return parse_system_status(raw[MONITOR_SYSTEM_STATUS])

    def get_facts_raw(self) -> dict[str, str]:
        return {MONITOR_SYSTEM_STATUS: self.api_get(MONITOR_SYSTEM_STATUS)}

    def get_ha_members(self) -> list[FortiGateHAMember]:
        """Every unit of the HA cluster, this one included (`local`), with
        the primary marked. Empty on a standalone FortiGate."""
        raw = self.get_ha_members_raw()
        with self._attributed():
            return parse_ha_peer(raw[MONITOR_SYSTEM_HA_PEER])

    def get_ha_members_raw(self) -> dict[str, str]:
        return {MONITOR_SYSTEM_HA_PEER: self.api_get(MONITOR_SYSTEM_HA_PEER)}

    def get_interfaces(self) -> list[FortiGateInterface]:
        """Every configured interface of every VDOM, with admin state,
        description, MTU, VDOM, type, VLAN, the hardware or software switch
        it is a member of (`switch`), and the live link state, MAC,
        speed and duplex where FortiOS reports them (not for tunnels)."""
        raw = self.get_interfaces_raw()
        with self._attributed():
            return parse_interfaces(
                raw[CMDB_SYSTEM_INTERFACE], _monitors(raw), raw.get(CMDB_SYSTEM_VIRTUAL_SWITCH)
            )

    def get_interfaces_raw(self) -> dict[str, str]:
        """The configuration read, with every password, secret and PSK value
        masked to `*` of the same length, then the hardware switches (only
        when there is one), then one monitor read per VDOM that has
        interfaces (`include_vlan=true`)."""
        cmdb = self._cmdb_interfaces()
        with self._attributed():
            rows = envelope(cmdb, CMDB_SYSTEM_INTERFACE).get("results")
        vdoms = sorted(
            {r["vdom"] for r in rows if isinstance(r, dict) and isinstance(r.get("vdom"), str)}
            if isinstance(rows, list)
            else set()
        )
        raw = {CMDB_SYSTEM_INTERFACE: cmdb}
        if has_hardware_switch(cmdb):
            raw[CMDB_SYSTEM_VIRTUAL_SWITCH] = self.api_get(CMDB_SYSTEM_VIRTUAL_SWITCH)
        return {**raw, **self._monitor_interfaces(vdoms)}

    def get_ip_addresses(self) -> list[FortiGateIPAddress]:
        """IPv4 addresses, one record per address: each interface's primary,
        then its secondaries, then its HA management address (`ha_management`),
        with VDOM and VRF. Static interfaces give their
        configured addresses; DHCP and PPPoE ones their current lease.
        Interfaces without an address (0.0.0.0) give none; IPv6 isn't read."""
        raw = self.get_ip_addresses_raw()
        with self._attributed():
            return parse_ip_addresses(raw[CMDB_SYSTEM_INTERFACE], _monitors(raw))

    def get_ip_addresses_raw(self) -> dict[str, str]:
        """The configuration read (secrets masked, as get_interfaces_raw()),
        then one monitor read per VDOM that has a DHCP or PPPoE interface."""
        cmdb = self._cmdb_interfaces()
        with self._attributed():
            vdoms = dynamic_vdoms(cmdb)
        return {CMDB_SYSTEM_INTERFACE: cmdb, **self._monitor_interfaces(vdoms)}

    def get_aggregates(self) -> list[FortiGateAggregate]:
        """Aggregate (802.3ad) and redundant interfaces: members, LACP mode,
        protocol, each member's link, and `oper_up` derived from min-links."""
        raw = self.get_aggregates_raw()
        with self._attributed():
            return parse_aggregates(raw[CMDB_SYSTEM_INTERFACE], _monitors(raw))

    def get_aggregates_raw(self) -> dict[str, str]:
        """The configuration read (secrets masked, as get_interfaces_raw()),
        then one monitor read per VDOM that has an aggregate."""
        cmdb = self._cmdb_interfaces()
        with self._attributed():
            vdoms = aggregate_vdoms(cmdb)
        return {CMDB_SYSTEM_INTERFACE: cmdb, **self._monitor_interfaces(vdoms)}

    def get_vdoms(self) -> list[FortiGateVDOM]:
        """Every VDOM: name, short name, type and virtual cluster."""
        raw = self.get_vdoms_raw()
        with self._attributed():
            return parse_vdoms(raw[CMDB_SYSTEM_VDOM])

    def get_vdoms_raw(self) -> dict[str, str]:
        return {CMDB_SYSTEM_VDOM: self.api_get(CMDB_SYSTEM_VDOM)}

    def get_neighbors(self) -> list[FortiGateNeighbor]:
        """LLDP neighbors of every VDOM, one record per neighbor per local
        port, remote values as advertised (D35).

        `NotSupportedError` when FortiOS answers that it can't serve LLDP
        data (HTTP 503, seen on some VMs): unknown, not "no neighbors".
        """
        raw = self.get_neighbors_raw()
        prefix = f"{MONITOR_NETWORK_LLDP_NEIGHBORS}?vdom="
        texts = {k.removeprefix(prefix): v for k, v in raw.items() if k.startswith(prefix)}
        with self._attributed():
            return parse_lldp_neighbors(texts)

    def get_neighbors_raw(self) -> dict[str, str]:
        """The VDOM list, then one neighbor read per VDOM."""
        vdoms_text = self.api_get(CMDB_SYSTEM_VDOM)
        with self._attributed():
            vdoms = [v.name for v in parse_vdoms(vdoms_text)]
        raw = {CMDB_SYSTEM_VDOM: vdoms_text}
        for vdom in vdoms:
            try:
                text = self.api_get(MONITOR_NETWORK_LLDP_NEIGHBORS, vdom=vdom)
            except CommandError as exc:
                if not is_unavailable(exc.output):
                    raise
                raise NotSupportedError(
                    "LLDP neighbor data is not available on this FortiGate "
                    f"(GET {MONITOR_NETWORK_LLDP_NEIGHBORS}: HTTP 503)",
                    host=self.host,
                ) from exc
            raw[lldp_neighbors_key(vdom)] = text
        return raw

    def _cmdb_interfaces(self) -> str:
        cmdb = mask_secrets(self.api_get(CMDB_SYSTEM_INTERFACE))
        with self._attributed():
            check_masked(cmdb, CMDB_SYSTEM_INTERFACE)
        return cmdb

    def _monitor_interfaces(self, vdoms: list[str]) -> dict[str, str]:
        return {
            monitor_interface_key(vdom): self.api_get(
                MONITOR_SYSTEM_INTERFACE, vdom=vdom, params={"include_vlan": "true"}
            )
            for vdom in vdoms
        }

    @contextmanager
    def _attributed(self) -> Iterator[None]:
        # Parsers don't know the host; add it so batch errors stay attributable.
        try:
            yield
        except NetSDKError as exc:
            if exc.host is None:
                exc.host = self.host
            raise


def _monitors(raw: Mapping[str, str]) -> dict[str, str]:
    """VDOM -> monitor body, from a raw mapping keyed by monitor_interface_key()."""
    prefix = f"{MONITOR_SYSTEM_INTERFACE}?include_vlan=true&vdom="
    return {key.removeprefix(prefix): text for key, text in raw.items() if key.startswith(prefix)}
