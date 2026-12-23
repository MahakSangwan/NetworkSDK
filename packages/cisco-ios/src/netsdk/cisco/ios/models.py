"""IOS-specific models."""

from ipaddress import IPv4Address, IPv6Address
from typing import Literal

from pydantic import Field

from netsdk.core import (
    VLAN,
    Duplex,
    Facts,
    FHRPGroup,
    Interface,
    MacAddress,
    Neighbor,
    NetSDKModel,
    StackMember,
    Switchport,
)

VTPMode = Literal["server", "primary server", "client", "transparent", "off"]


class IOSFacts(Facts):
    """Facts plus what IOS `show version` adds. Extras are None when absent."""

    #: Image family in parentheses on the version line, e.g. "C2960X-UNIVERSALK9-M".
    software_image: str | None = None
    #: Booted image path without the filesystem prefix, e.g. "/c2960x-....bin".
    running_image: str | None = None
    config_register: str | None = None
    reload_reason: str | None = None


class IOSInterface(Interface):
    """Interface plus what IOS `show interfaces` adds. Extras are None when absent."""

    #: Always reported on this OS (core allows None for other vendors, D58).
    oper_up: bool

    #: State as printed, e.g. "up", "down", "administratively down", "reset".
    link_status: str
    #: Line protocol as printed, e.g. "up (connected)", "down (err-disabled)".
    protocol_status: str
    #: e.g. "Gigabit Ethernet", "EtherSVI", "Loopback".
    hardware_type: str | None = None
    #: e.g. "10/100/1000BaseTX", "Not Present".
    media_type: str | None = None
    burned_in_address: MacAddress | None = None
    #: Configured bandwidth (`BW`) in kbit/s; the routing-metric figure, not link speed.
    bandwidth: int | None = None


class IOSVLAN(VLAN):
    """VLAN plus its IOS status string."""

    #: As printed: "active", "act/lshut", "act/unsup", "suspended", ...
    status: str


class IOSVTPStatus(NetSDKModel):
    """VTP state from `show vtp status`, VLAN feature only (VTP v3 MST is skipped).

    Cisco-only, so it has no core model. Optional fields are None when this
    VTP version or IOS release doesn't print them. The MD5 digest is left out:
    Genie returns its bytes sorted, which makes it useless.
    """

    #: VTP version running.
    version: int = Field(ge=1, le=3)
    #: Highest version the device supports ("1 to 3", "VTP2 capable").
    max_version: int | None = Field(default=None, ge=1, le=3)
    #: None when no domain is set (printed blank or as "<>").
    domain_name: str | None = None
    mode: VTPMode
    configuration_revision: int = Field(ge=0)
    #: "Number of existing VLANs"; extended VLANs are counted separately on v3.
    vlan_count: int = Field(ge=0)
    extended_vlan_count: int | None = Field(default=None, ge=0)
    #: "Maximum VLANs supported locally"; v3 clients don't print it.
    max_vlans: int | None = Field(default=None, ge=0)
    pruning_enabled: bool
    traps_enabled: bool
    #: v3: this device's VTP ID.
    device_id: MacAddress | None = None
    #: v3: the primary server of the VLAN database, as printed.
    primary_id: MacAddress | None = None
    primary_description: str | None = None
    #: v1/v2: who last changed the VLAN database; None when printed as 0.0.0.0.
    last_modified_by: IPv4Address | None = None
    #: As printed, e.g. "12-5-17 09:35:46": the date order varies and there is
    #: no timezone, so it is not converted (D28).
    last_modified_at: str | None = None
    #: v1/v2 server: the address this device sends updates from, and its interface.
    updater_id: IPv4Address | None = None
    updater_interface: str | None = None


class IOSSwitchport(Switchport):
    """Switchport plus what IOS `show interfaces switchport` adds."""

    #: As printed: "static access", "trunk", "dynamic auto", "dynamic desirable", ...
    admin_mode: str
    #: As printed: "static access", "trunk", "down", ...; None when not printed.
    oper_mode: str | None = None
    voice_vlan: int | None = Field(default=None, ge=1, le=4094)
    #: DTP: "Negotiation of Trunking" On/Off.
    negotiation: bool | None = None
    #: Operational trunking encapsulation, e.g. "dot1q", "native".
    encapsulation: str | None = None


class IOSNeighbor(Neighbor):
    """Neighbor plus what IOS CDP/LLDP detail output adds."""

    #: CDP "Entry address(es)": where the CDP packet came from.
    entry_addresses: tuple[IPv4Address | IPv6Address, ...] = ()
    #: CDP native VLAN, or LLDP port VLAN ID, as the neighbor advertises it.
    native_vlan: int | None = None
    #: CDP only.
    duplex: Duplex | None = None


class IOSStackMember(StackMember):
    """StackMember plus what IOS `show switch` adds. Extras are None when absent."""

    #: Configured priority (`switch N priority P`), 1-15; the highest wins
    #: the master election.
    priority: int | None = None
    #: As printed: "Master"/"Member" (classic IOS), "Active"/"Standby"/"Member".
    role: str | None = None
    #: Health flag: the current state is "Ready".
    ready: bool
    #: Current state as printed, e.g. "Ready", "Version Mismatch", "Progressing".
    state: str | None = None
    mac_address: MacAddress | None = None


class IOSHSRPTrack(NetSDKModel):
    """One `Track ...` line of an HSRP group."""

    kind: Literal["object", "interface"]
    #: Track object number, or full interface name.
    target: str = Field(min_length=1)
    #: Health flag as printed ("Up", "Down"); None when the object is not
    #: configured (printed "(unknown)").
    state: str | None = None
    #: Priority lowered by this much while the object is down; None when
    #: not printed (the IOS default is 10).
    decrement: int | None = Field(default=None, ge=1, le=255)


class IOSHSRPGroup(FHRPGroup):
    """FHRPGroup plus what IOS `show standby all` adds (D54). Never the
    authentication key. Extras are None when absent.

    `virtual_addresses` is the primary virtual IP, then the secondary ones.
    """

    protocol: Literal["hsrp"] = "hsrp"
    #: HSRP version: 2 when printed `(version 2)`, otherwise 1.
    version: int = Field(ge=1, le=2)
    #: As printed: "Active", "Standby", "Listen", "Init", "Disabled", ...
    state: str | None = None
    #: Why the group is in that state, when printed in parentheses.
    state_reason: str | None = None
    #: Priority now, after tracking decrements.
    current_priority: int | None = Field(default=None, ge=0, le=255)
    #: Timers in use.
    hello_ms: int | None = Field(default=None, gt=0)
    hold_ms: int | None = Field(default=None, gt=0)
    #: Lowercased: "md5", "text". None when not printed.
    authentication: str | None = None
    #: Preempt delays in seconds (`standby N preempt delay minimum/reload/sync`).
    preempt_min_delay_s: int | None = Field(default=None, ge=0)
    preempt_reload_delay_s: int | None = Field(default=None, ge=0)
    preempt_sync_delay_s: int | None = Field(default=None, ge=0)
    #: Tracked objects and interfaces, in printed order.
    tracks: tuple[IOSHSRPTrack, ...] = ()
    #: e.g. "hsrp-Vl10-10" by default.
    name: str | None = None
    #: As printed, e.g. "default".
    name_origin: str | None = None
    #: This router's virtual MAC for the group (`Local virtual MAC address`).
    virtual_mac: MacAddress | None = None
    #: As printed, e.g. "v1 default", "v2 default".
    virtual_mac_origin: str | None = None
