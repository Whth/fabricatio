"""Typed model of the bundled ComfyUI workflow graph, built in code.

The graph is fully internal — external callers never see or operate on a
workflow — and statically known, so it is *initialised in Python* (no
JSON asset to keep in sync) and only ever **serialized** to ComfyUI's
API format via :meth:`BaseGraph.to_api` on submission.

One pydantic class per node type; fixed wire node IDs live solely as
serialization aliases, so Python code reads/writes named fields
(``graph.loader.inputs.ckpt_name``) while the wire emits
``{"loader": {"class_type": ..., "inputs": {...}, "_meta": ...}}`` —
the Python field name *is* the node ID.
``validate_assignment`` keeps the typed invariants true for the whole
object lifetime.

Module layout:

* :mod:`~fabricatio_comfyui.models.graph.nodes` — wire primitives shared
  by every node (``NodeRef``, ``NodeMeta``, ``WireNode``, ``NodeInputs``).
* :mod:`~fabricatio_comfyui.models.graph.loras` — LoRA chain nodes.
* :mod:`~fabricatio_comfyui.models.graph.nodes_txt2img` — txt2img node
  classes (loader, prompts, VAE, preview, upscale, samplers).
* :mod:`~fabricatio_comfyui.models.graph.nodes_img2img` — img2img node
  classes (``LoadImage`` + img2img family).
* :mod:`~fabricatio_comfyui.models.graph.nodes_controlnet` — ControlNet
  branch nodes.
* :mod:`~fabricatio_comfyui.models.graph.base` — ``BaseGraph`` and
  ``BasePromptedGraph``.
* :mod:`~fabricatio_comfyui.models.graph.templates` — the concrete
  templates (``GraphSimple``, ``Graph``, ``GraphImg2Img``).

This package re-exports the full public surface, so
``from fabricatio_comfyui.models.graph import X`` keeps working for
every name.
"""

from fabricatio_comfyui.models.graph.base import BaseGraph, BasePromptedGraph
from fabricatio_comfyui.models.graph.loras import LoraLoaderInputs, LoraLoaderNode, LoraSpec
from fabricatio_comfyui.models.graph.nodes import (
    InputLink,
    NodeInputs,
    NodeMeta,
    NodeRef,
    RewireField,
    WireNode,
)
from fabricatio_comfyui.models.graph.nodes_controlnet import (
    ControlNetApplyAdvancedInputs,
    ControlNetApplyAdvancedNode,
    ControlNetLoaderInputs,
    ControlNetLoaderNode,
)
from fabricatio_comfyui.models.graph.nodes_img2img import (
    Img2ImgDecodeInputs,
    Img2ImgDecodeNode,
    Img2ImgPreviewInputs,
    Img2ImgPreviewNode,
    Img2ImgSamplerInputs,
    Img2ImgSamplerNode,
    Img2ImgUpscaleInputs,
    Img2ImgUpscaleNode,
    LoadImageInputs,
    LoadImageNode,
)
from fabricatio_comfyui.models.graph.nodes_txt2img import (
    CheckpointLoaderInputs,
    CheckpointLoaderNode,
    CLIPEncodeInputs,
    CLIPEncodeNode,
    EmptyLatentInputs,
    EmptyLatentNode,
    ImageScaleByInputs,
    ImageScaleByNode,
    KSamplerAdvancedNode,
    NegativePromptInputs,
    NegativePromptNode,
    PositivePromptInputs,
    PositivePromptNode,
    PreviewImageInputs,
    PreviewImageNode,
    RefineDecodeNode,
    RefineSamplerInputs,
    RefineSamplerNode,
    SamplerInputs,
    SimpleDecodeInputs,
    SimpleDecodeNode,
    SimplePreviewInputs,
    SimplePreviewNode,
    SimpleSamplerInputs,
    SimpleSamplerNode,
    VAEDecodeInputs,
    VAEDecodeNode,
    VAEEncodeInputs,
    VAEEncodeNode,
)
from fabricatio_comfyui.models.graph.templates import BaseTxt2ImgGraph, Graph, GraphImg2Img, GraphSimple

__all__ = [
    "BaseGraph",
    "BasePromptedGraph",
    "BaseTxt2ImgGraph",
    "CLIPEncodeInputs",
    "CLIPEncodeNode",
    "CheckpointLoaderInputs",
    "CheckpointLoaderNode",
    "ControlNetApplyAdvancedInputs",
    "ControlNetApplyAdvancedNode",
    "ControlNetLoaderInputs",
    "ControlNetLoaderNode",
    "EmptyLatentInputs",
    "EmptyLatentNode",
    "Graph",
    "GraphImg2Img",
    "GraphSimple",
    "ImageScaleByInputs",
    "ImageScaleByNode",
    "Img2ImgDecodeInputs",
    "Img2ImgDecodeNode",
    "Img2ImgPreviewInputs",
    "Img2ImgPreviewNode",
    "Img2ImgSamplerInputs",
    "Img2ImgSamplerNode",
    "Img2ImgUpscaleInputs",
    "Img2ImgUpscaleNode",
    "InputLink",
    "KSamplerAdvancedNode",
    "LoadImageInputs",
    "LoadImageNode",
    "LoraLoaderInputs",
    "LoraLoaderNode",
    "LoraSpec",
    "NegativePromptInputs",
    "NegativePromptNode",
    "NodeInputs",
    "NodeMeta",
    "NodeRef",
    "PositivePromptInputs",
    "PositivePromptNode",
    "PreviewImageInputs",
    "PreviewImageNode",
    "RefineDecodeNode",
    "RefineSamplerInputs",
    "RefineSamplerNode",
    "RewireField",
    "SamplerInputs",
    "SimpleDecodeInputs",
    "SimpleDecodeNode",
    "SimplePreviewInputs",
    "SimplePreviewNode",
    "SimpleSamplerInputs",
    "SimpleSamplerNode",
    "VAEDecodeInputs",
    "VAEDecodeNode",
    "VAEEncodeInputs",
    "VAEEncodeNode",
    "WireNode",
]
