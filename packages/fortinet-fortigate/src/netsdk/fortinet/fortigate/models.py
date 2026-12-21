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
    """

    #: Firmware build number, e.g. 3744.
    build: int | None = Field(default=None, ge=0)
    #: Model code as reported, e.g. "FGT100F".
    model_code: str | None = None
    #: e.g. "FortiGate".
    model_name: str = Field(min_length=1)
    #: e.g. "100F".
    model_number: str = Field(min_length=1)
