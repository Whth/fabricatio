"""High-level generation jobs for the ComfyUI client."""

from pathlib import Path
from typing import Unpack

from fabricatio_core.utils import fallback_kwargs

from fabricatio_comfyui.clients.controlnet import ComfyUIControlNet
from fabricatio_comfyui.clients.graphs import ComfyUIGraphs
from fabricatio_comfyui.clients.queue import ComfyUIQueue
from fabricatio_comfyui.config import comfyui_config

# fmt: off
from fabricatio_comfyui.models.anima import AnimaGraph
from fabricatio_comfyui.models.comfyui import ExecutionResult
from fabricatio_comfyui.models.graph import BaseTxt2ImgGraph, GraphImg2Img
from fabricatio_comfyui.models.kwargs_types import Img2ImgKwargs, TemplateKwargs

# fmt: on

__all__ = ["ComfyUIGeneration"]

type _TK = TemplateKwargs
type _Prompted = BaseTxt2ImgGraph | AnimaGraph


class ComfyUIGeneration(ComfyUIGraphs, ComfyUIControlNet, ComfyUIQueue):
    """Public ``generate*`` operations assembled from the other client parts."""

    async def _submit_txt2img(
        self, prompt: str | list[str], template: _Prompted, *, front: bool, timeout: float | None, **kwargs: Unpack[_TK]
    ) -> list[ExecutionResult]:
        prompts = [prompt] if isinstance(prompt, str) else list(prompt)
        controlnet = await self._prepare_controlnet(kwargs)
        graphs = (self._render_graph(one, template=template, controlnet=controlnet, **kwargs) for one in prompts)
        return await self._queue_and_wait(graphs, front=front, timeout=timeout)

    async def generate(
        self, prompt: str | list[str], *, front: bool = False, timeout: float | None = None, **kwargs: Unpack[_TK]
    ) -> list[ExecutionResult]:
        """Queue one or more prompts on the bundled two-pass template and poll each to completion."""
        template = self._default_template(checkpoint=kwargs.get("checkpoint"), loras=kwargs.get("loras"))
        return await self._submit_txt2img(prompt, template, front=front, timeout=timeout, **kwargs)

    async def generate_simple(
        self, prompt: str | list[str], *, front: bool = False, timeout: float | None = None, **kwargs: Unpack[_TK]
    ) -> list[ExecutionResult]:
        """Queue one or more prompts on the bundled single-pass template and poll each to completion."""
        template = self._simple_template(checkpoint=kwargs.get("checkpoint"), loras=kwargs.get("loras"))
        return await self._submit_txt2img(prompt, template, front=front, timeout=timeout, **kwargs)

    async def generate_anima(
        self,
        prompt: str | list[str],
        *,
        clip: str | None = None,
        vae: str | None = None,
        front: bool = False,
        timeout: float | None = None,
        **kwargs: Unpack[_TK],
    ) -> list[ExecutionResult]:
        """Queue one or more prompts on the bundled anima template and poll each to completion."""
        template = self._anima_template(
            checkpoint=kwargs.get("checkpoint"), clip=clip, vae=vae, loras=kwargs.get("loras")
        )
        return await self._submit_txt2img(prompt, template, front=front, timeout=timeout, **kwargs)

    async def generate_img2img(
        self,
        prompt: str | list[str],
        image: str | Path,
        *,
        denoise: float | None = None,
        front: bool = False,
        timeout: float | None = None,
        **kwargs: Unpack[Img2ImgKwargs],
    ) -> list[ExecutionResult]:
        """Queue one or more img2img prompts against *image* and poll each to completion."""
        prompts = [prompt] if isinstance(prompt, str) else list(prompt)
        self._reject_ambiguous_image(image)
        template = self._apply_common(
            GraphImg2Img.default(),
            checkpoint=self._resolve_checkpoint(kwargs.get("checkpoint")),
            loras=kwargs.get("loras"),
        )
        kwargs = fallback_kwargs(kwargs, mp=comfyui_config.mp)
        size_mp = kwargs.get("mp")
        if size_mp is not None:
            template.with_target_mp(size_mp, image_size=await self._image_dimensions(image))
        if isinstance(image, Path):
            template.with_image(self._input_image_name(await self.upload_image(image)))
        else:
            template.with_image(image)
        controlnet = await self._prepare_controlnet(kwargs)
        self._apply_knobs(template, kwargs, controlnet)
        if denoise is not None:
            template.with_denoise(denoise)
        graphs = (self._prompted_copy(template, one) for one in prompts)
        return await self._queue_and_wait(graphs, front=front, timeout=timeout)
