"""Core building blocks shared by netsdk device packages."""

from importlib.metadata import version

from netsdk.core.capabilities import (
    SupportsFacts,
    SupportsInterfaces,
    SupportsInventory,
    SupportsIPAddresses,
    SupportsNeighbors,
    SupportsStackMembers,
    SupportsSwitchports,
    SupportsVLANs,
)
from netsdk.core.credentials import Credentials
from netsdk.core.device import Device
from netsdk.core.exceptions import (
    AuthenticationError,
    CommandError,
    DeviceConnectionError,
    DeviceTimeoutError,
    HostKeyError,
    NetSDKError,
    NotSupportedError,
    ParseError,
    RequestNotAllowedError,
)
from netsdk.core.formats import Duplex, MacAddress
from netsdk.core.models import (
    LAG,
    VLAN,
    Facts,
    FHRPGroup,
    FHRPProtocol,
    Interface,
    InventoryItem,
    IPAddress,
    LAGMember,
    LAGProtocol,
    Neighbor,
    NeighborProtocol,
    NetSDKModel,
    StackMember,
    Switchport,
)
from netsdk.core.transports import Transport

# From the installed package, so it always matches pyproject.toml.
__version__ = version("netsdk-core")

__all__ = [
    "LAG",
    "VLAN",
    "AuthenticationError",
    "CommandError",
    "Credentials",
    "Device",
    "DeviceConnectionError",
    "DeviceTimeoutError",
    "Duplex",
    "FHRPGroup",
    "FHRPProtocol",
    "Facts",
    "HostKeyError",
    "IPAddress",
    "Interface",
    "InventoryItem",
    "LAGMember",
    "LAGProtocol",
    "MacAddress",
    "Neighbor",
    "NeighborProtocol",
    "NetSDKError",
    "NetSDKModel",
    "NotSupportedError",
    "ParseError",
    "RequestNotAllowedError",
    "StackMember",
    "SupportsFacts",
    "SupportsIPAddresses",
    "SupportsInterfaces",
    "SupportsInventory",
    "SupportsNeighbors",
    "SupportsStackMembers",
    "SupportsSwitchports",
    "SupportsVLANs",
    "Switchport",
    "Transport",
]
