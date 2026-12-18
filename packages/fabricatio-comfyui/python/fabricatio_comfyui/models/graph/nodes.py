"""Wire primitives shared by every bundled graph node.

``NodeRef``/``NodeMeta`` model ComfyUI's link and ``_meta`` shapes,
``RewireField`` names the graph-template fields a LoRA chain can touch,
``InputLink`` names the input links it can repoint, ``WireNode`` is the
wire-projection base, and ``NodeInputs`` is the strict base for every
node's input block.
"""

from enum import StrEnum, auto
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator


class NodeRef(BaseModel):
    """A typed link to another node's output (``[node_id, output_index]`` in API format)."""

    model_config = ConfigDict(frozen=True)

    node_id: str
    """Source node identifier (e.g. ``"4"``)."""

    output_index: int = 0
    """Output index on the source node."""

    @model_serializer
    def _to_api_tuple(self) -> tuple[str, int]:
        """Serialize to ComfyUI's ``(node_id, output_index)`` pair form."""
        return self.node_id, self.output_index

    @model_validator(mode="before")
    @classmethod
    def _from_api_pair(cls, value: object) -> object:
        """Accept ComfyUI's positional ``(node_id, output_index)`` pair form."""
        if isinstance(value, (tuple, list)):
            if len(value) == 1:
                value = (*value, 0)
            if len(value) != 2:
                raise ValueError(f"NodeRef pair must have 1 or 2 items, got {len(value)}")
            return {"node_id": value[0], "output_index": value[1]}
        return value

    @classmethod
    def first(cls, node_id: str) -> Self:
        """Build a link to *node_id*'s first output (index 0)."""
        return cls(node_id=node_id)

    @classmethod
    def second(cls, node_id: str) -> Self:
        """Build a link to *node_id*'s second output (index 1)."""
        return cls(node_id=node_id, output_index=1)

    @classmethod
    def third(cls, node_id: str) -> Self:
        """Build a link to *node_id*'s third output (index 2)."""
        return cls(node_id=node_id, output_index=2)

    @classmethod
    def fourth(cls, node_id: str) -> Self:
        """Build a link to *node_id*'s fourth output (index 3)."""
        return cls(node_id=node_id, output_index=3)

    @classmethod
    def fifth(cls, node_id: str) -> Self:
        """Build a link to *node_id*'s fifth output (index 4)."""
        return cls(node_id=node_id, output_index=4)


class NodeMeta(BaseModel):
    """The ``_meta`` block of a node (display metadata, ignored by the server)."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    title: str


class RewireField(StrEnum):
    """Graph-template node fields that a LoRA chain can be wired into.

    Member value equals the member name, which is the graph model's
    field name and, by extension, the wire node ID.
    """

    sampler = auto()
    sampler_base = auto()
    sampler_refine = auto()
    positive = auto()
    negative = auto()


class InputLink(StrEnum):
    """Node input links a LoRA chain can repoint; the value is the inputs field name."""

    model = auto()
    clip = auto()


class WireNode(BaseModel):
    """Base for ComfyUI node models — wire projection always emits serialization aliases."""

    inputs: "NodeInputs"
    """Typed input block; subclasses narrow it to their concrete inputs model."""

    def dump(self) -> dict[str, object]:
        """Project the node to its ComfyUI API wire mapping, omitting unset inputs."""
        return self.model_dump(by_alias=True, exclude_none=True)

    def with_input(self, field: InputLink, ref: NodeRef) -> Self:
        """Copy of the node with one ``inputs`` link repointed to *ref*."""
        clone = self.model_copy(deep=True)
        match field:
            case InputLink.model:
                clone.inputs.model = ref
            case InputLink.clip:
                clone.inputs.clip = ref
        return clone

    def with_model(self, ref: NodeRef) -> Self:
        """Copy of the node with its ``model`` input repointed to *ref*."""
        return self.with_input(InputLink.model, ref)

    def with_clip(self, ref: NodeRef) -> Self:
        """Copy of the node with its ``clip`` input repointed to *ref*."""
        return self.with_input(InputLink.clip, ref)


class NodeInputs(BaseModel):
    """Base for node input blocks — exact keys only, no silent extras."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", validate_assignment=True)

    model: NodeRef | None = Field(default=None, exclude=True)
    """Optional model source link; subclasses that carry one redeclare it as required."""

    clip: NodeRef | None = Field(default=None, exclude=True)
    """Optional CLIP source link; subclasses that carry one redeclare it as required."""
