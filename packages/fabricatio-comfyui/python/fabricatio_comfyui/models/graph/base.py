"""Graph base classes: the wire-projection contract and the shared node set.

``BaseGraph`` carries the LoRA-chain and ControlNet wiring contract
common to every template; ``BasePromptedGraph`` adds the node set and
generation knobs every prompt-driven template shares (loader, prompts,
ControlNet branch, sampler knobs).
"""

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
    """Common shape of the bundled workflow templates.

    Node fields are declared per subclass; the base carries the LoRA
    chain and the wire projection contract — each concrete graph MUST
    declare where its model/CLIP come from and which inputs the LoRA
    chain rewires.
    """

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
        """Return the field names of this template's sampler nodes, in pass order.

        Declared by the template (which alone knows its own topology) and the
        *single* statement of which nodes consume the model: :meth:`to_api`
        feeds every one of them the LoRA chain tail, so a newly added pass
        cannot miss the LoRAs.
        """
        raise NotImplementedError

    def to_api(self) -> dict[str, object]:
        """Serialize to ComfyUI API format, chaining any :attr:`loras` into the model/CLIP paths.

        The field name doubles as the wire node ID, so serialization is a
        plain per-field projection; ``NodeRef`` fields serialize to
        ``[node_id, output_index]`` lists.  When :attr:`loras` is given, a
        chain of ``LoraLoader`` nodes is inserted between :attr:`model_source`
        and :attr:`clip_source`; every field named by :meth:`sampler_fields`
        takes its model from the chain tail (output 0) and the inputs named by
        :attr:`clip_inputs` take their CLIP from it (output 1).
        """
        nodes: dict[str, WireNode] = {name: node for name, node in dict(self).items() if node is not None}
        model_ref, clip_ref = LoraLoaderNode.chain(self._loras, nodes, self.model_source, self.clip_source)
        for name in self.sampler_fields():
            nodes[name] = nodes[name].with_model(model_ref)
        for name in self.clip_inputs:
            nodes[name] = nodes[name].with_clip(clip_ref)
        if isinstance(self, BasePromptedGraph) and self.controlnet_apply is not None:
            positive_ref, negative_ref = ControlNetApplyAdvancedNode.conditioning_refs("controlnet_apply")
            for name in self.sampler_fields():
                sampler = nodes[name]
                if isinstance(sampler, KSamplerAdvancedNode):
                    clone = sampler.model_copy(deep=True)
                    clone.inputs.positive = positive_ref
                    clone.inputs.negative = negative_ref
                    nodes[name] = clone
        return {name: node.dump() for name, node in nodes.items()}

    def with_lora(self, lora_name: str, *, strength: float = 1.0) -> Self:
        """Append a LoRA to the model/CLIP chain; return *self* for chaining."""
        self._loras.append(LoraSpec(lora_name=lora_name, strength=strength))
        return self

    def lora_origins(self) -> dict[str, NodeRef]:
        """Report, per node field, the wire ref its model/CLIP input resolves to.

        A key is ``"<field>.<input>"`` (e.g. ``"sampler_base.model"``) and the
        value is the ref the node *will* be wired to, LoRA chain included — or
        the node's own current ref when no LoRA is chained.  This makes the
        model/CLIP boundary of :meth:`to_api` inspectable without
        re-deriving it, so an audit can see at a glance which nodes the LoRA
        reached and which were left on the bare checkpoint.
        """
        model_ref, clip_ref = self._chain_tail()
        origins: dict[str, NodeRef] = {}
        for name in self.sampler_fields():
            origins[f"{name}.{InputLink.model}"] = model_ref
        for name in self.clip_inputs:
            origins[f"{name}.{InputLink.clip}"] = clip_ref
        return origins

    def _chain_tail(self) -> tuple[NodeRef, NodeRef]:
        """Return the model/CLIP refs the LoRA chain will hand to consumers.

        With no LoRA chained this is the bare :attr:`model_source` /
        :attr:`clip_source`, so callers need not special-case the empty chain.
        """
        if not self._loras:
            return self.model_source, self.clip_source
        model_ref, clip_ref = self.model_source, self.clip_source
        for i in range(len(self._loras)):
            model_ref, clip_ref = NodeRef.first(f"lora_{i}"), NodeRef.second(f"lora_{i}")
        return model_ref, clip_ref


