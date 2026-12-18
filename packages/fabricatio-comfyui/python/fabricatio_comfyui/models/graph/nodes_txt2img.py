"""Node classes of the bundled txt2img templates.

Shared building blocks (checkpoint loader, latent canvas, prompt encodes,
VAE decode/encode, preview, upscale, samplers) plus the single-pass
variants of the low-res template.  The img2img and ControlNet node
classes live in their own modules.
"""

from typing import Literal, Self

from pydantic import ConfigDict, Field

from fabricatio_comfyui.models.graph.nodes import NodeInputs, NodeMeta, NodeRef, WireNode


class CheckpointLoaderInputs(NodeInputs):
    """Inputs of ``CheckpointLoaderSimple``."""

    ckpt_name: str = "catTowerNoobaiXL_v15Vpred.safetensors"


class CheckpointLoaderNode(WireNode):
    """``CheckpointLoaderSimple`` node."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    class_type: Literal["CheckpointLoaderSimple"] = "CheckpointLoaderSimple"
    inputs: CheckpointLoaderInputs = Field(default_factory=CheckpointLoaderInputs)
    meta: NodeMeta = Field(validation_alias="_meta", serialization_alias="_meta")

    @classmethod
    def default(cls) -> Self:
        """Template loader node."""
        return cls(meta=NodeMeta(title="Load Checkpoint"))


class EmptyLatentInputs(NodeInputs):
    """Inputs of ``EmptyLatentImage``."""

    width: int = 768
    height: int = 512
    batch_size: int = 1


class EmptyLatentNode(WireNode):
    """``EmptyLatentImage`` node."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    class_type: Literal["EmptyLatentImage"] = "EmptyLatentImage"
    inputs: EmptyLatentInputs = Field(default_factory=EmptyLatentInputs)
    meta: NodeMeta = Field(validation_alias="_meta", serialization_alias="_meta")

    @classmethod
    def default(cls) -> Self:
        """Template latent node."""
        return cls(meta=NodeMeta(title="Empty Latent Image"))


class CLIPEncodeInputs(NodeInputs):
    """Inputs of ``CLIPTextEncode``."""

    text: str = ""
    clip: NodeRef = Field(default_factory=lambda: NodeRef.second("loader"))


class PositivePromptInputs(CLIPEncodeInputs):
    """Positive prompt of the bundled template."""

    text: str = (
        "best quality,masterpiece,4k,highres,1girl, selfie, holding phone, bedroom, "
        "morning sunlight, messy bed, pillows, white sheets, pajamas, pink hair, "
        "blunt bangs, waist-length twin tails, violet eyes,"
    )


class NegativePromptInputs(CLIPEncodeInputs):
    """Negative prompt of the bundled template."""

    text: str = (
        "worst,lowres,low quality,mulform,sketch,texts,censor,terrible quality,"
        "garbage,multiple arms,multiple legs,multiple fingers, low quality, "
        "jpeg artifacts, out of frame, watermark, signature,blurry,texts"
    )


class CLIPEncodeNode(WireNode):
    """``CLIPTextEncode`` node — used for both prompt encodes."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    class_type: Literal["CLIPTextEncode"] = "CLIPTextEncode"
    inputs: CLIPEncodeInputs = Field(default_factory=CLIPEncodeInputs)
    meta: NodeMeta = Field(validation_alias="_meta", serialization_alias="_meta")

    @classmethod
    def default(cls) -> Self:
        """Template prompt-encode node."""
        return cls(meta=NodeMeta(title="CLIP Text Encode (Prompt)"))


class PositivePromptNode(CLIPEncodeNode):
    """``positive`` node of the bundled template."""

    inputs: PositivePromptInputs = Field(default_factory=PositivePromptInputs)


class NegativePromptNode(CLIPEncodeNode):
    """``negative`` node of the bundled template."""

    inputs: NegativePromptInputs = Field(default_factory=NegativePromptInputs)


class VAEDecodeInputs(NodeInputs):
    """Inputs of ``VAEDecode``."""

    samples: NodeRef = Field(default_factory=lambda: NodeRef.first("sampler_base"))
    vae: NodeRef = Field(default_factory=lambda: NodeRef.third("loader"))


class VAEDecodeNode(WireNode):
    """``VAEDecode`` node — base pass and refine pass."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    class_type: Literal["VAEDecode"] = "VAEDecode"
    inputs: VAEDecodeInputs = Field(default_factory=VAEDecodeInputs)
    meta: NodeMeta = Field(validation_alias="_meta", serialization_alias="_meta")

    @classmethod
    def default(cls) -> Self:
        """Template decode node fed from the base sampler."""
        return cls(meta=NodeMeta(title="VAE Decode"))


class _RefineDecodeInputs(VAEDecodeInputs):
    """Refine-pass decode source of the bundled template."""

    samples: NodeRef = Field(default_factory=lambda: NodeRef.first("sampler_refine"))


class RefineDecodeNode(VAEDecodeNode):
    """``refine_decode`` node of the bundled template."""

    inputs: _RefineDecodeInputs = Field(default_factory=_RefineDecodeInputs)


