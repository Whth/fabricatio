"""ControlNet resolution and reference-image upload for the ComfyUI client."""

from pathlib import Path

from fabricatio_core.utils import first_available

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
        model = first_available((kwargs.get("controlnet_model"), cnf.controlnet_model), raise_exception=False)
        image = first_available((kwargs.get("controlnet_image"), cnf.controlnet_image), raise_exception=False)
        strength = first_available((kwargs.get("controlnet_strength"), cnf.controlnet_strength), raise_exception=False)
        if model is None and image is None and strength is None:
            return None
        return ControlNetSpec(model=model, image=image, strength=strength)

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
