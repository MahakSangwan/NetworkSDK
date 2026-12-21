"""Fortinet FortiGate device, reached over the FortiOS REST API (D55)."""

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from os import PathLike
from pathlib import Path
from typing import ClassVar

from netsdk.core import Credentials, Device, DeviceConnectionError, NetSDKError
from netsdk.core.device import DEFAULT_SESSION_LOG_DIR
from netsdk.core.transports.rest import Verify
from netsdk.fortinet.fortigate.endpoints import MONITOR_SYSTEM_HA_PEER, MONITOR_SYSTEM_STATUS
from netsdk.fortinet.fortigate.models import FortiGateFacts, FortiGateHAMember
from netsdk.fortinet.fortigate.parsers import parse_ha_peer, parse_system_status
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

    @contextmanager
    def _attributed(self) -> Iterator[None]:
        # Parsers don't know the host; add it so batch errors stay attributable.
        try:
            yield
        except NetSDKError as exc:
            if exc.host is None:
                exc.host = self.host
            raise
