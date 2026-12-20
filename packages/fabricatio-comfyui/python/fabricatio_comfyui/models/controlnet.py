"""ControlNet request specification for the bundled ComfyUI workflows."""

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
        if self.start_percent is not None and self.end_percent is not None and self.start_percent > self.end_percent:
            raise ValueError(f"start_percent ({self.start_percent}) must not exceed end_percent ({self.end_percent})")
        return self

    @classmethod
    def from_kwargs(
        cls,
        *,
        controlnet_model: str | None = None,
        controlnet_image: str | Path | None = None,
        controlnet_strength: float | None = None,
        **_ignored: object,
    ) -> Self | None:
        """Instantiate from ControlNet kwargs; ``None`` when every knob is unset."""
        spec = cls(model=controlnet_model, image=controlnet_image, strength=controlnet_strength)
        return None if spec.is_empty else spec

    @property
    def is_empty(self) -> bool:
        """Whether no ControlNet field is set."""
        return all(v is None for v in (self.model, self.image, self.strength, self.start_percent, self.end_percent))
