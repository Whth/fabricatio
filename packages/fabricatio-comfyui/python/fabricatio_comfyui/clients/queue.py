"""Queue submission, polling, and server-status jobs for the ComfyUI client."""

import asyncio
from collections.abc import Iterable
from typing import Unpack

import httpx
from fabricatio_core.journal import logger

from fabricatio_comfyui.clients.endpoints import Endpoint
from fabricatio_comfyui.clients.transport import ComfyUITransport
from fabricatio_comfyui.config import comfyui_config
from fabricatio_comfyui.models.comfyui import ExecutionResult, HistoryEntry, PromptRequest, PromptResponse, QueueInfo
from fabricatio_comfyui.models.graph import BaseGraph
from fabricatio_comfyui.models.kwargs_types import PollKwargs

__all__ = ["ComfyUIQueue"]


class ComfyUIQueue(ComfyUITransport):
    """Queue graphs, poll execution to completion, and read server status."""

    async def _queue_and_wait(
        self, graphs: Iterable[BaseGraph], *, front: bool = False, timeout: float | None = None
    ) -> list[ExecutionResult]:
        return [await self._queue_one(graph, front=front, timeout=timeout) for graph in graphs]

    async def _queue_one(self, graph: BaseGraph, *, front: bool, timeout: float | None) -> ExecutionResult:
        """Queue one graph and wait for completion; a cancelled wait interrupts the server job."""
        req = PromptRequest(prompt=graph.to_api(), client_id=self.client_id(), front=front)
        data = await self._post(Endpoint.PROMPT, json_data=req.model_dump(exclude_unset=True))
        resp = PromptResponse.from_raw(data)
        try:
            return await self.wait_for_completion(resp.prompt_id, timeout=timeout)
        except asyncio.CancelledError:
            logger.info("ComfyUI generation cancelled — interrupting the server-side job")
            try:
                await self.interrupt()
            except httpx.HTTPError:
                logger.warn("Failed to interrupt ComfyUI after cancellation")
            raise

    async def get_queue_info(self) -> QueueInfo:
        """Get current queue status via ``GET /queue``."""
        return QueueInfo.from_raw(await self._get_json(Endpoint.QUEUE))

    async def get_history(self, prompt_id: str) -> HistoryEntry | None:
        """Get execution history via ``GET /history/{prompt_id}``."""
        raw = await self._get_json(f"{Endpoint.HISTORY}/{prompt_id}", Endpoint.HISTORY)
        return HistoryEntry.from_history_response(raw, prompt_id)

    async def interrupt(self) -> None:
        """Interrupt the currently running workflow via ``POST /interrupt``."""
        await self._post(Endpoint.INTERRUPT)

    async def wait_for_completion(self, prompt_id: str, **kwargs: Unpack[PollKwargs]) -> ExecutionResult:
        """Poll ``GET /history/{prompt_id}`` until completion."""
        poll_interval = kwargs.get("poll_interval", 1.0)
        effective_timeout = kwargs.get("timeout") or comfyui_config.timeout
        loop = asyncio.get_running_loop()
        deadline = loop.time() + effective_timeout
        while True:
            if loop.time() > deadline:
                raise TimeoutError(f"ComfyUI prompt {prompt_id} timed out after {effective_timeout}s")
            entry = await self.get_history(prompt_id)
            if entry is not None:
                return ExecutionResult.from_history(prompt_id, entry)
            await asyncio.sleep(poll_interval)
