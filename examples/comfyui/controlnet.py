"""Generate an image with ControlNet using the one-shot function API.

Boot ComfyUI on 127.0.0.1:8188 (the default), then run:

    uv run --no-sync python examples/comfyui/controlnet.py

The ControlNet model must be installed on the server, and the reference
image is uploaded from ``./inputs/pose.png`` before the bundled template
is submitted.
"""

import asyncio
from pathlib import Path

from fabricatio_comfyui import generate_image


async def main() -> None:
    """Generate one ControlNet-guided image and print its local path."""
    path = await generate_image(
        "masterpiece, best quality, a calm mountain landscape at sunrise",
        negative_prompt="worst quality, blurry",
        controlnet_model="control_v11p_sd15_openpose.safetensors",
        controlnet_image=Path("./inputs/pose.png"),
        controlnet_strength=0.8,
        download_dir="./outputs",
    )
    if path is None:
        raise SystemExit("generation failed")
    print(path)


if __name__ == "__main__":
    asyncio.run(main())
