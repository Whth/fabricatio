"""Image upload, download, and inspection jobs for the ComfyUI client."""

import asyncio
import io
from pathlib import Path
from typing import Unpack

from PIL import Image

from fabricatio_comfyui.clients.endpoints import Endpoint
from fabricatio_comfyui.clients.transport import ComfyUITransport, _Files
from fabricatio_comfyui.models.comfyui import ExecutionResult, OutputImage, UploadResponse, ViewImageParams
from fabricatio_comfyui.models.kwargs_types import UploadKwargs, ViewImageKwargs

__all__ = ["ComfyUIFiles"]


class ComfyUIFiles(ComfyUITransport):
    """Upload, download, and inspect images on the server."""

    async def get_image(self, filename: str, **kwargs: Unpack[ViewImageKwargs]) -> bytes:
        """Download a generated image via ``GET /view``."""
        subfolder = kwargs.get("subfolder", "")
        image_type = kwargs.get("image_type", "output")
        params = ViewImageParams(filename=filename, subfolder=subfolder, type=image_type)
        result = await self._get(Endpoint.VIEW, params=params.to_params())
        if isinstance(result, dict):
            raise RuntimeError(f"Failed to retrieve image {filename}: {result}")
        return result

    async def upload_image(self, image_path: str | Path, **kwargs: Unpack[UploadKwargs]) -> UploadResponse:
        """Upload an image via ``POST /upload/image``."""
        image_type = kwargs.get("image_type", "input")
        overwrite = kwargs.get("overwrite", True)
        p = Path(image_path)
        with p.open("rb") as f:
            files: _Files = {"image": (p.name, f, "image/png")}
            data = {"type": image_type, "overwrite": str(overwrite).lower()}
            raw = await self._upload(Endpoint.UPLOAD_IMAGE, files=files, data=data)
        return UploadResponse.from_raw(raw)

    @staticmethod
    def _input_image_name(uploaded: UploadResponse) -> str:
        return f"{uploaded.subfolder}/{uploaded.name}" if uploaded.subfolder else uploaded.name

    @staticmethod
    def _reject_ambiguous_image(image: str | Path | None) -> None:
        if isinstance(image, str) and Path(image).is_file():
            raise ValueError(
                f"{image!r} names an existing local file — pass it as Path(...) to upload it, "
                "or pass the exact name of an image already in the server's input directory"
            )

    async def _image_dimensions(self, image: str | Path) -> tuple[int, int]:
        if isinstance(image, Path):
            with Image.open(image) as img:
                return img.size
        subfolder, _, filename = image.rpartition("/")
        raw = await self.get_image(filename=filename, subfolder=subfolder, image_type="input")
        with Image.open(io.BytesIO(raw)) as img:
            return img.size

    async def download_images(self, result: ExecutionResult, download_dir: str | Path) -> list[Path]:
        """Download all output images to *download_dir* concurrently; returns their local paths."""
        dst = Path(download_dir)
        dst.mkdir(parents=True, exist_ok=True)

        async def _fetch(img: OutputImage) -> Path:
            data = await self.get_image(filename=img.filename, subfolder=img.subfolder, image_type=img.type)
            path = dst / img.filename
            path.write_bytes(data)
            return path

        return await asyncio.gather(*(_fetch(img) for img in result.all_images()))

    async def download_first_image(self, result: ExecutionResult, download_dir: str | Path) -> Path | None:
        """Download the first output image and return its local path (``None`` when empty)."""
        paths = await self.download_images(result, download_dir)
        return paths[0] if paths else None
