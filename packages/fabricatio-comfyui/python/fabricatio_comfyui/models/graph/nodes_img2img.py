"""Node classes of the bundled img2img template."""
# ruff: noqa: RUF002

from typing import ClassVar, Literal

from pydantic import Field

from fabricatio_comfyui.models.graph.nodes import NodeInputs, NodeRef, WireNode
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
    """Server-side input filename, as offered by the node’s image dropdown."""


class LoadImageNode(WireNode):
    """``LoadImage`` node — an image already present in the server’s input directory."""

    class_type: Literal["LoadImage"] = "LoadImage"
    node_title: ClassVar[str] = "Load Image"
    inputs: LoadImageInputs = Field(default_factory=LoadImageInputs)


class Img2ImgUpscaleInputs(ImageScaleByInputs):
    """Upscale of the input image toward the megapixel budget."""

    image: NodeRef = Field(default_factory=lambda: NodeRef.first("load_image"))


class Img2ImgUpscaleNode(ImageScaleByNode):
    """``upscale`` node of the img2img template."""

    inputs: Img2ImgUpscaleInputs = Field(default_factory=Img2ImgUpscaleInputs)


class Img2ImgSamplerInputs(RefineSamplerInputs):
    """Sole sampler schedule of the img2img template — the highres tail at partial denoise."""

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
