"""Graph base classes: the wire-projection contract and the shared node set."""
# ruff: noqa: RUF002

from pathlib import Path
from typing import ClassVar, Self, cast

from pydantic import BaseModel, ConfigDict, PrivateAttr

from fabricatio_comfyui.models.controlnet import ControlNetSpec
from fabricatio_comfyui.models.graph.loras import LoraLoaderNode, LoraSpec
from fabricatio_comfyui.models.graph.nodes import InputLink, NodeRef, RewireField, WireNode
from fabricatio_comfyui.models.graph.nodes_controlnet import ControlNetApplyAdvancedNode, ControlNetLoaderNode
from fabricatio_comfyui.models.graph.nodes_img2img import LoadImageNode
from fabricatio_comfyui.models.graph.nodes_txt2img import (
    CheckpointLoaderNode,
    KSamplerAdvancedNode,
    NegativePromptNode,
    PositivePromptNode,
)


class BaseGraph(BaseModel):
    """Common shape of the bundled workflow templates."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    model_source: ClassVar[NodeRef]
    """Wire ref to the node output carrying the base model."""

    clip_source: ClassVar[NodeRef]
    """Wire ref to the node output carrying the unweighted CLIP."""

    clip_inputs: ClassVar[tuple[RewireField, ...]]
    """CLIP-carrying inputs the LoRA chain output 1 feeds."""

    _loras: list[LoraSpec] = PrivateAttr(default_factory=list)
    """LoRAs chained into the model/CLIP path before submission."""

    def sampler_fields(self) -> tuple[RewireField, ...]:
        """Return the field names of this template’s sampler nodes, in pass order."""
        raise NotImplementedError

    def to_api(self) -> dict[str, object]:
        """Serialize to ComfyUI API format, chaining any :attr:`loras` into the model/CLIP paths."""
        nodes: dict[str, WireNode] = {name: node for name, node in dict(self).items() if node is not None}
        model_ref, clip_ref = LoraLoaderNode.chain(self._loras, nodes, self.model_source, self.clip_source)
        controlnet = self.controlnet_apply if isinstance(self, BasePromptedGraph) else None
        if controlnet is not None:
            positive_ref, negative_ref = ControlNetApplyAdvancedNode.conditioning_refs("controlnet_apply")
        for name in self.sampler_fields():
            sampler = nodes[name].with_model(model_ref)
            if controlnet is not None and isinstance(sampler, KSamplerAdvancedNode):
                clone = sampler.model_copy(deep=True)
                clone.inputs.positive = positive_ref
                clone.inputs.negative = negative_ref
                sampler = clone
            nodes[name] = sampler
        for name in self.clip_inputs:
            nodes[name] = nodes[name].with_clip(clip_ref)
        return {name: node.dump() for name, node in nodes.items()}

    def with_lora(self, lora_name: str, *, strength: float = 1.0) -> Self:
        """Append a LoRA to the model/CLIP chain; return *self* for chaining."""
        self._loras.append(LoraSpec(lora_name=lora_name, strength=strength))
        return self

    def lora_origins(self) -> dict[str, NodeRef]:
        """Report, per node field, the wire ref its model/CLIP input resolves to."""
        model_ref, clip_ref = self._chain_tail()
        origins: dict[str, NodeRef] = {}
        for name in self.sampler_fields():
            origins[f"{name}.{InputLink.model}"] = model_ref
        for name in self.clip_inputs:
            origins[f"{name}.{InputLink.clip}"] = clip_ref
        return origins

    @classmethod
    def default(cls) -> Self:
        """Assemble this template from each required node field’s own default."""
        nodes = {
            name: info.annotation.default()
            for name, info in cls.model_fields.items()
            if info.is_required() and isinstance(info.annotation, type) and issubclass(info.annotation, WireNode)
        }
        return cls(**nodes)

    def _chain_tail(self) -> tuple[NodeRef, NodeRef]:
        """Return the model/CLIP source refs at the tail of the LoRA chain."""
        if not self._loras:
            return self.model_source, self.clip_source
        tail = f"lora_{len(self._loras) - 1}"
        return NodeRef.first(tail), NodeRef.second(tail)


class BasePromptedGraph(BaseGraph):
    """Shared node set and generation knobs of every prompt-driven template."""

    model_source: ClassVar[NodeRef] = NodeRef.first("loader")
    """Wire ref to the node output carrying the base model."""

    clip_source: ClassVar[NodeRef] = NodeRef.second("loader")
    """Wire ref to the node output carrying the unweighted CLIP."""

    clip_inputs: ClassVar[tuple[RewireField, ...]] = (RewireField.positive, RewireField.negative)
    """CLIP-carrying inputs the LoRA chain output 1 feeds."""

    vae_source: ClassVar[NodeRef] = NodeRef.third("loader")
    """Wire ref to the VAE output consumed by a ControlNet apply node."""

    loader: CheckpointLoaderNode
    """Checkpoint loader node."""

    positive: PositivePromptNode
    """Positive prompt encode node."""

    negative: NegativePromptNode
    """Negative prompt encode node."""

    controlnet_loader: ControlNetLoaderNode | None = None
    """Optional ControlNet model loader node."""

    controlnet_image: LoadImageNode | None = None
    """Optional ControlNet reference image node."""

    controlnet_apply: ControlNetApplyAdvancedNode | None = None
    """Optional ControlNet apply node."""

    def samplers(self) -> tuple[KSamplerAdvancedNode, ...]:
        """Return this template’s sampler nodes, derived from :meth:`sampler_fields`."""
        fields: dict[str, KSamplerAdvancedNode] = dict(self)
        return tuple(fields[name] for name in self.sampler_fields())

    def with_checkpoint(self, ckpt_name: str) -> Self:
        """Set the checkpoint on the loader node; return *self* for chaining."""
        self.loader.inputs.ckpt_name = ckpt_name
        return self

    def with_positive_prompt(self, text: str) -> Self:
        """Set the positive prompt text; return *self* for chaining."""
        self.positive.inputs.text = text
        return self

    def with_negative_prompt(self, text: str) -> Self:
        """Set the negative prompt text; return *self* for chaining."""
        self.negative.inputs.text = text
        return self

    def with_controlnet(self, spec: ControlNetSpec, *, vae: NodeRef | None = None) -> Self:
        """Insert a ControlNet branch into this template; return *self* for chaining."""
        missing = [name for name, value in (("model", spec.model), ("image", spec.image)) if not value]
        if missing:
            raise ValueError(f"with_controlnet requires spec.model and spec.image; missing: {', '.join(missing)}")
        if isinstance(spec.image, Path):
            raise ValueError(
                "with_controlnet requires a server-side image name; upload the local Path first and pass the server-side name supplied by the client"
            )
        model_name, image_name = cast("str", spec.model), cast("str", spec.image)
        strength = 1.0 if spec.strength is None else spec.strength
        start_percent = 0.0 if spec.start_percent is None else spec.start_percent
        end_percent = 1.0 if spec.end_percent is None else spec.end_percent
        loader = ControlNetLoaderNode.default()
        loader.inputs.control_net_name = model_name
        self.controlnet_loader = loader
        image = LoadImageNode.default()
        image.inputs.image = image_name
        self.controlnet_image = image
        controlnet_apply = ControlNetApplyAdvancedNode.default()
        controlnet_apply.inputs.strength = strength
        controlnet_apply.inputs.start_percent = start_percent
        controlnet_apply.inputs.end_percent = end_percent
        controlnet_apply.inputs.vae = vae if vae is not None else self.vae_source
        self.controlnet_apply = controlnet_apply
        return self

    def with_sampler(self, *, seed: int | None = None, steps: int | None = None, cfg: float | None = None) -> Self:
        """Apply *seed* / *steps* / *cfg* uniformly across every sampler of this template."""
        for sampler in self.samplers():
            if seed is not None:
                sampler.inputs.noise_seed = seed
            if steps is not None:
                sampler.inputs.steps = steps
            if cfg is not None:
                sampler.inputs.cfg = cfg
        return self
