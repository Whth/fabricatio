"""``GenerateControlNetImage`` action — image generation with ControlNet conditioning."""

from pathlib import Path

from pydantic import Field

from fabricatio_comfyui.actions.generate import GenerateImage

__all__ = ["GenerateControlNetImage"]


class GenerateControlNetImage(GenerateImage):
    """Generate an image via ComfyUI with ControlNet conditioning."""

    controlnet_model: str
    """ControlNet model filename on the server."""

    controlnet_image: str | Path
    """ControlNet reference image: a server-side input name or a local file uploaded first."""

    controlnet_strength: float = Field(default=1.0, ge=0)
    """ControlNet application strength (must be non-negative)."""
