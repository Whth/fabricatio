"""ComfyUI API integration for Fabricatio."""

from fabricatio_comfyui.actions import GenerateControlNetImage, GenerateImage
from fabricatio_comfyui.api import generate_anima_image, generate_image, generate_img2img, generate_simple_image
from fabricatio_comfyui.capabilities.comfyui import UseComfyUI
from fabricatio_comfyui.capabilities.loras import ChooseLoras
from fabricatio_comfyui.client_base import ComfyUIClientBase
from fabricatio_comfyui.config import ComfyUIConfig, comfyui_config
from fabricatio_comfyui.http_client import ComfyUIHttpClient

# fmt: off
from fabricatio_comfyui.models import ControlNetSpec, ExecutionResult, HistoryEntry, LoraCatalog, LoraEntry, LoraSelection, OutputImage, PromptResponse, QueueInfo, SketchSpec, SystemStats, UploadResponse  # isort: skip
# fmt: on

# fmt: off
__all__ = [
    "ChooseLoras", "ComfyUIClientBase", "ComfyUIConfig", "ComfyUIHttpClient", "ControlNetSpec", "ExecutionResult",
    "GenerateControlNetImage", "GenerateImage", "HistoryEntry", "LoraCatalog", "LoraEntry", "LoraSelection",
    "OutputImage", "PromptResponse", "QueueInfo", "SketchSpec", "SystemStats", "UploadResponse", "UseComfyUI",
    "comfyui_config", "generate_anima_image", "generate_image", "generate_img2img", "generate_simple_image",
]
# fmt: on
