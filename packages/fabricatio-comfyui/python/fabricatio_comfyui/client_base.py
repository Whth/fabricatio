"""Abstract interface for the ComfyUI HTTP client."""

from abc import ABC, abstractmethod
from pathlib import Path
from types import TracebackType
from typing import Self, Unpack

from fabricatio_comfyui.models.comfyui import ExecutionResult, HistoryEntry, QueueInfo, UploadResponse

# fmt: off
from fabricatio_comfyui.models.kwargs_types import Img2ImgKwargs, PollKwargs, TemplateKwargs, UploadKwargs, ViewImageKwargs  # isort: skip
# fmt: on

__all__ = ["ComfyUIClientBase"]

type _TK = TemplateKwargs


class ComfyUIClientBase(ABC):
    """Abstract async ComfyUI HTTP client."""

    @abstractmethod
    async def aclose(self) -> None:
        """Close the underlying connection pool."""

    async def __aenter__(self) -> Self:
        """Enter async context — returns ``self``."""
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: TracebackType | None
    ) -> None:
        """Exit async context — closes the connection pool."""
        await self.aclose()

    @abstractmethod
    async def generate(
        self, prompt: str | list[str], *, front: bool = False, timeout: float | None = None, **kwargs: Unpack[_TK]
    ) -> list[ExecutionResult]:
        """Queue one or more prompts and poll each to completion."""

    @abstractmethod
    async def generate_simple(
        self, prompt: str | list[str], *, front: bool = False, timeout: float | None = None, **kwargs: Unpack[_TK]
    ) -> list[ExecutionResult]:
        """Queue one or more prompts on the bundled single-pass template."""

    @abstractmethod
    async def generate_anima(
        self,
        prompt: str | list[str],
        *,
        clip: str | None = None,
        vae: str | None = None,
        front: bool = False,
        timeout: float | None = None,
        **kwargs: Unpack[TemplateKwargs],
    ) -> list[ExecutionResult]:
        """Queue one or more prompts on the bundled anima template."""

    @abstractmethod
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
        """Queue one or more prompts refining *image* and poll each to completion."""

    @abstractmethod
    async def get_queue_info(self) -> QueueInfo:
        """Get current queue status via ``GET /queue``."""

    @abstractmethod
    async def get_history(self, prompt_id: str) -> HistoryEntry | None:
        """Get execution history via ``GET /history/{prompt_id}``."""

    @abstractmethod
    async def interrupt(self) -> None:
        """Interrupt the currently running workflow via ``POST /interrupt``."""

    @abstractmethod
    async def get_image(self, filename: str, **kwargs: Unpack[ViewImageKwargs]) -> bytes:
        """Download a generated image via ``GET /view``."""

    @abstractmethod
    async def upload_image(self, image_path: str | Path, **kwargs: Unpack[UploadKwargs]) -> UploadResponse:
        """Upload an image via ``POST /upload/image``."""

    @abstractmethod
    async def wait_for_completion(self, prompt_id: str, **kwargs: Unpack[PollKwargs]) -> ExecutionResult:
        """Poll ``GET /history/{prompt_id}`` until completion."""

    @abstractmethod
    async def download_images(self, result: ExecutionResult, download_dir: str | Path) -> list[Path]:
        """Download all output images from *result* to *download_dir* concurrently."""

    @abstractmethod
    async def download_first_image(self, result: ExecutionResult, download_dir: str | Path) -> Path | None:
        """Download the first output image and return its local path, or ``None`` when empty."""
