"""netsdk SDK for Cisco NX-OS (standalone Nexus switches; not ACI)."""

from importlib.metadata import version

from netsdk.cisco.nxos.device import CiscoNXOS
from netsdk.cisco.nxos.models import (
    NXOSFEX,
    NXOSVLAN,
    NXOSVPC,
    NXOSFacts,
    NXOSFEXFabricPort,
    NXOSHSRPGroup,
    NXOSInterface,
    NXOSNeighbor,
    NXOSPortChannel,
    NXOSPortChannelMember,
    NXOSSwitchport,
    NXOSVPCPeerKeepalive,
    NXOSVPCPeerLink,
    NXOSVPCStatus,
    NXOSVTPStatus,
)
from netsdk.cisco.nxos.transport import NXOSSSHTransport

# From the installed package, so it always matches pyproject.toml.
__version__ = version("netsdk-cisco-nxos")

__all__ = [
    "NXOSFEX",
    "NXOSVLAN",
    "NXOSVPC",
    "CiscoNXOS",
    "NXOSFEXFabricPort",
    "NXOSFacts",
    "NXOSHSRPGroup",
    "NXOSInterface",
    "NXOSNeighbor",
    "NXOSPortChannel",
    "NXOSPortChannelMember",
    "NXOSSSHTransport",
    "NXOSSwitchport",
    "NXOSVPCPeerKeepalive",
    "NXOSVPCPeerLink",
    "NXOSVPCStatus",
    "NXOSVTPStatus",
]
