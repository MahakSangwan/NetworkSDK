# Changelog

Releases are git tags of this repo. Install every netsdk package from the
same tag (see the README). While netsdk is 0.x, all packages share one
version.

## Unreleased

### Changed

- **core, `Interface.oper_up`** is now `bool | None`: None when the device
  reports no link state for that interface (FortiGate tunnels).
  `IOSInterface` and `NXOSInterface` still declare it `bool`. Code that tests `iface.oper_up is False`
  should decide what None means for it.
- **core, `LAGMember.bundled`** is now `bool | None`: None when the device
  doesn't report whether a member is bundled (FortiGate).
  `NXOSPortChannelMember` still declares it `bool`.

### Added

- **fortinet-fortigate** (new package, REST API, D55): `get_facts()`,
  `get_ha_members()`, `get_interfaces()`, `get_ip_addresses()`, `get_aggregates()`, `get_vdoms()`, `get_neighbors()`.

## 0.1.4 (2026-12-15)

### Added

- **cisco-nxos, `get_hsrp_groups()`:** every configured HSRP group per
  interface (also `Disabled` ones): virtual IP, configured and current
  priority, preempt, version, hello and hold timers, authentication type,
  name, virtual MAC and state, with an `active` flag. New core model
  `FHRPGroup` (NetBox: FHRP group). Virtual IPs have no prefix length; take
  it from the interface's own address. The authentication key is never
  returned: `get_hsrp_groups_raw()` replaces each of its characters with
  `*` (so its length shows, not its content). Session
  logs still contain it as the switch printed it, so keep them private.
- **cisco-ios, `get_hsrp_groups()`:** the same for IOS, from
  `show standby all` (`IOSHSRPGroup`), plus secondary virtual IPs (after the
  primary in `virtual_addresses`), preempt delays and tracked objects and
  interfaces (`tracks`). Authentication type is lowercased (`md5`, `text`);
  `get_hsrp_groups_raw()` masks key strings and key-chain names with `*`.
  Tested on public sample output only: no IOS device with HSRP was available.

### Upgrading

No code changes are needed; existing getters are unchanged. Move **every**
netsdk package to `v0.1.4` together:

- uv: change `tag = "v0.1.3"` to `tag = "v0.1.4"` on each netsdk line under
  `[tool.uv.sources]`, then run
  `uv lock --upgrade-package netsdk-core --upgrade-package netsdk-cisco-ios --upgrade-package netsdk-cisco-nxos`
  and `uv sync`.
- pip: use `TAG=v0.1.4` and run the same install command with `--upgrade`,
  keeping the `netsdk-core` line. `netsdk-cisco-ios` and `netsdk-cisco-nxos`
  0.1.4 need `netsdk-core` 0.1.4 or newer.

The read-only account needs to be allowed `show hsrp` (NX-OS) and
`show standby` (IOS) where command authorization lists commands one by one.

## 0.1.3 (2026-12-09)

### Added

- **cisco-nxos, `get_vpc_status()`:** new `peer_keepalive` field
  (`NXOSVPCPeerKeepalive`): the peer-keepalive destination address, VRF,
  the interfaces keepalives are sent and received on, and the configured
  interval, timeout and hold-timeout. `None` when no destination is
  configured. The getter now sends a second command,
  `show vpc peer-keepalive | json`; `get_vpc_status_raw()` returns both.

### Upgrading

No code changes are needed; existing fields are unchanged. Move **every**
netsdk package to `v0.1.3` together:

- uv: change `tag = "v0.1.2"` to `tag = "v0.1.3"` on each netsdk line under
  `[tool.uv.sources]`, then run
  `uv lock --upgrade-package netsdk-core --upgrade-package netsdk-cisco-ios --upgrade-package netsdk-cisco-nxos`
  and `uv sync`.
- pip: use `TAG=v0.1.3` and run the same install command with `--upgrade`,
  keeping the `netsdk-core` line.

The read-only account needs to be allowed `show vpc peer-keepalive` where
command authorization lists commands one by one.

## 0.1.2 (2026-12-04)

### Added

- **cisco-ios, `get_stack_members()`:** every switch of a stack (NetBox: a
  virtual chassis member) with its switch number, model, serial number, which
  one is master, configured priority, role and state as printed, a `ready`
  flag and its MAC. A standalone stackable switch lists itself as the only
  member; routers raise `NotSupportedError`. New core model `StackMember` and
  protocol `SupportsStackMembers`.

### Changed

- **cisco-ios, `get_facts()`:** works on switch stacks instead of raising
  `NotSupportedError`. Model and serial number are the master's. Member models
  from `get_stack_members()` are the full product ID (`WS-C3750-24TS-S`);
  `Facts.model` keeps the shorter spelling `show version` prints for the
  master (`WS-C3750-24TS`), so match master and member by serial number.

### Fixed

- **All packages, `__version__`:** read from the installed package. In 0.1.1
  it still said `"0.1.0"`; the version in the package metadata was correct.

### Upgrading

No code changes are needed: `get_facts()` and every existing getter return
the same values on standalone devices. Move **every** netsdk package to
`v0.1.2` together, as for 0.1.1:

- uv: change `tag = "v0.1.1"` to `tag = "v0.1.2"` on each netsdk line under
  `[tool.uv.sources]`, then run
  `uv lock --upgrade-package netsdk-core --upgrade-package netsdk-cisco-ios --upgrade-package netsdk-cisco-nxos`
  and `uv sync`.
- pip: use `TAG=v0.1.2` and run the same install command with `--upgrade`,
  keeping the `netsdk-core` line. `netsdk-cisco-ios` 0.1.2 needs
  `netsdk-core` 0.1.2 or newer.

## 0.1.1 (2026-12-01)

### Fixed

- **cisco-ios, `get_interfaces()`:** speed and media type are read correctly
  when `show interfaces` prints a third field after the speed, as the
  management port `FastEthernet0` on Catalyst 2960S switches does
  (`Auto-duplex, Auto Speed, MII`). Before this fix, such a port logged
  `unrecognised speed 'Auto Speed, MII'`, `speed` was `None` even when the
  port had negotiated one, and `media_type` was `None`. Now `speed` is the
  negotiated speed (or `None` for auto), `media_type` is `"MII"`, and no
  warning is logged. Other interfaces are unchanged.

### Upgrading

No code changes are needed. Move **every** netsdk package to the new tag:

- uv: change `tag = "v0.1.0"` to `tag = "v0.1.1"` on each netsdk line under
  `[tool.uv.sources]`, then run
  `uv lock --upgrade-package netsdk-core --upgrade-package netsdk-cisco-ios --upgrade-package netsdk-cisco-nxos`
  and `uv sync`. Leave out the packages you don't use.
- pip: use `TAG=v0.1.1` (or the new tag in each `requirements.txt` line) and
  run the same install command with `--upgrade`, keeping the `netsdk-core`
  line.

`netsdk-core` and `netsdk-cisco-nxos` have no changes in this release; they
carry the new version only because all packages share it.

## 0.1.0 (2026-11-23)

First tagged release, a reference point for the NetBox bootstrap project.
`cisco-ios` and `cisco-nxos` getters were live-verified against real devices;
the NetBox integration itself was not yet tested.
