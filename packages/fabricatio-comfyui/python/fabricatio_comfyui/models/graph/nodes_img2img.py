"""Node classes of the bundled img2img template.

``LoadImage`` plus the img2img family's upscale/sampler/decode/preview
nodes, each narrowing the shared txt2img base class it builds on.
"""

from typing import Literal, Self

from pydantic import ConfigDict, Field

from fabricatio_comfyui.models.graph.nodes import NodeInputs, NodeMeta, NodeRef, WireNode
from fabricatio_comfyui.models.graph.nodes_txt2img import (
    ImageScaleByInputs,
    ImageScaleByNode,
    KSamplerAdvancedNode,
    PreviewImageInputs,
    PreviewImageNode,
    RefineSamplerInputs,
    VAEDecodeInputs,
    VAEDecodeNode,
)


class LoadImageInputs(NodeInputs):
    """Inputs of ``LoadImage``."""

    image: str = "example.png"
    """Server-side input filename, as offered by the node's image dropdown."""


class LoadImageNode(WireNode):
    """``LoadImage`` node — an image already present in the server's input directory."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    class_type: Literal["LoadImage"] = "LoadImage"
    inputs: LoadImageInputs = Field(default_factory=LoadImageInputs)
    meta: NodeMeta = Field(validation_alias="_meta", serialization_alias="_meta")

    @classmethod
    def default(cls) -> Self:
        """Template input-image node."""
        return cls(meta=NodeMeta(title="Load Image"))


class Img2ImgUpscaleInputs(ImageScaleByInputs):
    """Upscale of the input image toward the megapixel budget."""

    image: NodeRef = Field(default_factory=lambda: NodeRef.first("load_image"))


class Img2ImgUpscaleNode(ImageScaleByNode):
    """``upscale`` node of the img2img template."""

    inputs: Img2ImgUpscaleInputs = Field(default_factory=Img2ImgUpscaleInputs)


class Img2ImgSamplerInputs(RefineSamplerInputs):
    """Sole sampler schedule of the img2img template — the highres tail at partial denoise.

    The schedule is the bundled template's refine pass (``er_sde`` over
    ``karras``, guidance 7.0); ``start_at_step`` skips the first steps so
    the input image survives the resample: at the default 40 steps a start
    of 23 behaves like ``denoise`` ≈ 0.43.  :meth:`GraphImg2Img.with_denoise`
    computes it from whatever step count is current.
    """

    start_at_step: int = 23


class Img2ImgSamplerNode(KSamplerAdvancedNode):
    """``sampler`` node of the img2img template."""

    inputs: Img2ImgSamplerInputs = Field(default_factory=Img2ImgSamplerInputs)


class Img2ImgDecodeInputs(VAEDecodeInputs):
    """Decode source of the img2img template."""

    samples: NodeRef = Field(default_factory=lambda: NodeRef.first("sampler"))


class Img2ImgDecodeNode(VAEDecodeNode):
    """``decode`` node of the img2img template."""

    inputs: Img2ImgDecodeInputs = Field(default_factory=Img2ImgDecodeInputs)


class Img2ImgPreviewInputs(PreviewImageInputs):
    """Preview source of the img2img template."""

    images: NodeRef = Field(default_factory=lambda: NodeRef.first("decode"))


class Img2ImgPreviewNode(PreviewImageNode):
    """``preview`` node of the img2img template."""

    inputs: Img2ImgPreviewInputs = Field(default_factory=Img2ImgPreviewInputs)
