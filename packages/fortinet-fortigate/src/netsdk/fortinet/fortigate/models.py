"""FortiGate models: core models plus what FortiOS reports on top."""

from pydantic import Field

from netsdk.core import Facts


class FortiGateFacts(Facts):
    """Facts plus what `monitor/system/status` adds.

    Describes the unit the session is connected to: in an HA cluster, the
    primary (it moves on failover, as with switch stacks, D51). `model` is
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
