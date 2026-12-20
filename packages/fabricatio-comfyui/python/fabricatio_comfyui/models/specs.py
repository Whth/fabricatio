"""Propose-able image-generation specifications."""

from fabricatio_core.models.generic import SketchedAble
from pydantic import Field

from fabricatio_comfyui.models.resolution import Prop

__all__ = ["SketchSpec"]


class SketchSpec(SketchedAble):
    """A complete image-generation instruction, fillable in one proposal."""

    prompt: str
    """The image-generation prompt (positive prompt), in English."""

    negative_prompt: str = ""
    """What the image must avoid; empty when nothing is excluded."""

    mp: float | None = Field(default=None, gt=0)
    """Megapixel budget of the latent canvas (``1.0`` = 1,000,000 pixels).

    Pick a budget that fits the subject’s detail; ``None`` falls back to
    :data:`fabricatio_comfyui.config.comfyui_config.mp`, then the active
    template’s canvas area.
    """

    prop: Prop | None = None
    """Aspect-ratio preset of the canvas; ``None`` keeps the fallback ratio.

    Accepts member names (the enum values, e.g. ``“prop_16_9”``), coerced natively.
    Choose the preset that fits the composition; ``None`` falls back to
    the config/template canvas ratio.
    """
