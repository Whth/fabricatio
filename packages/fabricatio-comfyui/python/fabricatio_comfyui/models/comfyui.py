"""Typed Pydantic models for the ComfyUI HTTP API."""

from collections.abc import Mapping
from typing import Self
from urllib.parse import urlencode

from fabricatio_core.models.generic import ScopedConfig
from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = ["ComfyUIScopedConfig", "ExecutionResult", "HistoryEntry", "HistoryNodeOutput", "HistoryStatus"]
__all__ += ["OutputImage", "PromptRequest", "PromptResponse", "QueueEntry", "QueueInfo", "SystemStats"]
__all__ += ["UploadResponse", "ViewImageParams"]


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, use_attribute_docstrings=True)

    @classmethod
    def from_raw(cls, data: Mapping[str, object]) -> Self:
        """Deserialize from a raw API response mapping."""
        return cls.model_validate(data)


class _ImageViewBase(_FrozenModel):
    filename: str
    """Image filename on the server."""

    subfolder: str = ""
    """Subfolder within the output directory."""

    type: str = "output"
    """Directory type: ``output``, ``input``, or ``temp``."""

    def to_params(self) -> dict[str, str]:
        """Serialize to query parameter dict."""
        return {"filename": self.filename, "subfolder": self.subfolder, "type": self.type}


class PromptRequest(_FrozenModel):
    """Request body for ``POST /prompt``."""

    prompt: dict[str, object]
    """The ComfyUI workflow graph (node_id -> class_type + inputs)."""

    client_id: str | None = None
    """WebSocket client ID for progress tracking."""

    front: bool = False
    """If True, enqueue at the front of the queue."""


class ViewImageParams(_ImageViewBase):
    """Query parameters for ``GET /view``."""


class PromptResponse(_FrozenModel):
    """Response from ``POST /prompt``."""

    prompt_id: str
    """UUID assigned to the queued prompt."""

    number: int = 0
    """Queue position number."""

    node_errors: dict[str, object] = Field(default_factory=dict)
    """Per-node validation errors (empty when valid).

    Server-supplied diagnostic data — ComfyUI does not publish a stable
    schema for per-node error payloads.
    """


class QueueEntry(_FrozenModel):
    """A single item in the execution queue."""

    number: int = 0
    """Queue position."""

    prompt_id: str = ""
    """Prompt UUID."""

    prompt: dict[str, object] = Field(default_factory=dict)
    """The workflow graph submitted."""

    extra_data: dict[str, object] = Field(default_factory=dict)
    """Extra metadata submitted with the prompt.

    Server-supplied opaque metadata; no client-side schema is published
    for ``extra_data`` payloads.
    """

    outputs_to_execute: list[str] = Field(default_factory=list)
    """Node IDs that will be executed."""

    @model_validator(mode="before")
    @classmethod
    def _from_tuple(cls, data: object) -> object:
        if isinstance(data, (list, tuple)):
            defaults = {"number": 0, "prompt_id": "", "prompt": {}, "extra_data": {}, "outputs_to_execute": []}
            return {k: (data[i] if i < len(data) else v) for i, (k, v) in enumerate(defaults.items())}
        return data


class QueueInfo(_FrozenModel):
    """Response from ``GET /queue``."""

    queue_running: list[QueueEntry] = Field(default_factory=list)
    """Currently executing prompts."""

    queue_pending: list[QueueEntry] = Field(default_factory=list)
    """Prompts waiting to execute."""


class HistoryStatus(_FrozenModel):
    """Execution status within a history entry."""

    status_str: str = "unknown"
    """Human-readable status: ``completed``, ``failed``, ``error``, etc."""

    completed: bool = False
    """Whether execution finished (success or failure)."""

    exception: str | None = None
    """Exception message if execution failed."""


class OutputImage(_ImageViewBase):
    """Metadata for a single generated output image."""

    def url_path(self) -> str:
        """Return the query string for the ``/view`` endpoint."""
        return urlencode(self.to_params())


class HistoryNodeOutput(_FrozenModel):
    """Output from a single node in the execution history."""

    images: list[OutputImage] = Field(default_factory=list)
    """Images produced by this node."""


class HistoryEntry(_FrozenModel):
    """A single entry from ``GET /history/{prompt_id}``."""

    status: HistoryStatus = Field(default_factory=HistoryStatus)
    """Execution status."""

    outputs: dict[str, HistoryNodeOutput] = Field(default_factory=dict)
    """Per-node outputs keyed by node ID."""

    @classmethod
    def from_history_response(cls, response: Mapping[str, object], prompt_id: str) -> Self | None:
        """Look up a prompt_id in a ``GET /history/{prompt_id}`` response."""
        entry = response.get(prompt_id)
        if entry is None:
            return None
        return cls.model_validate(entry)


class ExecutionResult(_FrozenModel):
    """Final result of a workflow execution."""

    prompt_id: str
    """UUID of the executed prompt."""

    outputs: dict[str, list[OutputImage]] = Field(default_factory=dict)
    """Output images keyed by node ID."""

    status: str | None = None
    """Execution status string."""

    error: str | None = None
    """Error message if execution failed."""

    @classmethod
    def from_history(cls, prompt_id: str, entry: HistoryEntry) -> Self:
        """Build an execution result from a history entry."""
        outputs: dict[str, list[OutputImage]] = {k: list(v.images) for k, v in entry.outputs.items() if v.images}
        return cls(prompt_id=prompt_id, outputs=outputs, status=entry.status.status_str, error=entry.status.exception)

    def all_images(self) -> list[OutputImage]:
        """Return all output images flattened across all nodes."""
        return [img for imgs in self.outputs.values() for img in imgs]

    def succeeded(self) -> bool:
        """Return whether the execution completed without error."""
        return self.status in ("completed", "success") and self.error is None


class UploadResponse(_FrozenModel):
    """Response from ``POST /upload/image``."""

    name: str
    """Uploaded filename."""

    subfolder: str = ""
    """Subfolder where the file was stored."""

    type: str = "input"
    """Directory type."""


class SystemStats(_FrozenModel):
    """Response from ``GET /system_stats``."""

    system: dict[str, object] = Field(default_factory=dict)
    """System info: OS, RAM, Python/PyTorch versions, etc.

    The ComfyUI ``/system_stats`` payload is unstructured and varies by
    server build.
    """

    devices: list[dict[str, object]] = Field(default_factory=list)
    """GPU/device information; per-device keys have no published schema."""


class ComfyUIScopedConfig(ScopedConfig):
    """Per-instance ComfyUI settings with hierarchical fallback."""

    download_dir: str | None = None
    """Default directory for generated images.

    Used by :meth:`UseComfyUI.generate_image` when no per-call
    ``download_dir`` is given; the directory is created on demand.
    """
