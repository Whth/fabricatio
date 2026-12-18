"""ControlNet branch node classes of the bundled graphs.

The branch is ``ControlNetLoader`` (model) + a ControlNet ``LoadImage``
node (reference image) + ``ControlNetApplyAdvanced``, which rewrites the
positive and negative conditioning every sampler consumes.
"""

from typing import Literal, Self

from pydantic import ConfigDict, Field

from fabricatio_comfyui.models.graph.nodes import NodeInputs, NodeMeta, NodeRef, WireNode


class ControlNetLoaderInputs(NodeInputs):
    """Inputs of ``ControlNetLoader``."""

    control_net_name: str = ""
    """ControlNet model filename on the server."""


class ControlNetLoaderNode(WireNode):
    """``ControlNetLoader`` node."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    class_type: Literal["ControlNetLoader"] = "ControlNetLoader"
    inputs: ControlNetLoaderInputs = Field(default_factory=ControlNetLoaderInputs)
    meta: NodeMeta = Field(validation_alias="_meta", serialization_alias="_meta")

    @classmethod
    def default(cls) -> Self:
        """Template ControlNet loader node."""
        return cls(meta=NodeMeta(title="Load ControlNet Model"))


class ControlNetApplyAdvancedInputs(NodeInputs):
    """Inputs of ``ControlNetApplyAdvanced``."""

    positive: NodeRef = Field(default_factory=lambda: NodeRef.first("positive"))
    """Positive conditioning source (the positive prompt node)."""

    negative: NodeRef = Field(default_factory=lambda: NodeRef.first("negative"))
    """Negative conditioning source (the negative prompt node)."""

    control_net: NodeRef = Field(default_factory=lambda: NodeRef.first("controlnet_loader"))
    """ControlNet source (the ControlNet loader node)."""

    image: NodeRef = Field(default_factory=lambda: NodeRef.first("controlnet_image"))
    """Reference image source (the ControlNet ``LoadImage`` node)."""

    strength: float = 1.0
    """ControlNet application strength."""

    start_percent: float = 0.0
    """Start of the control window as a fraction of sampling."""

    end_percent: float = 1.0
    """End of the control window as a fraction of sampling."""

    vae: NodeRef | None = None
    """VAE source used to encode the reference image; supplied by the template."""


class ControlNetApplyAdvancedNode(WireNode):
    """``ControlNetApplyAdvanced`` node — outputs positive (0) and negative (1) conditioning."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    class_type: Literal["ControlNetApplyAdvanced"] = "ControlNetApplyAdvanced"
    inputs: ControlNetApplyAdvancedInputs = Field(default_factory=ControlNetApplyAdvancedInputs)
    meta: NodeMeta = Field(validation_alias="_meta", serialization_alias="_meta")

    @classmethod
    def default(cls) -> Self:
        """Template ControlNet apply node."""
        return cls(meta=NodeMeta(title="Apply ControlNet"))

    @classmethod
    def conditioning_refs(cls, node_id: str) -> tuple[NodeRef, NodeRef]:
        """Return the positive/negative output refs of the apply node *node_id*."""
        return NodeRef.first(node_id), NodeRef.second(node_id)
