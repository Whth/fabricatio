"""Workflow-template construction and knob application for the ComfyUI client."""

from typing import Unpack

from fabricatio_core.utils import first_available

from fabricatio_comfyui.config import comfyui_config

# fmt: off
from fabricatio_comfyui.models.anima import AnimaGraph
from fabricatio_comfyui.models.controlnet import ControlNetSpec
from fabricatio_comfyui.models.graph import BasePromptedGraph, BaseTxt2ImgGraph, Graph, GraphSimple, LoraSpec
from fabricatio_comfyui.models.kwargs_types import Img2ImgKwargs, TemplateKwargs
from fabricatio_comfyui.models.resolution import resolve_canvas

# fmt: on

__all__ = ["ComfyUIGraphs"]

type _TK = TemplateKwargs
type _Loras = list[LoraSpec] | None
type _Prompted = BaseTxt2ImgGraph | AnimaGraph


class ComfyUIGraphs:
    """Build workflow templates and apply typed knobs to them."""

    def _apply_common[T: BasePromptedGraph](self, template: T, *, checkpoint: str | None, loras: _Loras) -> T:
        if checkpoint is not None:
            template.with_checkpoint(checkpoint)
        for spec in loras or ():
            template.with_lora(spec.lora_name, strength=spec.strength)
        return template

    @staticmethod
    def _resolve_checkpoint(checkpoint: str | None) -> str | None:
        """Return *checkpoint*, falling back to the configured default checkpoint."""
        return checkpoint or comfyui_config.checkpoint

    def _default_template(self, *, checkpoint: str | None, loras: _Loras = None) -> Graph:
        return self._apply_common(Graph.default(), checkpoint=self._resolve_checkpoint(checkpoint), loras=loras)

    def _simple_template(self, *, checkpoint: str | None, loras: _Loras = None) -> GraphSimple:
        return self._apply_common(GraphSimple.default(), checkpoint=self._resolve_checkpoint(checkpoint), loras=loras)

    def _anima_template(
        self, *, checkpoint: str | None = None, clip: str | None = None, vae: str | None = None, loras: _Loras
    ) -> AnimaGraph:
        checkpoint_name = checkpoint or comfyui_config.checkpoint or comfyui_config.anima_checkpoint
        if checkpoint_name is None:
            raise ValueError(
                "generate_anima needs a checkpoint: pass checkpoint= or set [ext.comfyui] checkpoint or anima_checkpoint"
            )
        clip_name = clip or comfyui_config.anima_clip
        if clip_name is None:
            raise ValueError("generate_anima needs a CLIP: pass clip= or set [ext.comfyui] anima_clip")
        vae_name = vae or comfyui_config.anima_vae
        if vae_name is None:
            raise ValueError("generate_anima needs a VAE: pass vae= or set [ext.comfyui] anima_vae")
        template = AnimaGraph.default().with_checkpoint(checkpoint_name).with_clip(clip_name).with_vae(vae_name)
        return self._apply_common(template, checkpoint=checkpoint_name, loras=loras)

    @staticmethod
    def _prompted_copy[T: BasePromptedGraph](template: T, prompt: str) -> T:
        """Deep-copy *template* and set its positive prompt when *prompt* is non-empty."""
        graph = template.model_copy(deep=True)
        if prompt:
            graph.with_positive_prompt(prompt)
        return graph

    @staticmethod
    def _apply_knobs(
        graph: BasePromptedGraph, kwargs: TemplateKwargs | Img2ImgKwargs, controlnet: ControlNetSpec | None
    ) -> None:
        """Apply the negative-prompt, sampler, and ControlNet knobs shared by both generation paths."""
        if (negative_prompt := kwargs.get("negative_prompt")) is not None:
            graph.with_negative_prompt(negative_prompt)
        graph.with_sampler(seed=kwargs.get("seed"), steps=kwargs.get("steps"), cfg=kwargs.get("cfg"))
        if controlnet is not None:
            graph.with_controlnet(controlnet)

    def _render_graph(
        self, prompt: str, *, template: _Prompted, controlnet: ControlNetSpec | None = None, **kwargs: Unpack[_TK]
    ) -> _Prompted:
        """Copy *template* and apply every knob; returns the graph to queue."""
        graph = self._prompted_copy(template, prompt)
        size_mp = first_available((kwargs.get("mp"), comfyui_config.mp), raise_exception=False)
        size_prop = first_available((kwargs.get("prop"), comfyui_config.prop), raise_exception=False)
        if size_mp is not None or size_prop is not None:
            base = (graph.latent.inputs.width, graph.latent.inputs.height)
            width, height = resolve_canvas(mp=size_mp, prop=size_prop, base=base, scale=template.output_scale())
            graph.with_resolution(width=width, height=height)
        self._apply_knobs(graph, kwargs, controlnet)
        return graph
