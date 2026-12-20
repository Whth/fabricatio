"""TypedDict keyword-argument specifications for ComfyUI client methods."""

from pathlib import Path
from typing import TypedDict

from fabricatio_comfyui.models.graph import LoraSpec
from fabricatio_comfyui.models.resolution import Prop


class ControlNetKwargs(TypedDict, total=False):
    """ControlNet knobs accepted by ComfyUI generation methods."""

    controlnet_model: str | None
    """ControlNet model filename on the server."""

    controlnet_image: str | Path | None
    """Reference image: a server-side input name or a local file uploaded first."""

    controlnet_strength: float | None
    """ControlNet application strength (must be non-negative)."""


class SharedTemplateKwargs(ControlNetKwargs, total=False):
    """Workflow-template knobs shared by every template-driven generation call."""

    negative_prompt: str | None
    """Optional negative prompt text."""

    mp: float | None
    """Megapixel budget of the finished image (``1.0`` = 1,000,000 pixels); ``None`` keeps the template’s own sizing."""

    seed: int | None
    """Sampler seed; ``None`` keeps the bundled template’s seed."""

    steps: int | None
    """Sampler step count."""

    cfg: float | None
    """Classifier-free guidance scale."""

    checkpoint: str | None
    """Checkpoint filename on the server; falls back to config, then the bundled template."""

    loras: list[LoraSpec] | None
    """LoRAs chained into the generation; each names a server-side file and a strength."""


class TemplateKwargs(SharedTemplateKwargs, total=False):
    """Workflow-template knobs accepted directly by :meth:`ComfyUIClientBase.generate`."""

    prop: Prop | None
    """Aspect-ratio preset (e.g. :attr:`Prop.prop_16_9`); ``None`` keeps the template’s canvas ratio."""


class Img2ImgKwargs(SharedTemplateKwargs, total=False):
    """Workflow-template knobs accepted by :meth:`ComfyUIClientBase.generate_img2img`."""

    denoise: float | None
    """KSampler-style denoise of the sampling pass (``1.0`` resamples from pure noise); ``None`` keeps the template’s start step."""


class Img2ImgGenerateKwargs(Img2ImgKwargs, total=False):
    """High-level refinement knobs for :func:`fabricatio_comfyui.api.generate_img2img`."""

    timeout: float | None
    """Maximum seconds to wait for completion; ``None`` falls back to :data:`comfyui_config.timeout`."""


class GenerateKwargs(TemplateKwargs, total=False):
    """High-level generation knobs for :func:`fabricatio_comfyui.api.generate_image`."""

    timeout: float | None
    """Maximum seconds to wait for completion; ``None`` falls back to :data:`comfyui_config.timeout`."""


class PollKwargs(TypedDict, total=False):
    """Keyword arguments for :meth:`ComfyUIClientBase.wait_for_completion`."""

    poll_interval: float
    """Seconds between history polls (default 1.0)."""

    timeout: float | None
    """Maximum seconds before raising ``TimeoutError``."""


class ViewImageKwargs(TypedDict, total=False):
    """Keyword arguments for :meth:`ComfyUIClientBase.get_image`."""

    subfolder: str
    """Subfolder within the image type directory."""

    image_type: str
    """Directory type: ``output``, ``input``, or ``temp``."""


class UploadKwargs(TypedDict, total=False):
    """Keyword arguments for :meth:`ComfyUIClientBase.upload_image`."""

    image_type: str
    """Target directory: ``input`` or ``temp``."""

    overwrite: bool
    """Whether to overwrite an existing file with the same name."""
