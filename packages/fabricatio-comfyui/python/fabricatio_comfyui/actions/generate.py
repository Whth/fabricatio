"""``GenerateImage`` action — high-level image generation step."""

from pathlib import Path
from typing import get_type_hints

from fabricatio_core.models.action import Action

from fabricatio_comfyui.capabilities.comfyui import UseComfyUI
from fabricatio_comfyui.models.kwargs_types import GenerateKwargs
from fabricatio_comfyui.models.resolution import Prop

__all__ = ["GenerateImage"]

_GENERATE_KNOBS = frozenset(get_type_hints(GenerateKwargs))


class GenerateImage(Action, UseComfyUI):
    """Generate an image via ComfyUI from typed knobs (no workflow graphs)."""

    output_key: str = "comfyui_result"
    prompt: str
    """Positive prompt text."""

    negative_prompt: str | None = None
    """Optional negative prompt text."""

    prop: Prop | None = None
    """Aspect-ratio preset (e.g. ``Prop.prop_16_9``); ``None`` keeps the template’s canvas ratio."""

    mp: float | None = None
    """Megapixel budget of the finished image (``1.0`` = 1,000,000 pixels); ``None`` keeps the template’s canvas area."""

    seed: int | None = None
    """Sampler seed; ``None`` keeps the bundled template’s seed."""

    steps: int | None = None
    """Sampler step count."""

    cfg: float | None = None
    """Classifier-free guidance scale."""

    checkpoint: str | None = None
    """Checkpoint filename on the server; falls back to config, then the bundled template’s checkpoint."""

    download_dir: str | Path | None = None
    """Output directory; resolves per-call → scoped config → :data:`comfyui_config.download_dir`.

    Inherited from :class:`~fabricatio_comfyui.models.comfyui.ComfyUIScopedConfig`.
    """

    timeout: float | None = None
    """Maximum seconds to wait for completion; ``None`` falls back to :data:`comfyui_config.timeout`."""

    def _kwargs(self, **extra: object) -> GenerateKwargs:
        """Build the shared generation kwargs; *extra* adds or overrides knobs."""
        knobs = {name: value for name, value in dict(self).items() if name in _GENERATE_KNOBS}
        return GenerateKwargs(**knobs | extra)

    async def _execute(self, **_cxt: object) -> Path | None:
        return await self.generate_image(prompt=self.prompt, download_dir=self.download_dir, **self._kwargs())