class BasePromptedGraph(BaseGraph):
    """Shared node set and generation knobs of every prompt-driven template.

    Every bundled template loads a checkpoint, encodes a positive and a
    negative prompt, and samples through the nodes named by
    :meth:`sampler_fields` — txt2img and img2img alike.  The node fields
    are typed here so a subclass can only narrow them, and every sampler
    knob lives here too, so a knob can never be applied to one template
    and silently missing from another.  A template states only what
    actually differs: its sampler set, its output scale, and the
    canvas-or-image source its shape adds.
    """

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

    def sampler_fields(self) -> tuple[RewireField, ...]:
        """Return the field names (wire node IDs) of this template's samplers, in pass order.

        Abstract by convention: every concrete template declares its own
        sampler set.  This is the *single* statement of which nodes consume
        the model, so :meth:`with_sampler` tunes all of them and
        :meth:`BaseGraph.to_api` feeds all of them the LoRA chain tail — a
        newly added pass cannot miss the LoRAs.
        """
        raise NotImplementedError

    def samplers(self) -> tuple[KSamplerAdvancedNode, ...]:
        """Return this template's sampler nodes, derived from :meth:`sampler_fields`.

        The field name *is* the wire node ID, and the graph model is directly
        iterable, so no per-template dispatch is needed.
        """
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
        """Insert a ControlNet branch into this template; return *self* for chaining.

        The bundled templates require a server-side model filename
        (``spec.model``) and image filename (``spec.image``); a local
        ``Path`` must be uploaded by the client first, which then supplies
        the server-side name.  Unset strength / window knobs fall back to
        ComfyUI's defaults (``1.0`` / ``0.0`` / ``1.0``).  The apply node
        consumes the loader's first output.  *vae* overrides the template's
        :attr:`vae_source` when supplied.
        """
        model_name = spec.model
        image_name = spec.image
        missing: list[str] = []
        if model_name is None or model_name == "":
            missing.append("model")
        if image_name is None or image_name == "":
            missing.append("image")
        if missing:
            raise ValueError(f"with_controlnet requires spec.model and spec.image; missing: {', '.join(missing)}")
        if isinstance(image_name, Path):
            raise ValueError(
                "with_controlnet requires a server-side image name; upload the local Path first "
                "and pass the server-side name supplied by the client"
            )
        model_name = cast("str", model_name)
        image_name = cast("str", image_name)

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
        controlnet_apply.inputs.positive = NodeRef.first("positive")
        controlnet_apply.inputs.negative = NodeRef.first("negative")
        controlnet_apply.inputs.control_net = NodeRef.first("controlnet_loader")
        controlnet_apply.inputs.image = NodeRef.first("controlnet_image")
        controlnet_apply.inputs.strength = strength
        controlnet_apply.inputs.start_percent = start_percent
        controlnet_apply.inputs.end_percent = end_percent
        controlnet_apply.inputs.vae = vae if vae is not None else self.vae_source
        self.controlnet_apply = controlnet_apply
        return self

    def with_sampler(
        self,
        *,
        seed: int | None = None,
        steps: int | None = None,
        cfg: float | None = None,
    ) -> Self:
        """Apply *seed* / *steps* / *cfg* uniformly across every sampler of this template.

        A single generation has one seed, one step count and one guidance
        scale, so these three are aligned across passes by construction.
        ``sampler_name`` and ``scheduler`` are deliberately *not* accepted:
        a multi-pass template may legitimately run each pass on a different
        schedule (the bundled high-res template samples the base pass with
        ``beta`` and the refine pass with ``karras``), and a uniform
        overwrite would erase that split without a word.  Return *self* for
        chaining.
        """
        for sampler in self.samplers():
            if seed is not None:
                sampler.inputs.noise_seed = seed
            if steps is not None:
                sampler.inputs.steps = steps
            if cfg is not None:
                sampler.inputs.cfg = cfg
        return self
