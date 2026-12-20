"""ComfyUI capability mixin."""

from pathlib import Path
from typing import Unpack, overload

from fabricatio_core.utils import first_available

from fabricatio_comfyui.api import generate_anima_image, generate_image, generate_img2img, generate_simple_image
from fabricatio_comfyui.config import comfyui_config
from fabricatio_comfyui.models.comfyui import ComfyUIScopedConfig
from fabricatio_comfyui.models.kwargs_types import GenerateKwargs, Img2ImgGenerateKwargs

__all__ = ["UseComfyUI"]

type _Dir = str | Path | None
type _Paths = Path | list[Path | None] | None
type _Prompts = str | list[str]
type _StrOpt = str | None
type _SP = str | Path
type _Fl = float | None
type _GK = GenerateKwargs
type _IGK = Img2ImgGenerateKwargs


class UseComfyUI(ComfyUIScopedConfig):
    """ComfyUI capability mixin — fetches the shared client on demand."""

    def _resolve_download_dir(self, download_dir: _Dir, func_name: str) -> _SP:
        return first_available(
            (download_dir, self.download_dir, comfyui_config.download_dir),
            f"{func_name} needs a download directory: pass download_dir=, set [ext.comfyui] download_dir, "
            "or set a download_dir on the Role",
        )

    @overload
    async def generate_image(self, prompt: str, download_dir: _Dir = None, **kwargs: Unpack[_GK]) -> Path | None: ...

    @overload
    async def generate_image(
        self, prompt: list[str], download_dir: _Dir = None, **kwargs: Unpack[_GK]
    ) -> list[Path | None]: ...

    async def generate_image(self, prompt: str | list[str], download_dir: _Dir = None, **kwargs: Unpack[_GK]) -> _Paths:
        """Generate image(s) from typed knobs and return their downloaded paths."""
        target = self._resolve_download_dir(download_dir, "generate_image")
        return await generate_image(prompt, download_dir=target, **kwargs)

    @overload
    async def generate_simple_image(
        self, prompt: str, download_dir: _Dir = None, **kwargs: Unpack[_GK]
    ) -> Path | None: ...

    @overload
    async def generate_simple_image(
        self, prompt: list[str], download_dir: _Dir = None, **kwargs: Unpack[_GK]
    ) -> list[Path | None]: ...

    async def generate_simple_image(
        self, prompt: str | list[str], download_dir: _Dir = None, **kwargs: Unpack[_GK]
    ) -> _Paths:
        """Generate image(s) with the bundled single-pass workflow."""
        target = self._resolve_download_dir(download_dir, "generate_simple_image")
        return await generate_simple_image(prompt, download_dir=target, **kwargs)

    @overload
    async def generate_anima_image(
        self,
        prompt: str,
        download_dir: _Dir = None,
        *,
        clip: _StrOpt = None,
        vae: _StrOpt = None,
        **kwargs: Unpack[_GK],
    ) -> Path | None: ...

    @overload
    async def generate_anima_image(
        self,
        prompt: list[str],
        download_dir: _Dir = None,
        *,
        clip: _StrOpt = None,
        vae: _StrOpt = None,
        **kwargs: Unpack[_GK],
    ) -> list[Path | None]: ...

    async def generate_anima_image(
        self,
        prompt: _Prompts,
        download_dir: _Dir = None,
        *,
        clip: _StrOpt = None,
        vae: _StrOpt = None,
        **kwargs: Unpack[_GK],
    ) -> _Paths:
        """Generate image(s) with the bundled anima workflow."""
        target = self._resolve_download_dir(download_dir, "generate_anima_image")
        return await generate_anima_image(prompt, download_dir=target, clip=clip, vae=vae, **kwargs)

    @overload
    async def generate_img2img(
        self, prompt: str, image: _SP, download_dir: _Dir = None, *, denoise: _Fl = None, **kwargs: Unpack[_IGK]
    ) -> Path | None: ...

    @overload
    async def generate_img2img(
        self, prompt: list[str], image: _SP, download_dir: _Dir = None, *, denoise: _Fl = None, **kwargs: Unpack[_IGK]
    ) -> list[Path | None]: ...

    async def generate_img2img(
        self,
        prompt: str | list[str],
        image: _SP,
        download_dir: _Dir = None,
        *,
        denoise: _Fl = None,
        **kwargs: Unpack[_IGK],
    ) -> _Paths:
        """Refine *image* into image(s) and return their downloaded paths."""
        target = self._resolve_download_dir(download_dir, "generate_img2img")
        return await generate_img2img(prompt, image, download_dir=target, denoise=denoise, **kwargs)
