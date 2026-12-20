"""Integration tests for ControlNet with the bundled ComfyUI graphs."""

from pathlib import Path
from typing import cast
from unittest.mock import patch

import _comfyui_support as support
import pytest
from fabricatio_comfyui.api import generate_image as api_generate_image
from fabricatio_comfyui.capabilities.comfyui import UseComfyUI
from fabricatio_comfyui.config import ComfyUIConfig
from fabricatio_comfyui.http_client import ComfyUIHttpClient
from pydantic import ValidationError


async def test_bundled_generate_with_controlnet_uploads_path_and_rewires(tmp_path: Path) -> None:
    """All ControlNet knobs apply, a Path reference image uploads, and samplers rewire through apply."""
    client, captured = ComfyUIHttpClient.create(None), []
    pose = tmp_path / "pose.png"
    pose.write_bytes(b"fake-png")
    config = support.clean_config()
    upload = {"name": "pose.png", "subfolder": "refs", "type": "input"}
    with support.patched_client(client, captured, config=config, upload=upload) as (_p, _g, mock_upload, _i):
        results = await client.generate(
            "a cat",
            negative_prompt="ugly",
            checkpoint="model.safetensors",
            seed=7,
            steps=20,
            cfg=6.5,
            controlnet_model="openpose.safetensors",
            controlnet_image=pose,
            controlnet_strength=0.75,
        )
    assert len(results) == 1
    assert results[0].succeeded()
    mock_upload.assert_called_once()
    support.request_no_union_artifacts(captured[0])
    assert support.request_inputs(captured[0], "loader")["ckpt_name"] == "model.safetensors"
    assert support.request_inputs(captured[0], "positive")["text"] == "a cat"
    assert support.request_inputs(captured[0], "negative")["text"] == "ugly"
    assert support.request_inputs(captured[0], "controlnet_loader") == {"control_net_name": "openpose.safetensors"}
    assert support.request_inputs(captured[0], "controlnet_image") == {"image": "refs/pose.png"}
    assert support.request_inputs(captured[0], "controlnet_apply") == {
        "positive": ("positive", 0),
        "negative": ("negative", 0),
        "control_net": ("controlnet_loader", 0),
        "image": ("controlnet_image", 0),
        "strength": 0.75,
        "start_percent": 0.0,
        "end_percent": 1.0,
        "vae": ("loader", 2),
    }
    for sampler in ("sampler_base", "sampler_refine"):
        sampler_inputs = support.request_inputs(captured[0], sampler)
        assert sampler_inputs["positive"] == ("controlnet_apply", 0)
        assert sampler_inputs["negative"] == ("controlnet_apply", 1)
        assert (sampler_inputs["noise_seed"], sampler_inputs["steps"], sampler_inputs["cfg"]) == (7, 20, 6.5)


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({}, ("cfg-cn.safetensors", "cfg-pose.png", 0.4)),
        (
            {
                "controlnet_model": "call-cn.safetensors",
                "controlnet_image": "call-pose.png",
                "controlnet_strength": 0.0,
            },
            ("call-cn.safetensors", "call-pose.png", 0.0),
        ),
    ],
)
async def test_controlnet_config_defaults_and_per_call_override(
    kwargs: dict[str, object], expected: tuple[str, str, float]
) -> None:
    """Unset ControlNet knobs resolve from comfyui_config; per-call values win."""
    client, captured = ComfyUIHttpClient.create(None), []
    config = support.clean_config(
        controlnet_model="cfg-cn.safetensors", controlnet_image="cfg-pose.png", controlnet_strength=0.4
    )
    with support.patched_client(client, captured, config=config):
        await client.generate("a cat", **kwargs)
    support.assert_no_union_artifacts(cast("dict[str, object]", captured[0]["prompt"]))
    support.assert_controlnet_branch(captured[0], *expected)


async def test_generate_without_controlnet_omits_branch() -> None:
    """No ControlNet nodes are submitted when every ControlNet field is unset."""
    client, captured = ComfyUIHttpClient.create(None), []
    with support.patched_client(client, captured, config=support.clean_config()):
        await client.generate("a cat")
    prompt = cast("dict[str, object]", captured[0]["prompt"])
    assert not any(node_id.startswith("controlnet") for node_id in prompt)


@pytest.mark.parametrize("local_file", [True, False])
async def test_controlnet_invalid_inputs_rejected_before_request(tmp_path: Path, local_file: bool) -> None:
    """Ambiguous str images and negative strengths are rejected before any request."""
    client = ComfyUIHttpClient.create(None)
    kwargs: dict[str, object] = {"controlnet_model": "openpose.safetensors"}
    if local_file:
        (tmp_path / "pose.png").write_bytes(b"png")
        kwargs["controlnet_image"], raises, match = str(tmp_path / "pose.png"), ValueError, "Path"
    else:
        kwargs["controlnet_image"], kwargs["controlnet_strength"] = "pose.png", -0.1
        raises, match = ValidationError, None
    config = support.clean_config()
    with support.patched_client(client, config=config) as (mock_post, _g, _u, _i), pytest.raises(raises, match=match):
        await client.generate("a cat", **kwargs)
    mock_post.assert_not_called()


