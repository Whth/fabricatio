"""Concrete ComfyUI HTTP client — composition of the client job mixins."""

import asyncio
from dataclasses import dataclass
from functools import cache
from typing import final

from fabricatio_comfyui.client_base import ComfyUIClientBase
from fabricatio_comfyui.clients.controlnet import ComfyUIControlNet
from fabricatio_comfyui.clients.files import ComfyUIFiles
from fabricatio_comfyui.clients.generation import ComfyUIGeneration
from fabricatio_comfyui.clients.graphs import ComfyUIGraphs
from fabricatio_comfyui.clients.queue import ComfyUIQueue
from fabricatio_comfyui.clients.transport import ComfyUITransport

__all__ = ["ComfyUIHttpClient", "get_comfyui_client"]


@cache
def _cached_client_for_loop(loop: asyncio.AbstractEventLoop, base_url: str) -> "ComfyUIHttpClient":
    return ComfyUIHttpClient.create(base_url)


def get_comfyui_client(base_url: str) -> "ComfyUIHttpClient":
    """Return the shared client for *base_url* on the current event loop."""
    return _cached_client_for_loop(asyncio.get_running_loop(), base_url)


@final
@dataclass
class ComfyUIHttpClient(
    ComfyUIGeneration,
    ComfyUIGraphs,
    ComfyUIControlNet,
    ComfyUIFiles,
    ComfyUIQueue,
    ComfyUITransport,
    ComfyUIClientBase,
):
    """Async HTTP client for the ComfyUI REST API."""
