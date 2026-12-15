"""netsdk SDK for Cisco IOS (classic)."""

from importlib.metadata import version

from netsdk.cisco.ios.device import CiscoIOS
from netsdk.cisco.ios.models import (
    IOSVLAN,
    IOSFacts,
    IOSHSRPGroup,
    IOSHSRPTrack,
    IOSInterface,
    IOSNeighbor,
    IOSStackMember,
    IOSSwitchport,
    IOSVTPStatus,
)
from netsdk.cisco.ios.transport import IOSSSHTransport

# From the installed package, so it always matches pyproject.toml.
__version__ = version("netsdk-cisco-ios")

__all__ = [
    "IOSVLAN",
    "CiscoIOS",
    "IOSFacts",
    "IOSHSRPGroup",
    "IOSHSRPTrack",
    "IOSInterface",
    "IOSNeighbor",
    "IOSSSHTransport",
    "IOSStackMember",
    "IOSSwitchport",
    "IOSVTPStatus",
]
