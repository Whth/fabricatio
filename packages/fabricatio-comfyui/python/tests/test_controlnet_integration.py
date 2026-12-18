"""Integration tests for ControlNet with the bundled ComfyUI graphs."""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest
from fabricatio_comfyui.api import generate_image as api_generate_image
from fabricatio_comfyui.capabilities.comfyui import UseComfyUI
from fabricatio_comfyui.config import ComfyUIConfig, comfyui_config
from fabricatio_comfyui.http_client import ComfyUIHttpClient
from pydantic import BaseModel, ValidationError

_FORBIDDEN_GRAPH_KEY = "controlnet_" + "type"
_FORBIDDEN_NODE_CLASS = "SetUnion" + "ControlNetType"


def _replace_config[T: BaseModel](obj: T, **updates: object) -> T:
    """Pydantic stand-in for ``dataclasses.replace`` with re-validation."""
    return type(obj).model_validate({**obj.model_dump(), **updates})


def _clean_config(**updates: object) -> ComfyUIConfig:
    """Return a config copy with controlnet/size/checkpoint defaults cleared."""
    base = _replace_config(
        comfyui_config,
        controlnet_model=None,
        controlnet_image=None,
        controlnet_strength=None,
        mp=None,
        prop=None,
        checkpoint=None,
    )
    return _replace_config(base, **updates) if updates else base


def _completed_history(prompt_id: str, filename: str = "out.png") -> dict[str, object]:
    """Build a successful ComfyUI history response for *prompt_id*."""
    return {
        prompt_id: {
            "status": {"status_str": "completed", "completed": True},
            "outputs": {"9": {"images": [{"filename": filename, "subfolder": "", "type": "output"}]}},
        },
    }


def _capture_posts(
    captured: list[dict[str, object]],
) -> Callable[..., Awaitable[dict[str, object]]]:
    """Build a fake ``_post`` that records prompt requests and returns prompt ids."""

    async def post(path: str, **kwargs: object) -> dict[str, object]:
        captured.append(cast("dict[str, object]", kwargs.get("json_data") or {}))
        return {"prompt_id": f"pid-{len(captured)}", "number": len(captured)}

    return post


def _history_get(filename: str = "out.png") -> Callable[..., Awaitable[dict[str, object]]]:
    """Build a fake ``_get`` that returns a completed history keyed by the requested id."""

    async def get(path: str, **kwargs: object) -> dict[str, object]:
        return _completed_history(path.rsplit("/", 1)[-1], filename)

    return get


def _inputs(captured_request: dict[str, object], node_id: str) -> dict[str, object]:
    """Narrow a captured ``POST /prompt`` request to one node's inputs block."""
    prompt = cast("dict[str, object]", captured_request["prompt"])
    node = cast("dict[str, object]", prompt[node_id])
    return cast("dict[str, object]", node["inputs"])


def _assert_no_union_artifacts(captured_request: dict[str, object]) -> None:
    """Assert the submitted prompt has no union-type node or link field."""
    prompt = cast("dict[str, object]", captured_request["prompt"])
    assert _FORBIDDEN_GRAPH_KEY not in prompt
    assert all(cast("dict[str, object]", node)["class_type"] != _FORBIDDEN_NODE_CLASS for node in prompt.values())