class VAEEncodeInputs(NodeInputs):
    """Inputs of ``VAEEncode``."""

    pixels: NodeRef = Field(default_factory=lambda: NodeRef.first("upscale"))
    vae: NodeRef = Field(default_factory=lambda: NodeRef.third("loader"))


class VAEEncodeNode(WireNode):
    """``VAEEncode`` node."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    class_type: Literal["VAEEncode"] = "VAEEncode"
    inputs: VAEEncodeInputs = Field(default_factory=VAEEncodeInputs)
    meta: NodeMeta = Field(validation_alias="_meta", serialization_alias="_meta")

    @classmethod
    def default(cls) -> Self:
        """Template re-encode node."""
        return cls(meta=NodeMeta(title="VAE Encode"))


class PreviewImageInputs(NodeInputs):
    """Inputs of ``PreviewImage``."""

    images: NodeRef = Field(default_factory=lambda: NodeRef.first("refine_decode"))


class PreviewImageNode(WireNode):
    """``PreviewImage`` node."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    class_type: Literal["PreviewImage"] = "PreviewImage"
    inputs: PreviewImageInputs = Field(default_factory=PreviewImageInputs)
    meta: NodeMeta = Field(validation_alias="_meta", serialization_alias="_meta")

    @classmethod
    def default(cls) -> Self:
        """Template preview node."""
        return cls(meta=NodeMeta(title="Preview Image"))


class ImageScaleByInputs(NodeInputs):
    """Inputs of ``ImageScaleBy``."""

    upscale_method: str = "nearest-exact"
    scale_by: float = 2.3
    image: NodeRef = Field(default_factory=lambda: NodeRef.first("decode"))


class ImageScaleByNode(WireNode):
    """``ImageScaleBy`` node."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    class_type: Literal["ImageScaleBy"] = "ImageScaleBy"
    inputs: ImageScaleByInputs = Field(default_factory=ImageScaleByInputs)
    meta: NodeMeta = Field(validation_alias="_meta", serialization_alias="_meta")

    @classmethod
    def default(cls) -> Self:
        """Template upscale node."""
        return cls(meta=NodeMeta(title="Upscale Image By"))


class SamplerInputs(NodeInputs):
    """Inputs of ``KSamplerAdvanced``."""

    add_noise: Literal["enable"] = "enable"
    noise_seed: int = 1072236688235494
    steps: int = 40
    cfg: float = 8.0
    sampler_name: str = "euler"
    scheduler: str = "kl_optimal"
    start_at_step: int = 0
    end_at_step: int = 999
    return_with_leftover_noise: Literal["disable"] = "disable"
    model: NodeRef = Field(default_factory=lambda: NodeRef.first("loader"))
    positive: NodeRef = Field(default_factory=lambda: NodeRef.first("positive"))
    negative: NodeRef = Field(default_factory=lambda: NodeRef.first("negative"))
    latent_image: NodeRef = Field(default_factory=lambda: NodeRef.first("latent"))


class RefineSamplerInputs(SamplerInputs):
    """Refine-pass schedule of the bundled template."""

    cfg: float = 7.0
    sampler_name: str = "er_sde"
    scheduler: str = "karras"
    start_at_step: int = 17
    latent_image: NodeRef = Field(default_factory=lambda: NodeRef.first("encode"))


class KSamplerAdvancedNode(WireNode):
    """``KSamplerAdvanced`` node — the base pass."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    class_type: Literal["KSamplerAdvanced"] = "KSamplerAdvanced"
    inputs: SamplerInputs = Field(default_factory=SamplerInputs)
    meta: NodeMeta = Field(validation_alias="_meta", serialization_alias="_meta")

    @classmethod
    def default(cls) -> Self:
        """Template base-pass sampler node."""
        return cls(meta=NodeMeta(title="KSampler (Advanced)"))


class RefineSamplerNode(KSamplerAdvancedNode):
    """``sampler_refine`` node of the bundled template."""

    inputs: RefineSamplerInputs = Field(default_factory=RefineSamplerInputs)


class SimpleDecodeInputs(VAEDecodeInputs):
    """Decode source of the single-pass template."""

    samples: NodeRef = Field(default_factory=lambda: NodeRef.first("sampler_base"))


class SimpleDecodeNode(VAEDecodeNode):
    """``decode`` node of the single-pass template."""

    inputs: SimpleDecodeInputs = Field(default_factory=SimpleDecodeInputs)


class SimplePreviewInputs(PreviewImageInputs):
    """Preview source of the single-pass template."""

    images: NodeRef = Field(default_factory=lambda: NodeRef.first("decode"))


class SimplePreviewNode(PreviewImageNode):
    """``preview`` node of the single-pass template."""

    inputs: SimplePreviewInputs = Field(default_factory=SimplePreviewInputs)


class SimpleSamplerInputs(SamplerInputs):
    """Sole sampler schedule of the single-pass template."""

    end_at_step: int = 999


class SimpleSamplerNode(KSamplerAdvancedNode):
    """``sampler_base`` node of the single-pass template."""

    inputs: SimpleSamplerInputs = Field(default_factory=SimpleSamplerInputs)
