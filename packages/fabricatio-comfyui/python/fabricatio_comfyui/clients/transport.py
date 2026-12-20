"""Session and raw HTTP transport for the ComfyUI client."""

from dataclasses import dataclass
from typing import IO, Self

import httpx
from fabricatio_core.utils import first_available

from fabricatio_comfyui.config import comfyui_config

__all__ = ["ComfyUITransport"]

type _Json = dict[str, object]
type _Files = dict[str, tuple[str, IO[bytes], str]]


@dataclass
class ComfyUITransport:
    """Shared ``httpx`` session and raw request helpers."""

    source: httpx.AsyncClient

    @classmethod
    def create(cls, base_url: str | None = None) -> Self:
        """Build a client from the global :data:`comfyui_config`."""
        client = httpx.AsyncClient(
            base_url=first_available((base_url, comfyui_config.base_url)).rstrip("/"),
            timeout=httpx.Timeout(comfyui_config.timeout),
        )
        return cls(source=client)

    def client_id(self) -> str:
        """Return the client ID derived from the configured server URL."""
        return comfyui_config.base_url.rstrip("/").lower()

    async def aclose(self) -> None:
        """Close the underlying ``httpx.AsyncClient`` connection pool."""
        await self.source.aclose()

    async def _post(
        self,
        path: str,
        *,
        json_data: _Json | None = None,
        body: bytes | None = None,
        files: _Files | None = None,
        data: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> _Json:
        resp = await self.source.post(path, json=json_data, content=body, files=files, data=data, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    async def _get(
        self, path: str, *, params: dict[str, str] | None = None, timeout: float | None = None
    ) -> _Json | bytes:
        resp = await self.source.get(path, params=params, timeout=timeout)
        resp.raise_for_status()
        ct = resp.headers.get("content-type", "")
        if ct.startswith("image/") or ct.startswith("application/octet"):
            return resp.content
        return resp.json()

    async def _upload(
        self, path: str, *, files: _Files, data: dict[str, str] | None = None, timeout: float | None = None
    ) -> _Json:
        return await self._post(path, files=files, data=data, timeout=timeout)

    async def _get_json(self, path: str, label: str | None = None) -> _Json:
        raw = await self._get(path)
        if isinstance(raw, bytes):
            raise RuntimeError(f"Unexpected binary response from {label or path}: {len(raw)} bytes")
        return raw
