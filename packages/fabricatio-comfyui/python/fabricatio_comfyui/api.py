"""Module-level one-shot functions for fabricatio-comfyui."""

from pathlib import Path
from typing import Unpack, overload

from fabricatio_core.journal import logger
from fabricatio_core.utils import ok

from fabricatio_comfyui.config import comfyui_config
from fabricatio_comfyui.http_client import ComfyUIHttpClient, get_comfyui_client
from fabricatio_comfyui.models.comfyui import ExecutionResult
from fabricatio_comfyui.models.kwargs_types import GenerateKwargs, Img2ImgGenerateKwargs

__all__ = ["generate_anima_image", "generate_image", "generate_img2img", "generate_simple_image"]

type _Dir = str | Path | None
type _Paths = Path | list[Path | None] | None
type _StrOpt = str | None
type _GK = GenerateKwargs
type _IGK = Img2ImgGenerateKwargs


async def _download_paths(
    client: ComfyUIHttpClient, prompt: str | list[str], results: list[ExecutionResult], target: str | Path
) -> _Paths:
    paths: list[Path | None] = []
    for result in results:
        if not result.succeeded():
            logger.error(f"ComfyUI generation failed: {result.error}")
            paths.append(None)
            continue
        path = await client.download_first_image(result, target)
        if path is None:
            logger.error("ComfyUI generation finished without output images")
            paths.append(None)
            continue
        logger.info(f"ComfyUI generation completed: {path}")
        paths.append(path)
    return paths[0] if isinstance(prompt, str) else paths


def _target_and_client(download_dir: _Dir, func_name: str) -> tuple[ComfyUIHttpClient, str | Path]:
    target = ok(
        download_dir or comfyui_config.download_dir,
        f"{func_name} needs a download directory: pass download_dir= or set [ext.comfyui] download_dir",
    )
    return get_comfyui_client(comfyui_config.base_url), target


@overload
async def generate_image(prompt: str, download_dir: _Dir = None, **kwargs: Unpack[_GK]) -> Path | None: ...


@overload
async def generate_image(prompt: list[str], download_dir: _Dir = None, **kwargs: Unpack[_GK]) -> list[Path | None]: ...


async def generate_image(prompt: str | list[str], download_dir: _Dir = None, **kwargs: Unpack[_GK]) -> _Paths:
    """Generate image(s) with the bundled two-pass workflow."""
    client, target = _target_and_client(download_dir, "generate_image")
    results = await client.generate(prompt, **kwargs)
    return await _download_paths(client, prompt, results, target)


@overload
async def generate_simple_image(prompt: str, download_dir: _Dir = None, **kwargs: Unpack[_GK]) -> Path | None: ...


@overload
async def generate_simple_image(
    prompt: list[str], download_dir: _Dir = None, **kwargs: Unpack[_GK]
) -> list[Path | None]: ...


async def generate_simple_image(prompt: str | list[str], download_dir: _Dir = None, **kwargs: Unpack[_GK]) -> _Paths:
    """Generate image(s) with the bundled single-pass workflow."""
    client, target = _target_and_client(download_dir, "generate_simple_image")
    results = await client.generate_simple(prompt, **kwargs)
    return await _download_paths(client, prompt, results, target)


@overload
async def generate_anima_image(
    prompt: str, download_dir: _Dir = None, *, clip: _StrOpt = None, vae: _StrOpt = None, **kwargs: Unpack[_GK]
) -> Path | None: ...


@overload
async def generate_anima_image(
    prompt: list[str], download_dir: _Dir = None, *, clip: _StrOpt = None, vae: _StrOpt = None, **kwargs: Unpack[_GK]
) -> list[Path | None]: ...


async def generate_anima_image(
    prompt: str | list[str],
    download_dir: _Dir = None,
    *,
    clip: _StrOpt = None,
    vae: _StrOpt = None,
    **kwargs: Unpack[_GK],
) -> _Paths:
    """Generate image(s) with the bundled anima workflow."""
    client, target = _target_and_client(download_dir, "generate_anima_image")
    results = await client.generate_anima(prompt, clip=clip, vae=vae, **kwargs)
    return await _download_paths(client, prompt, results, target)


@overload
async def generate_img2img(
    prompt: str, image: str | Path, download_dir: _Dir = None, *, denoise: float | None = None, **kwargs: Unpack[_IGK]
) -> Path | None: ...


@overload
async def generate_img2img(
    prompt: list[str],
    image: str | Path,
    download_dir: _Dir = None,
    *,
    denoise: float | None = None,
    **kwargs: Unpack[_IGK],
) -> list[Path | None]: ...


async def generate_img2img(
    prompt: str | list[str],
    image: str | Path,
    download_dir: _Dir = None,
    *,
    denoise: float | None = None,
    **kwargs: Unpack[_IGK],
) -> _Paths:
    """Refine *image* into image(s) with the bundled img2img workflow."""
    client, target = _target_and_client(download_dir, "generate_img2img")
    results = await client.generate_img2img(prompt, image, denoise=denoise, **kwargs)
    return await _download_paths(client, prompt, results, target)
