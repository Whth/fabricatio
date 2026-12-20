"""ControlNet resolution and reference-image upload for the ComfyUI client."""

from pathlib import Path

from fabricatio_core.utils import fallback_kwargs

from fabricatio_comfyui.clients.files import ComfyUIFiles
from fabricatio_comfyui.config import comfyui_config
from fabricatio_comfyui.models.controlnet import ControlNetSpec
from fabricatio_comfyui.models.kwargs_types import ControlNetKwargs

__all__ = ["ComfyUIControlNet"]


class ComfyUIControlNet(ComfyUIFiles):
    """Resolve ControlNet knobs and upload local reference images."""

    def _resolve_controlnet(self, kwargs: ControlNetKwargs) -> ControlNetSpec | None:
        """Resolve the ControlNet knobs from *kwargs* with config fallbacks; ``None`` when all unset."""
        cnf = comfyui_config
        return ControlNetSpec.from_kwargs(
            **fallback_kwargs(
                kwargs,
                controlnet_model=cnf.controlnet_model,
                controlnet_image=cnf.controlnet_image,
                controlnet_strength=cnf.controlnet_strength,
            )
        )

    async def _prepare_controlnet(self, kwargs: ControlNetKwargs) -> ControlNetSpec | None:
        spec = self._resolve_controlnet(kwargs)
        if spec is None:
            return None
        image = spec.image
        if isinstance(image, Path):
            uploaded = await self.upload_image(image)
            prepared = spec.model_copy(deep=True)
            prepared.image = self._input_image_name(uploaded)
            return prepared
        self._reject_ambiguous_image(image)
        return spec
