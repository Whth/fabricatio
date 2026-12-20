"""Typed model of the bundled anima workflow graph, built in code."""
# ruff: noqa: F405

from typing import ClassVar, Literal, Self

from pydantic import Field

from fabricatio_comfyui.models.graph import *  # noqa: F403


class AnimaCheckpointLoaderInputs(NodeInputs):
    """Inputs of ``CheckpointLoaderSimple`` in the anima template."""

    ckpt_name: str = "<anima_checkpoint>"


class AnimaCheckpointLoaderNode(CheckpointLoaderNode):
    """``CheckpointLoaderSimple`` node of the anima template."""

    inputs: AnimaCheckpointLoaderInputs = Field(default_factory=AnimaCheckpointLoaderInputs)


class AnimaCLIPLoaderInputs(NodeInputs):
    """Inputs of ``CLIPLoader`` in the anima template."""

    clip_name: str = "<anima_clip>"
    type: Literal["stable_diffusion"] = "stable_diffusion"
    device: Literal["default"] = "default"


class AnimaCLIPLoaderNode(WireNode):
    """``CLIPLoader`` node of the anima template."""

    class_type: Literal["CLIPLoader"] = "CLIPLoader"
    node_title: ClassVar[str] = "Load CLIP"
    inputs: AnimaCLIPLoaderInputs = Field(default_factory=AnimaCLIPLoaderInputs)


class AnimaVAELoaderInputs(NodeInputs):
    """Inputs of ``VAELoader`` in the anima template."""

    vae_name: str = "<anima_vae>"


class AnimaVAELoaderNode(WireNode):
    """``VAELoader`` node of the anima template."""

    class_type: Literal["VAELoader"] = "VAELoader"
    node_title: ClassVar[str] = "Load VAE"
    inputs: AnimaVAELoaderInputs = Field(default_factory=AnimaVAELoaderInputs)


class AnimaEmptyLatentInputs(NodeInputs):
    """Inputs of ``EmptyLatentImage`` in the anima template."""

    width: int = 1344
    height: int = 1024
    batch_size: int = 1


class AnimaEmptyLatentNode(EmptyLatentNode):
    """``EmptyLatentImage`` node of the anima template."""

    inputs: AnimaEmptyLatentInputs = Field(default_factory=AnimaEmptyLatentInputs)


class AnimaPositivePromptInputs(CLIPEncodeInputs):
    """Positive prompt of the anima template."""

    clip: NodeRef = Field(default_factory=lambda: NodeRef.first("clip"))
    text: str = "best quality,masterpiece,4k,highres,1girl, selfie, holding phone, bedroom, morning sunlight, messy bed, pillows, white sheets, pajamas, pink hair, blunt bangs, waist-length twin tails, violet eyes,"


class AnimaNegativePromptInputs(CLIPEncodeInputs):
    """Negative prompt of the anima template."""

    clip: NodeRef = Field(default_factory=lambda: NodeRef.first("clip"))
    text: str = "worst,lowres,low quality,mulform,sketch,texts,censor,terrible quality,garbage,multiple arms,multiple legs,multiple fingers, low quality, jpeg artifacts, out of frame, watermark, signature,blurry,texts"


class AnimaPositivePromptNode(PositivePromptNode):
    """``positive`` node of the anima template."""

    inputs: AnimaPositivePromptInputs = Field(default_factory=AnimaPositivePromptInputs)


class AnimaNegativePromptNode(NegativePromptNode):
    """``negative`` node of the anima template."""

    inputs: AnimaNegativePromptInputs = Field(default_factory=AnimaNegativePromptInputs)


class AnimaSamplerInputs(SamplerInputs):
    """Inputs of ``KSamplerAdvanced`` in the anima template."""

    steps: int = 32
    cfg: float = 7.0
    sampler_name: str = "er_sde"
    scheduler: str = "karras"
    end_at_step: int = 999


class AnimaSamplerNode(KSamplerAdvancedNode):
    """``KSamplerAdvanced`` node of the anima template."""

    inputs: AnimaSamplerInputs = Field(default_factory=AnimaSamplerInputs)


class AnimaVAEDecodeInputs(NodeInputs):
    """Inputs of ``VAEDecode`` in the anima template."""

    samples: NodeRef = Field(default_factory=lambda: NodeRef.first("sampler"))
    vae: NodeRef = Field(default_factory=lambda: NodeRef.first("vae"))


class AnimaVAEDecodeNode(VAEDecodeNode):
    """``VAEDecode`` node of the anima template."""

    inputs: AnimaVAEDecodeInputs = Field(default_factory=AnimaVAEDecodeInputs)


class AnimaPreviewInputs(NodeInputs):
    """Inputs of ``PreviewImage`` in the anima template."""

    images: NodeRef = Field(default_factory=lambda: NodeRef.first("decode"))


class AnimaPreviewNode(PreviewImageNode):
    """``PreviewImage`` node of the anima template."""

    inputs: AnimaPreviewInputs = Field(default_factory=AnimaPreviewInputs)


class AnimaGraph(BaseTxt2ImgGraph):
    """The bundled anima txt2img graph, initialised in Python."""

    model_source: ClassVar[NodeRef] = NodeRef.first("loader")
    clip_source: ClassVar[NodeRef] = NodeRef.first("clip")
    clip_inputs: ClassVar[tuple[RewireField, ...]] = (RewireField.positive, RewireField.negative)
    vae_source: ClassVar[NodeRef] = NodeRef.first("vae")
    loader: AnimaCheckpointLoaderNode
    """Checkpoint loader node."""

    clip: AnimaCLIPLoaderNode
    """CLIP loader node."""

    vae: AnimaVAELoaderNode
    """VAE loader node."""

    latent: AnimaEmptyLatentNode
    """Empty latent canvas node."""

    positive: AnimaPositivePromptNode
    """Positive prompt encode node."""

    negative: AnimaNegativePromptNode
    """Negative prompt encode node."""

    sampler: AnimaSamplerNode
    """Sampler node."""

    decode: AnimaVAEDecodeNode
    """Decode node."""

    preview: AnimaPreviewNode
    """Preview image node."""

    def sampler_fields(self) -> tuple[RewireField, ...]:
        """Return the single sampler pass of the anima template."""
        return (RewireField.sampler,)

    def with_clip(self, clip_name: str) -> Self:
        """Set the CLIP on the clip loader node; return *self* for chaining."""
        self.clip.inputs.clip_name = clip_name
        return self

    def with_vae(self, vae_name: str) -> Self:
        """Set the VAE on the vae loader node; return *self* for chaining."""
        self.vae.inputs.vae_name = vae_name
        return self
