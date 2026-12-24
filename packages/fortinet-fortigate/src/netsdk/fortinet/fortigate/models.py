"""FortiGate models: core models plus what FortiOS reports on top."""

from pydantic import Field

from netsdk.core import LAG, Facts, Interface, IPAddress, LAGMember, Neighbor, NetSDKModel


class FortiGateFacts(Facts):
    """Facts plus what `monitor/system/status` adds.

    Describes the unit the session is connected to: in an HA cluster that
    is the primary through the cluster address, or whichever unit was
    reached directly (`get_ha_members()` says which). `model` is
    `model_name` and `model_number` joined with a hyphen, as FortiOS prints
    it (`FortiGate-100F`); the raw pieces are kept. `uptime` is None: this
    endpoint doesn't report it.

    `virtual` is True for a FortiGate-VM, False for hardware: the serial and
    model code start with `FGVM` and the model number with `VM` on VMs
    (live: `FGVMAZ`, `VM64-AZURE`), none of them on hardware. None, with a
    warning, when they disagree: a VM is never reported as hardware by guess.
    """

    #: Firmware build number, e.g. 3744.
    build: int | None = Field(default=None, ge=0)
    #: Model code as reported, e.g. "FGT100F".
    model_code: str | None = None
    #: e.g. "FortiGate".
    model_name: str = Field(min_length=1)
    #: e.g. "100F", "VM64-AZURE".
    model_number: str = Field(min_length=1)
    #: FortiGate-VM (True) or hardware (False); None when the signals disagree.
    virtual: bool | None = None


class FortiGateHAMember(NetSDKModel):
    """One unit of an HA cluster, as `monitor/system/ha-peer` lists it.

    The list includes the unit the session reached (`local`).
    """

    serial_number: str = Field(min_length=1)
    hostname: str = Field(min_length=1)
    #: HA priority as configured.
    priority: int | None = None
    #: Virtual cluster the entry belongs to (0 without virtual clustering).
    vcluster_id: int | None = None
    #: The cluster's primary unit.
    primary: bool
    #: The unit this session is connected to.
    local: bool


class FortiGateInterface(Interface):
    """Interface plus what FortiOS adds (D58).

    Configuration from `cmdb/system/interface`; `oper_up`, MAC, and speed
    and duplex of an up link from `monitor/system/interface`. Interfaces
    the monitor doesn't list (tunnels) have `oper_up` None and no MAC.
    """

    #: VDOM the interface belongs to.
    vdom: str = Field(min_length=1)
    #: As configured: "physical", "vlan", "aggregate", "tunnel", "loopback", ...
    type: str | None = None
    alias: str | None = None
    #: "lan", "wan", "dmz", "undefined".
    role: str | None = None
    #: 802.1Q ID of a VLAN interface.
    vlan_id: int | None = Field(default=None, ge=1, le=4094)
    #: Interface a VLAN interface rides on.
    parent: str | None = None
    #: Speed setting as configured: "auto", "10000full", ...
    configured_speed: str | None = None
    #: Hardware or software switch this interface is a member of, by the
    #: switch interface's name (type "hard-switch" or "switch"); None when it
    #: is in neither.
    switch: str | None = None


class FortiGateIPAddress(IPAddress):
    """IPAddress plus the VDOM and addressing mode (D59).

    `vrf` is the interface's VRF number as a string, None for VRF 0 (the
    default table); VDOMs are separate, in `vdom`. Static interfaces report
    their configured addresses; DHCP and PPPoE interfaces the address they
    currently have, from the monitor.

    An interface with an HA management address has a second record that is
    not `secondary`; tell them apart by `ha_management`.
    """

    vdom: str = Field(min_length=1)
    #: Interface addressing mode as configured: "static", "dhcp", "pppoe".
    mode: str | None = None
    #: The interface's HA management address (`management-ip`): this unit's
    #: own, different on each unit of a cluster. The interface's normal
    #: address is shared by all units (D59).
    ha_management: bool = False


class FortiGateAggregateMember(LAGMember):
    """Aggregate member (D60). `bundled` is None: FortiOS doesn't say."""

    #: The member port's link, from the monitor; None when it isn't listed.
    link_up: bool | None = None


class FortiGateAggregate(LAG):
    """An aggregate (802.3ad) or redundant (active-backup) interface (D60).

    `oper_up` is derived: up when at least `min_links` members have link up
    (one for redundant interfaces), as FortiOS decides; the monitor doesn't
    report aggregates themselves.
    """

    vdom: str = Field(min_length=1)
    #: "aggregate" or "redundant".
    type: str
    #: As configured: "active", "passive", "static"; None on redundant ones.
    lacp_mode: str | None = None
    min_links: int = Field(default=1, ge=1)
    members: tuple[FortiGateAggregateMember, ...] = ()


class FortiGateVDOM(NetSDKModel):
    """One VDOM as `cmdb/system/vdom` lists it (D61). NetBox: a virtual
    device context of the FortiGate."""

    name: str = Field(min_length=1)
    short_name: str | None = None
    #: "traffic", "admin", "lan-extension" (FortiOS 7.2+); None when not reported.
    vdom_type: str | None = None
    #: Virtual cluster the VDOM belongs to (HA virtual clustering).
    vcluster_id: int | None = None


class FortiGateNeighbor(Neighbor):
    """LLDP neighbor plus the VDOM it was learned in (D62)."""

    vdom: str = Field(min_length=1)
