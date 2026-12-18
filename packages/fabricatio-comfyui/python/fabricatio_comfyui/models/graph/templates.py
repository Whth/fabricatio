"""Concrete bundled workflow templates.

``BaseTxt2ImgGraph`` adds the latent canvas + resolution knob shared by
the txt2img templates; ``GraphSimple`` is the single-pass template,
``Graph`` the txt2img → upscale → refine template, and ``GraphImg2Img``
the img2img counterpart.
"""

from math import sqrt
from typing import ClassVar, Self

from fabricatio_comfyui.models.graph.base import BasePromptedGraph
from fabricatio_comfyui.models.graph.nodes import NodeRef, RewireField
from fabricatio_comfyui.models.graph.nodes_img2img import (
    Img2ImgDecodeNode,
    Img2ImgPreviewNode,
    Img2ImgSamplerNode,
    Img2ImgUpscaleNode,
    LoadImageNode,
)
from fabricatio_comfyui.models.graph.nodes_txt2img import (
    CheckpointLoaderNode,
    EmptyLatentNode,
    ImageScaleByNode,
    KSamplerAdvancedNode,
    NegativePromptNode,
    PositivePromptNode,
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
    """Shared node set and generation knobs of every bundled txt2img template.

    A txt2img template samples from an :class:`EmptyLatentImage` canvas:
    the field is typed (and sized) here so a subclass can only narrow it,
    and the canvas knob lives beside it.  Everything the img2img template
    shares — loader, prompts, sampler knobs — lives on
    :class:`BasePromptedGraph`.
    """

    latent: EmptyLatentNode
    """Empty latent canvas node."""

    def output_scale(self) -> float:
        """Linear factor between this template's latent canvas and its finished image.

        ``1.0`` means the latent *is* the output; a template that upscales
        before its final pass overrides this so :func:`resolve_canvas` can
        size the base canvas for a megapixel budget of the *finished* image.
        """
        return 1.0

    def with_resolution(self, *, width: int | None = None, height: int | None = None) -> Self:
        """Set the latent canvas width/height; return *self* for chaining."""
        if width is not None:
            self.latent.inputs.width = width
        if height is not None:
            self.latent.inputs.height = height
        return self


class GraphSimple(BaseTxt2ImgGraph):
    """The single-pass txt2img graph — no upscale, no refine.

    One sampler pass decodes straight to the preview, so the finished
    image is exactly the latent canvas: ``mp`` / ``prop`` size it without
    the ``scale**2`` division the high-res template needs.
    """

    model_source: ClassVar[NodeRef] = NodeRef.first("loader")
    clip_source: ClassVar[NodeRef] = NodeRef.second("loader")
    clip_inputs: ClassVar[tuple[RewireField, ...]] = (RewireField.positive, RewireField.negative)

    decode: SimpleDecodeNode
    """Decode node feeding the preview directly."""

    preview: SimplePreviewNode
    """Preview image node."""

    sampler_base: SimpleSamplerNode
    """The sole sampler pass."""

    def sampler_fields(self) -> tuple[RewireField, ...]:
        """Return the single sampler pass of the low-res template."""
        return (RewireField.sampler_base,)

    @classmethod
    def default(cls) -> Self:
        """Assemble the single-pass template from each node class's own default.

        Generation knobs (prompt, size, sampler, checkpoint) are
        overridden per request by the client via the ``with_*`` builders.
        """
        return cls(
            loader=CheckpointLoaderNode.default(),
            latent=EmptyLatentNode.default(),
            positive=PositivePromptNode.default(),
            negative=NegativePromptNode.default(),
            decode=SimpleDecodeNode.default(),
            preview=SimplePreviewNode.default(),
            sampler_base=SimpleSamplerNode.default(),
        )


class Graph(BaseTxt2ImgGraph):
    """The bundled txt2img → upscale → refine graph, initialised in Python.

    ComfyUI node IDs are arbitrary unique strings, so the Python field
    names double as the wire node IDs — no numeric aliases anywhere.
    :meth:`to_api` produces the exact ComfyUI API-format payload for
    ``POST /prompt``.
    """

    model_source: ClassVar[NodeRef] = NodeRef.first("loader")
    clip_source: ClassVar[NodeRef] = NodeRef.second("loader")
    clip_inputs: ClassVar[tuple[RewireField, ...]] = (RewireField.positive, RewireField.negative)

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

    @classmethod
    def default(cls) -> Self:
        """Assemble the bundled template from each node class's own default.

        Generation knobs (prompt, size, sampler, checkpoint) are
        overridden per request by the client via the ``with_*`` builders.
        """
        return cls(
            loader=CheckpointLoaderNode.default(),
            latent=EmptyLatentNode.default(),
            positive=PositivePromptNode.default(),
            negative=NegativePromptNode.default(),
            decode=VAEDecodeNode.default(),
            encode=VAEEncodeNode.default(),
            refine_decode=RefineDecodeNode.default(),
            preview=PreviewImageNode.default(),
            upscale=ImageScaleByNode.default(),
            sampler_base=KSamplerAdvancedNode.default(),
            sampler_refine=RefineSamplerNode.default(),
        )


class GraphImg2Img(BasePromptedGraph):
    """The bundled img2img graph — upscale an input image, then refine it.

    The img2img counterpart of :class:`Graph`: instead of sampling an
    empty latent, a server-side image is scaled toward the megapixel
    budget, encoded, and resampled at partial denoise on the highres
    template's refine schedule (``er_sde`` over ``karras``).  There is no
    latent canvas — the input image *is* the canvas — so a prompt-shaped
    aspect preset has no meaning here and the megapixel budget is applied
    as an :class:`ImageScaleBy` factor via :meth:`with_target_mp`.

    ComfyUI node IDs are arbitrary unique strings, so the Python field
    names double as the wire node IDs — no numeric aliases anywhere.
    :meth:`to_api` produces the exact ComfyUI API-format payload for
    ``POST /prompt``.
    """

    model_source: ClassVar[NodeRef] = NodeRef.first("loader")
    clip_source: ClassVar[NodeRef] = NodeRef.second("loader")
    clip_inputs: ClassVar[tuple[RewireField, ...]] = (RewireField.positive, RewireField.negative)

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
        """Scale the input image so the finished image lands at the *mp* budget.

        The factor depends on the input's own pixel count, which only the
        caller knows (the file may not even exist on this machine), so
        *image_size* is required.  :class:`ImageScaleBy` scales freely —
        the result is not snapped to the latent grid.
        """
        width, height = image_size
        if mp <= 0:
            raise ValueError(f"mp must be positive, got {mp}")
        if width <= 0 or height <= 0:
            raise ValueError(f"image_size must be positive, got {(width, height)}")
        self.upscale.inputs.scale_by = sqrt(mp * 1_000_000 / (width * height))
        return self

    def with_denoise(self, denoise: float) -> Self:
        """Express the pass as a KSampler-style *denoise*; return *self* for chaining.

        ``KSamplerAdvanced`` has no ``denoise`` input: the community
        convention maps ``denoise`` *d* over *N* steps to a start at step
        ``round(N * (1 - d))``.  Apply this AFTER :meth:`with_sampler` —
        the mapping uses the current step count.  ``1.0`` resamples the
        image from pure noise (the bundled refine pass's behaviour);
        smaller values preserve more of the input.
        """
        if not 0.0 < denoise <= 1.0:
            raise ValueError(f"denoise must be within (0.0, 1.0], got {denoise}")
        self.sampler.inputs.start_at_step = round(self.sampler.inputs.steps * (1.0 - denoise))
        return self

    @classmethod
    def default(cls) -> Self:
        """Assemble the img2img template from each node class's own default.

        The image filename is a placeholder that MUST be overridden — the
        client does so from the uploaded file on every call.
        """
        return cls(
            loader=CheckpointLoaderNode.default(),
            positive=PositivePromptNode.default(),
            negative=NegativePromptNode.default(),
            load_image=LoadImageNode.default(),
            upscale=Img2ImgUpscaleNode.default(),
            encode=VAEEncodeNode.default(),
            sampler=Img2ImgSamplerNode.default(),
            decode=Img2ImgDecodeNode.default(),
            preview=Img2ImgPreviewNode.default(),
        )
