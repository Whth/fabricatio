"""Concrete bundled workflow templates."""
# ruff: noqa: RUF002

from math import sqrt
from typing import Self

from fabricatio_comfyui.models.graph.base import BasePromptedGraph
from fabricatio_comfyui.models.graph.nodes import RewireField
from fabricatio_comfyui.models.graph.nodes_img2img import (
    Img2ImgDecodeNode,
    Img2ImgPreviewNode,
    Img2ImgSamplerNode,
    Img2ImgUpscaleNode,
    LoadImageNode,
)
from fabricatio_comfyui.models.graph.nodes_txt2img import (
    EmptyLatentNode,
    ImageScaleByNode,
    KSamplerAdvancedNode,
    PreviewImageNode,
    RefineDecodeNode,
    RefineSamplerNode,
    SimpleDecodeNode,
    SimplePreviewNode,
    SimpleSamplerNode,
    VAEDecodeNode,
    VAEEncodeNode,
)


class BaseTxt2ImgGraph(BasePromptedGraph):
    """Shared node set and generation knobs of every bundled txt2img template."""

    latent: EmptyLatentNode
    """Empty latent canvas node."""

    def output_scale(self) -> float:
        """Linear factor between this template’s latent canvas and its finished image."""
        return 1.0

    def with_resolution(self, *, width: int | None = None, height: int | None = None) -> Self:
        """Set the latent canvas width/height; return *self* for chaining."""
        if width is not None:
            self.latent.inputs.width = width
        if height is not None:
            self.latent.inputs.height = height
        return self


class GraphSimple(BaseTxt2ImgGraph):
    """The single-pass txt2img graph — no upscale, no refine."""

    decode: SimpleDecodeNode
    """Decode node feeding the preview directly."""

    preview: SimplePreviewNode
    """Preview image node."""

    sampler_base: SimpleSamplerNode
    """The sole sampler pass."""

    def sampler_fields(self) -> tuple[RewireField, ...]:
        """Return the single sampler pass of the low-res template."""
        return (RewireField.sampler_base,)


class Graph(BaseTxt2ImgGraph):
    """The bundled txt2img → upscale → refine graph, initialised in Python."""

    decode: VAEDecodeNode
    """Base-pass decode feeding the upscaler."""

    encode: VAEEncodeNode
    """Re-encode of the upscaled image for the refine pass."""

    refine_decode: RefineDecodeNode
    """Refine-pass decode node."""

    preview: PreviewImageNode
    """Preview image node."""

    upscale: ImageScaleByNode
    """Upscale step node."""

    sampler_base: KSamplerAdvancedNode
    """Base-pass sampler node."""

    sampler_refine: RefineSamplerNode
    """Refine-pass sampler node."""

    def sampler_fields(self) -> tuple[RewireField, ...]:
        """Return both sampler passes of the high-res template."""
        return RewireField.sampler_base, RewireField.sampler_refine

    def output_scale(self) -> float:
        """Return the upscale factor this template applies before its refine pass."""
        return self.upscale.inputs.scale_by


class GraphImg2Img(BasePromptedGraph):
    """The bundled img2img graph — upscale an input image, then refine it."""

    load_image: LoadImageNode
    """Input image node (server-side input directory)."""

    upscale: Img2ImgUpscaleNode
    """Scale of the input image toward the megapixel budget."""

    encode: VAEEncodeNode
    """Encode of the upscaled image for the sampling pass."""

    sampler: Img2ImgSamplerNode
    """The sole sampler pass."""

    decode: Img2ImgDecodeNode
    """Decode node feeding the preview."""

    preview: Img2ImgPreviewNode
    """Preview image node."""

    def sampler_fields(self) -> tuple[RewireField, ...]:
        """Return the single sampler pass of the img2img template."""
        return (RewireField.sampler,)

    def output_scale(self) -> float:
        """Return the upscale factor this template applies to the input image."""
        return self.upscale.inputs.scale_by

    def with_image(self, image: str) -> Self:
        """Set the server-side input filename; return *self* for chaining."""
        self.load_image.inputs.image = image
        return self

    def with_target_mp(self, mp: float, *, image_size: tuple[int, int]) -> Self:
        """Scale the input image so the finished image lands at the *mp* budget."""
        width, height = image_size
        if mp <= 0:
            raise ValueError(f"mp must be positive, got {mp}")
        if width <= 0 or height <= 0:
            raise ValueError(f"image_size must be positive, got {(width, height)}")
        self.upscale.inputs.scale_by = sqrt(mp * 1_000_000 / (width * height))
        return self

    def with_denoise(self, denoise: float) -> Self:
        """Express the pass as a KSampler-style *denoise*; return *self* for chaining."""
        if not 0.0 < denoise <= 1.0:
            raise ValueError(f"denoise must be within (0.0, 1.0], got {denoise}")
        self.sampler.inputs.start_at_step = round(self.sampler.inputs.steps * (1.0 - denoise))
        return self
