"""Capability protocols: what a device can be asked for.

Consumers check support with `isinstance(device, SupportsFacts)` instead of
knowing every device class. Each getter has a `_raw()` twin (D4) returning
the unparsed output keyed by the command or endpoint it came from.
"""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from netsdk.core.models import (
    VLAN,
    Facts,
    Interface,
    InventoryItem,
    IPAddress,
    Neighbor,
    StackMember,
    Switchport,
)


@runtime_checkable
class SupportsFacts(Protocol):
    def get_facts(self) -> Facts: ...

    def get_facts_raw(self) -> dict[str, str]: ...


@runtime_checkable
class SupportsInterfaces(Protocol):
    def get_interfaces(self) -> Sequence[Interface]: ...

    def get_interfaces_raw(self) -> dict[str, str]: ...


@runtime_checkable
class SupportsIPAddresses(Protocol):
    def get_ip_addresses(self) -> Sequence[IPAddress]: ...

    def get_ip_addresses_raw(self) -> dict[str, str]: ...


@runtime_checkable
class SupportsVLANs(Protocol):
    def get_vlans(self) -> Sequence[VLAN]: ...

    def get_vlans_raw(self) -> dict[str, str]: ...


@runtime_checkable
class SupportsInventory(Protocol):
    def get_inventory(self) -> Sequence[InventoryItem]: ...

    def get_inventory_raw(self) -> dict[str, str]: ...


@runtime_checkable
class SupportsNeighbors(Protocol):
    def get_neighbors(self) -> Sequence[Neighbor]: ...

    def get_neighbors_raw(self) -> dict[str, str]: ...


@runtime_checkable
class SupportsSwitchports(Protocol):
    def get_switchports(self) -> Sequence[Switchport]: ...

    def get_switchports_raw(self) -> dict[str, str]: ...


@runtime_checkable
class SupportsStackMembers(Protocol):
    def get_stack_members(self) -> Sequence[StackMember]: ...

    def get_stack_members_raw(self) -> dict[str, str]: ...
