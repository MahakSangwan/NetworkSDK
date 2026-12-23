"""netsdk SDK for Fortinet FortiGate firewalls (FortiOS REST API)."""

from importlib.metadata import version

from netsdk.fortinet.fortigate.device import FortiGate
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
from netsdk.fortinet.fortigate.transport import AuthMethod, AuthMode, FortiGateRESTTransport

# From the installed package, so it always matches pyproject.toml.
__version__ = version("netsdk-fortinet-fortigate")

__all__ = [
    "AuthMethod",
    "AuthMode",
    "FortiGate",
    "FortiGateAggregate",
    "FortiGateAggregateMember",
    "FortiGateFacts",
    "FortiGateHAMember",
    "FortiGateIPAddress",
    "FortiGateInterface",
    "FortiGateNeighbor",
    "FortiGateRESTTransport",
    "FortiGateVDOM",
]