async def test_img2img_with_controlnet_applies_branch(tmp_path: Path) -> None:
    """Img2img applies a resolved ControlNet branch and rewires its sampler."""
    client, captured = ComfyUIHttpClient.create(None), []
    source = tmp_path / "src.png"
    source.write_bytes(b"fake-src")
    with support.patched_client(
        client, captured, config=support.clean_config(), upload={"name": "src.png", "subfolder": "", "type": "input"}
    ):
        results = await client.generate_img2img(
            "a cat",
            source,
            seed=5,
            controlnet_model="openpose.safetensors",
            controlnet_image="pose.png",
            controlnet_strength=0.6,
        )
    assert results[0].succeeded()
    support.assert_no_union_artifacts(cast("dict[str, object]", captured[0]["prompt"]))
    assert support.request_inputs(captured[0], "load_image")["image"] == "src.png"
    support.assert_controlnet_branch(captured[0], "openpose.safetensors", "pose.png", 0.6)
    assert support.request_inputs(captured[0], "sampler")["positive"] == ("controlnet_apply", 0)
    assert support.request_inputs(captured[0], "sampler")["negative"] == ("controlnet_apply", 1)
    assert support.request_inputs(captured[0], "sampler")["noise_seed"] == 5


@pytest.mark.parametrize(
    ("method", "extra", "sampler", "strength"),
    [
        ("simple", {}, "sampler_base", 0.5),
        (
            "anima",
            {"checkpoint": "anima.safetensors", "clip": "clip.safetensors", "vae": "vae.safetensors"},
            "sampler",
            0.55,
        ),
    ],
)
async def test_single_pass_templates_apply_controlnet_branch(
    method: str, extra: dict[str, object], sampler: str, strength: float
) -> None:
    """The single-pass and anima templates insert and rewire a ControlNet branch."""
    client, captured = ComfyUIHttpClient.create(None), []
    with support.patched_client(client, captured, config=support.clean_config()):
        cn = {"controlnet_model": "openpose.safetensors", "controlnet_image": "pose.png"}
        kwargs = {**cn, "controlnet_strength": strength, **extra}
        results = await getattr(client, f"generate_{method}")("a cat", **kwargs)
    assert results[0].succeeded()
    support.assert_no_union_artifacts(cast("dict[str, object]", captured[0]["prompt"]))
    support.assert_controlnet_branch(captured[0], "openpose.safetensors", "pose.png", strength)
    assert support.request_inputs(captured[0], sampler)["positive"] == ("controlnet_apply", 0)
    assert support.request_inputs(captured[0], sampler)["negative"] == ("controlnet_apply", 1)


def test_config_validates_controlnet_strength() -> None:
    """ComfyUIConfig rejects negative ControlNet strength and accepts zero."""
    support.assert_raises(ValidationError, lambda: ComfyUIConfig.model_validate({"controlnet_strength": -0.1}))
    config = ComfyUIConfig.model_validate({"controlnet_strength": 0.0})
    assert config.controlnet_strength == 0.0


@pytest.mark.parametrize(("via", "strength"), [("api", 0.25), ("capability", 0.7)])
async def test_generate_image_forwards_controlnet_and_downloads(tmp_path: Path, via: str, strength: float) -> None:
    """Module-level and capability entrypoints forward ControlNet knobs and download the output."""
    client, captured = ComfyUIHttpClient.create(None), []
    role = UseComfyUI(download_dir=str(tmp_path))
    prompt, seed, negative = ("api prompt", 9, None) if via == "api" else ("a cat", 12, "blurry")
    filename, byes = ("api.png", b"api-bytes") if via == "api" else ("cap.png", b"fake-image-bytes")
    cn = {"controlnet_model": "openpose.safetensors", "controlnet_image": "pose.png", "controlnet_strength": strength}
    with (
        patch("fabricatio_comfyui.api.get_comfyui_client", return_value=client),
        support.patched_client(client, captured, config=support.clean_config(), filename=filename, image=byes),
    ):
        if via == "api":
            path = await api_generate_image(prompt, tmp_path, seed=seed, **cn)
        else:
            path = await role.generate_image(prompt, seed=seed, negative_prompt=negative, **cn)
    assert path == tmp_path / filename
    assert path.read_bytes() == byes
    support.request_no_union_artifacts(captured[0])
    assert support.request_inputs(captured[0], "positive")["text"] == prompt
    if negative is not None:
        assert support.request_inputs(captured[0], "negative")["text"] == negative
    assert support.request_inputs(captured[0], "sampler_base")["noise_seed"] == seed
    support.assert_controlnet_branch(captured[0], "openpose.safetensors", "pose.png", strength)
