"""``GenerateControlNetImage`` action — image generation with ControlNet conditioning.

Use as a step inside a :class:`fabricatio_core.WorkFlow`::

    GenerateControlNetWorkflow = WorkFlow(
        name="ComfyUI ControlNet Generate",
        steps=(
            GenerateControlNetImage(
                prompt="masterpiece, best quality",
                controlnet_model="openpose.safetensors",
                controlnet_image="pose.png",
            ),
        ),
    )
"""

from pathlib import Path

from pydantic import Field

from fabricatio_comfyui.actions.generate import GenerateImage
from fabricatio_comfyui.models.kwargs_types import GenerateKwargs

__all__ = ["GenerateControlNetImage"]


class GenerateControlNetImage(GenerateImage):
    """Generate an image via ComfyUI with ControlNet conditioning.

    Adds ControlNet knobs to :class:`GenerateImage`; every other field and
    behaviour is inherited.  See :meth:`UseComfyUI.generate_image` for full
    parameter documentation.
    """

    controlnet_model: str
    """ControlNet model filename on the server."""

    controlnet_image: str | Path
    """ControlNet reference image: a server-side input name or a local file uploaded first."""

    controlnet_strength: float = Field(default=1.0, ge=0)
    """ControlNet application strength (must be non-negative)."""

    async def _execute(self, **_cxt: object) -> Path | None:
        """Run :meth:`UseComfyUI.generate_image` with this action's fields."""
        return await self.generate_image(
            prompt=self.prompt,
            download_dir=self.download_dir,
            **GenerateKwargs(
                negative_prompt=self.negative_prompt,
                prop=self.prop,
                mp=self.mp,
                seed=self.seed,
                steps=self.steps,
                cfg=self.cfg,
                checkpoint=self.checkpoint,
                controlnet_model=self.controlnet_model,
                controlnet_image=self.controlnet_image,
                controlnet_strength=self.controlnet_strength,
                timeout=self.timeout,
            ),
        )