@pytest.mark.asyncio
async def test_bundled_generate_with_controlnet_uploads_path_and_rewires(tmp_path: Path) -> None:
    """All ControlNet knobs apply, a Path reference image uploads, and samplers rewire through apply."""
    client = ComfyUIHttpClient.create(None)
    pose = tmp_path / "pose.png"
    pose.write_bytes(b"fake-png")
    captured: list[dict[str, object]] = []
    with (
        patch("fabricatio_comfyui.http_client.comfyui_config", _clean_config()),
        patch.object(
            client,
            "_upload",
            return_value={"name": "pose.png", "subfolder": "refs", "type": "input"},
        ) as mock_upload,
        patch.object(client, "_post", side_effect=_capture_posts(captured)),
        patch.object(client, "_get", side_effect=_history_get()),
    ):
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
    _assert_no_union_artifacts(captured[0])
    assert _inputs(captured[0], "loader")["ckpt_name"] == "model.safetensors"
    assert _inputs(captured[0], "positive")["text"] == "a cat"
    assert _inputs(captured[0], "negative")["text"] == "ugly"
    assert _inputs(captured[0], "controlnet_loader") == {"control_net_name": "openpose.safetensors"}
    assert _inputs(captured[0], "controlnet_image") == {"image": "refs/pose.png"}
    assert _inputs(captured[0], "controlnet_apply") == {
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
        sampler_inputs = _inputs(captured[0], sampler)
        assert sampler_inputs["positive"] == ("controlnet_apply", 0)
        assert sampler_inputs["negative"] == ("controlnet_apply", 1)
        assert sampler_inputs["noise_seed"] == 7
        assert sampler_inputs["steps"] == 20
        assert sampler_inputs["cfg"] == 6.5


@pytest.mark.asyncio
async def test_controlnet_falls_back_to_config_defaults() -> None:
    """Unset ControlNet knobs resolve from comfyui_config."""
    client = ComfyUIHttpClient.create(None)
    captured: list[dict[str, object]] = []
    config = _clean_config(
        controlnet_model="cfg-cn.safetensors",
        controlnet_image="cfg-pose.png",
        controlnet_strength=0.4,
    )
    with (
        patch("fabricatio_comfyui.http_client.comfyui_config", config),
        patch.object(client, "_post", side_effect=_capture_posts(captured)),
        patch.object(client, "_get", side_effect=_history_get()),
    ):
        await client.generate("a cat")

    _assert_no_union_artifacts(captured[0])
    assert _inputs(captured[0], "controlnet_loader")["control_net_name"] == "cfg-cn.safetensors"
    assert _inputs(captured[0], "controlnet_image")["image"] == "cfg-pose.png"
    assert _inputs(captured[0], "controlnet_apply")["strength"] == 0.4
    assert _inputs(captured[0], "controlnet_apply")["control_net"] == ("controlnet_loader", 0)


@pytest.mark.asyncio
async def test_controlnet_per_call_values_override_config() -> None:
    """Per-call ControlNet values win, including an explicit zero strength."""
    client = ComfyUIHttpClient.create(None)
    captured: list[dict[str, object]] = []
    config = _clean_config(
        controlnet_model="cfg-cn.safetensors",
        controlnet_image="cfg-pose.png",
        controlnet_strength=0.4,
    )
    with (
        patch("fabricatio_comfyui.http_client.comfyui_config", config),
        patch.object(client, "_post", side_effect=_capture_posts(captured)),
        patch.object(client, "_get", side_effect=_history_get()),
    ):
        await client.generate(
            "a cat",
            controlnet_model="call-cn.safetensors",
            controlnet_image="call-pose.png",
            controlnet_strength=0.0,
        )

    _assert_no_union_artifacts(captured[0])
    assert _inputs(captured[0], "controlnet_loader")["control_net_name"] == "call-cn.safetensors"
    assert _inputs(captured[0], "controlnet_image")["image"] == "call-pose.png"
    assert _inputs(captured[0], "controlnet_apply")["strength"] == 0.0
    assert _inputs(captured[0], "controlnet_apply")["control_net"] == ("controlnet_loader", 0)


@pytest.mark.asyncio
async def test_generate_without_controlnet_omits_branch() -> None:
    """No ControlNet nodes are submitted when every ControlNet field is unset."""
    client = ComfyUIHttpClient.create(None)
    captured: list[dict[str, object]] = []
    with (
        patch("fabricatio_comfyui.http_client.comfyui_config", _clean_config()),
        patch.object(client, "_post", side_effect=_capture_posts(captured)),
        patch.object(client, "_get", side_effect=_history_get()),
    ):
        await client.generate("a cat")

    prompt = cast("dict[str, object]", captured[0]["prompt"])
    assert not any(node_id.startswith("controlnet") for node_id in prompt)


@pytest.mark.asyncio
async def test_controlnet_image_str_naming_local_file_rejected(tmp_path: Path) -> None:
    """A str ControlNet image that names an existing local file is rejected as ambiguous."""
    client = ComfyUIHttpClient.create(None)
    local = tmp_path / "pose.png"
    local.write_bytes(b"png")
    with (
        patch("fabricatio_comfyui.http_client.comfyui_config", _clean_config()),
        patch.object(client, "_post") as mock_post,
        pytest.raises(ValueError, match="Path"),
    ):
        await client.generate(
            "a cat",
            controlnet_model="openpose.safetensors",
            controlnet_image=str(local),
        )
    mock_post.assert_not_called()


@pytest.mark.asyncio
async def test_per_call_negative_controlnet_strength_rejected() -> None:
    """A negative per-call ControlNet strength fails validation before any request."""
    client = ComfyUIHttpClient.create(None)
    with (
        patch("fabricatio_comfyui.http_client.comfyui_config", _clean_config()),
        patch.object(client, "_post") as mock_post,
        pytest.raises(ValidationError),
    ):
        await client.generate(
            "a cat",
            controlnet_model="openpose.safetensors",
            controlnet_image="pose.png",
            controlnet_strength=-0.1,
        )
    mock_post.assert_not_called()


@pytest.mark.asyncio
async def test_img2img_with_controlnet_applies_branch(tmp_path: Path) -> None:
    """Img2img applies a resolved ControlNet branch and rewires its sampler."""
    client = ComfyUIHttpClient.create(None)
    source = tmp_path / "src.png"
    source.write_bytes(b"fake-src")
    captured: list[dict[str, object]] = []
    with (
        patch("fabricatio_comfyui.http_client.comfyui_config", _clean_config()),
        patch.object(
            client,
            "_upload",
            return_value={"name": "src.png", "subfolder": "", "type": "input"},
        ),
        patch.object(client, "_post", side_effect=_capture_posts(captured)),
        patch.object(client, "_get", side_effect=_history_get()),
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
    _assert_no_union_artifacts(captured[0])
    assert _inputs(captured[0], "load_image")["image"] == "src.png"
    assert _inputs(captured[0], "controlnet_loader")["control_net_name"] == "openpose.safetensors"
    assert _inputs(captured[0], "controlnet_image")["image"] == "pose.png"
    assert _inputs(captured[0], "controlnet_apply")["strength"] == 0.6
    assert _inputs(captured[0], "controlnet_apply")["control_net"] == ("controlnet_loader", 0)
    sampler_inputs = _inputs(captured[0], "sampler")
    assert sampler_inputs["positive"] == ("controlnet_apply", 0)
    assert sampler_inputs["negative"] == ("controlnet_apply", 1)
    assert sampler_inputs["noise_seed"] == 5


@pytest.mark.asyncio
async def test_simple_generate_with_controlnet_applies_branch() -> None:
    """The single-pass template also inserts and rewires a ControlNet branch."""
    client = ComfyUIHttpClient.create(None)
    captured: list[dict[str, object]] = []
    with (
        patch("fabricatio_comfyui.http_client.comfyui_config", _clean_config()),
        patch.object(client, "_post", side_effect=_capture_posts(captured)),
        patch.object(client, "_get", side_effect=_history_get()),
    ):
        results = await client.generate_simple(
            "a cat",
            controlnet_model="openpose.safetensors",
            controlnet_image="pose.png",
            controlnet_strength=0.5,
        )

    assert results[0].succeeded()
    _assert_no_union_artifacts(captured[0])
    assert _inputs(captured[0], "controlnet_loader")["control_net_name"] == "openpose.safetensors"
    assert _inputs(captured[0], "controlnet_image")["image"] == "pose.png"
    assert _inputs(captured[0], "controlnet_apply")["strength"] == 0.5
    assert _inputs(captured[0], "controlnet_apply")["control_net"] == ("controlnet_loader", 0)
    sampler_inputs = _inputs(captured[0], "sampler_base")
    assert sampler_inputs["positive"] == ("controlnet_apply", 0)
    assert sampler_inputs["negative"] == ("controlnet_apply", 1)


@pytest.mark.asyncio
async def test_anima_generate_with_controlnet_applies_branch() -> None:
    """The anima template also accepts the flat ControlNet knobs."""
    client = ComfyUIHttpClient.create(None)
    captured: list[dict[str, object]] = []
    with (
        patch("fabricatio_comfyui.http_client.comfyui_config", _clean_config()),
        patch.object(client, "_post", side_effect=_capture_posts(captured)),
        patch.object(client, "_get", side_effect=_history_get()),
    ):
        results = await client.generate_anima(
            "a cat",
            checkpoint="anima.safetensors",
            clip="clip.safetensors",
            vae="vae.safetensors",
            controlnet_model="openpose.safetensors",
            controlnet_image="pose.png",
            controlnet_strength=0.55,
        )

    assert results[0].succeeded()
    _assert_no_union_artifacts(captured[0])
    assert _inputs(captured[0], "controlnet_loader")["control_net_name"] == "openpose.safetensors"
    assert _inputs(captured[0], "controlnet_image")["image"] == "pose.png"
    assert _inputs(captured[0], "controlnet_apply")["strength"] == 0.55
    assert _inputs(captured[0], "controlnet_apply")["control_net"] == ("controlnet_loader", 0)


def test_config_validates_controlnet_strength() -> None:
    """ComfyUIConfig rejects negative ControlNet strength and accepts zero."""
    with pytest.raises(ValidationError):
        ComfyUIConfig.model_validate({"controlnet_strength": -0.1})
    config = ComfyUIConfig.model_validate({"controlnet_strength": 0.0})
    assert config.controlnet_strength == 0.0


@pytest.mark.asyncio
async def test_api_generate_image_forwards_controlnet_and_downloads(tmp_path: Path) -> None:
    """Module-level generate_image forwards ControlNet knobs and downloads the output image."""
    client = ComfyUIHttpClient.create(None)
    captured: list[dict[str, object]] = []
    with (
        patch("fabricatio_comfyui.api.get_comfyui_client", return_value=client),
        patch("fabricatio_comfyui.http_client.comfyui_config", _clean_config()),
        patch.object(client, "_post", side_effect=_capture_posts(captured)),
        patch.object(client, "_get", side_effect=_history_get(filename="api.png")),
        patch.object(client, "get_image", return_value=b"api-bytes"),
    ):
        path = await api_generate_image(
            "api prompt",
            tmp_path,
            seed=9,
            controlnet_model="openpose.safetensors",
            controlnet_image="pose.png",
            controlnet_strength=0.25,
        )

    assert path is not None
    assert path == tmp_path / "api.png"
    assert path.read_bytes() == b"api-bytes"
    _assert_no_union_artifacts(captured[0])
    assert _inputs(captured[0], "positive")["text"] == "api prompt"
    assert _inputs(captured[0], "sampler_base")["noise_seed"] == 9
    assert _inputs(captured[0], "controlnet_loader")["control_net_name"] == "openpose.safetensors"
    assert _inputs(captured[0], "controlnet_image")["image"] == "pose.png"
    assert _inputs(captured[0], "controlnet_apply")["strength"] == 0.25
    assert _inputs(captured[0], "controlnet_apply")["control_net"] == ("controlnet_loader", 0)


@pytest.mark.asyncio
async def test_capability_generate_image_forwards_controlnet_and_downloads(tmp_path: Path) -> None:
    """UseComfyUI.generate_image resolves the download target and forwards ControlNet knobs."""
    client = ComfyUIHttpClient.create(None)
    captured: list[dict[str, object]] = []
    role = UseComfyUI(download_dir=str(tmp_path))
    with (
        patch("fabricatio_comfyui.api.get_comfyui_client", return_value=client),
        patch("fabricatio_comfyui.http_client.comfyui_config", _clean_config()),
        patch.object(client, "_post", side_effect=_capture_posts(captured)),
        patch.object(client, "_get", side_effect=_history_get(filename="cap.png")),
        patch.object(client, "get_image", return_value=b"fake-image-bytes"),
    ):
        path = await role.generate_image(
            "a cat",
            seed=12,
            negative_prompt="blurry",
            controlnet_model="openpose.safetensors",
            controlnet_image="pose.png",
            controlnet_strength=0.7,
        )

    assert path is not None
    assert path == tmp_path / "cap.png"
    assert path.read_bytes() == b"fake-image-bytes"
    _assert_no_union_artifacts(captured[0])
    assert _inputs(captured[0], "positive")["text"] == "a cat"
    assert _inputs(captured[0], "negative")["text"] == "blurry"
    assert _inputs(captured[0], "sampler_base")["noise_seed"] == 12
    assert _inputs(captured[0], "controlnet_loader")["control_net_name"] == "openpose.safetensors"
    assert _inputs(captured[0], "controlnet_image")["image"] == "pose.png"
    assert _inputs(captured[0], "controlnet_apply")["strength"] == 0.7
    assert _inputs(captured[0], "controlnet_apply")["control_net"] == ("controlnet_loader", 0)
