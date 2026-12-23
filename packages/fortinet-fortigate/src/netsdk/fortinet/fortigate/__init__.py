"""netsdk SDK for Fortinet FortiGate firewalls (FortiOS REST API)."""

from importlib.metadata import version

from netsdk.fortinet.fortigate.device import FortiGate
from netsdk.fortinet.fortigate.models import (
    FortiGateFacts,
    FortiGateHAMember,
    FortiGateInterface,
    FortiGateIPAddress,
)
from netsdk.fortinet.fortigate.transport import AuthMethod, AuthMode, FortiGateRESTTransport

# From the installed package, so it always matches pyproject.toml.
__version__ = version("netsdk-fortinet-fortigate")

__all__ = [
    "AuthMethod",
    "AuthMode",
    "FortiGate",
    "FortiGateFacts",
    "FortiGateHAMember",
    "FortiGateIPAddress",
    "FortiGateInterface",
    "FortiGateRESTTransport",
]
