"""ControlNet request specification for the bundled ComfyUI workflows.

``ControlNetSpec`` is the shared, transport-neutral description of one
ControlNet pass: the server-side model filename, reference image, and the
strength/percent window handed to ComfyUI's ``ControlNetApplyAdvanced``
node.  Every field is optional so the same spec can drive partial patches
(e.g. only changing strength) as well as the bundled graphs' full
ControlNet insertion.
"""

from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = ["ControlNetSpec"]


class ControlNetSpec(BaseModel):
    """Configuration of one ControlNet pass: model, image, strength, and window."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    model: str | None = None
    """Server-side ControlNet model filename (``ControlNetLoader.control_net_name``)."""

    image: str | Path | None = None
    """Reference image: a server-side input name (``str``) or a local file (``Path``).

    Bundled graphs require a server-side name; the client uploads local
    paths first and passes the resulting name here.
    """

    strength: float | None = Field(default=None, ge=0)
    """ControlNet application strength (``ControlNetApplyAdvanced.strength``)."""

    start_percent: float | None = Field(default=None, ge=0, le=1)
    """Start of the control window as a fraction of sampling (``0.0``..``1.0``)."""

    end_percent: float | None = Field(default=None, ge=0, le=1)
    """End of the control window as a fraction of sampling (``0.0``..``1.0``)."""

    @model_validator(mode="after")
    def _validate_percent_order(self) -> Self:
        """Reject a control window whose start lies after its end."""
        if self.start_percent is not None and self.end_percent is not None and self.start_percent > self.end_percent:
            raise ValueError(f"start_percent ({self.start_percent}) must not exceed end_percent ({self.end_percent})")
        return self

    @property
    def is_empty(self) -> bool:
        """Whether no ControlNet field is set."""
        return (
            self.model is None
            and self.image is None
            and self.strength is None
            and self.start_percent is None
            and self.end_percent is None
        )
