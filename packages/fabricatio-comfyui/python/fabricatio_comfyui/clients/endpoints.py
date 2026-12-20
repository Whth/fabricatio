"""ComfyUI REST endpoints spoken by the client parts."""

from enum import StrEnum

__all__ = ["Endpoint"]


class Endpoint(StrEnum):
    """REST API paths exposed by the ComfyUI server."""

    HISTORY = "/history"
    INTERRUPT = "/interrupt"
    PROMPT = "/prompt"
    QUEUE = "/queue"
    UPLOAD_IMAGE = "/upload/image"
    VIEW = "/view"
