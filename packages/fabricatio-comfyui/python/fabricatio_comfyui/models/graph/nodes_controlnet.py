"""ControlNet branch node classes of the bundled graphs."""

from typing import ClassVar, Literal

from pydantic import Field

from fabricatio_comfyui.models.graph.nodes import NodeInputs, NodeRef, WireNode


class ControlNetLoaderInputs(NodeInputs):
    """Inputs of ``ControlNetLoader``."""

    control_net_name: str = ""
    """ControlNet model filename on the server."""


class ControlNetLoaderNode(WireNode):
    """``ControlNetLoader`` node."""

    class_type: Literal["ControlNetLoader"] = "ControlNetLoader"
    node_title: ClassVar[str] = "Load ControlNet Model"
    inputs: ControlNetLoaderInputs = Field(default_factory=ControlNetLoaderInputs)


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

    class_type: Literal["ControlNetApplyAdvanced"] = "ControlNetApplyAdvanced"
    node_title: ClassVar[str] = "Apply ControlNet"
    inputs: ControlNetApplyAdvancedInputs = Field(default_factory=ControlNetApplyAdvancedInputs)

    @classmethod
    def conditioning_refs(cls, node_id: str) -> tuple[NodeRef, NodeRef]:
        """Return the positive/negative output refs of the apply node *node_id*."""
        return NodeRef.first(node_id), NodeRef.second(node_id)
