"""LoRA chain of the bundled workflow graph.

``LoraSpec`` describes one server-side LoRA; ``LoraLoaderNode``
synthesizes the ``LoraLoader`` chain that carries the model/CLIP
branches at serialization time.
"""

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from fabricatio_comfyui.models.graph.nodes import NodeInputs, NodeMeta, NodeRef, WireNode


class LoraSpec(BaseModel):
    """A LoRA applied to the bundled workflow (server-side filename + strength).

    Both the model and CLIP branches pass through the LoRA; *strength*
    applies to each (ComfyUI ``LoraLoader``).
    """

    model_config = ConfigDict(frozen=True)

    lora_name: str
    """LoRA filename on the server."""

    strength: float = 1.0
    """LoRA strength applied to both the model and CLIP branches."""


class LoraLoaderInputs(NodeInputs):
    """Inputs of ``LoraLoader``."""

    model: NodeRef
    """Incoming model source (the checkpoint loader or the previous LoRA's output 0)."""

    clip: NodeRef
    """Incoming CLIP source (the CLIP loader or the previous LoRA's output 1)."""

    lora_name: str
    """LoRA filename on the server."""

    strength_model: float
    """Strength applied to the model branch."""

    strength_clip: float
    """Strength applied to the CLIP branch."""


class LoraLoaderNode(WireNode):
    """``LoraLoader`` chain link, synthesized per LoRA at serialization time.

    Output 0 carries the weighted model, output 1 the weighted CLIP.
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    class_type: Literal["LoraLoader"] = "LoraLoader"
    inputs: LoraLoaderInputs
    meta: NodeMeta = Field(validation_alias="_meta", serialization_alias="_meta")

    @classmethod
    def chain(
        cls,
        loras: Sequence[LoraSpec],
        nodes: dict[str, WireNode],
        model_source: NodeRef,
        clip_source: NodeRef,
    ) -> tuple[NodeRef, NodeRef]:
        """Insert a ``LoraLoader`` chain for *loras* into *nodes*, fed from *model_source*/*clip_source*.

        Each link takes its ID from its index (``lora_0``, ``lora_1``, …); output 0 carries
        the weighted model, output 1 the weighted CLIP.  Returns the tail refs to feed the
        downstream model/CLIP inputs.
        """
        model_ref, clip_ref = model_source, clip_source
        for i, spec in enumerate(loras):
            node_id = f"lora_{i}"
            nodes[node_id] = cls(
                inputs=LoraLoaderInputs(
                    model=model_ref,
                    clip=clip_ref,
                    lora_name=spec.lora_name,
                    strength_model=spec.strength,
                    strength_clip=spec.strength,
                ),
                meta=NodeMeta(title=f"LoRA {spec.lora_name}"),
            )
            model_ref, clip_ref = NodeRef.first(node_id), NodeRef.second(node_id)
        return model_ref, clip_ref
