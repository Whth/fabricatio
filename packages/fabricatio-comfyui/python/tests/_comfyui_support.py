"""Shared helpers for the fabricatio-comfyui test modules."""
# ruff: noqa: RUF002

import json
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from typing import cast
from unittest.mock import MagicMock, patch

import pytest
from fabricatio_comfyui.config import ComfyUIConfig, comfyui_config
from fabricatio_comfyui.http_client import ComfyUIHttpClient
from fabricatio_comfyui.models.controlnet import ControlNetSpec
from fabricatio_comfyui.models.graph import BasePromptedGraph
from pydantic import BaseModel

_FORBIDDEN_GRAPH_KEY = "controlnet_" + "type"
_FORBIDDEN_NODE_CLASS = "SetUnion" + "ControlNetType"
_FORBIDDEN_SPEC_KEY = "net_" + "type"

_CLIENT_CONFIG_MODULES = (
    "fabricatio_comfyui.clients.controlnet",
    "fabricatio_comfyui.clients.generation",
    "fabricatio_comfyui.clients.graphs",
    "fabricatio_comfyui.clients.queue",
    "fabricatio_comfyui.clients.transport",
)


def replace[T: BaseModel](obj: T, **updates: object) -> T:
    """Re-validated copy of *obj* with the given field overrides applied."""
    return type(obj).model_validate({**obj.model_dump(), **updates})


def clean_config(**updates: object) -> ComfyUIConfig:
    """Config copy with controlnet/size/checkpoint defaults cleared."""
    base = replace(
        comfyui_config,
        controlnet_model=None,
        controlnet_image=None,
        controlnet_strength=None,
        mp=None,
        prop=None,
        checkpoint=None,
    )
    return replace(base, **updates) if updates else base


def completed_history(prompt_id: str, filename: str | None = "out.png") -> dict[str, object]:
    """Completed history response for *prompt_id*; ``filename=None`` keeps outputs empty."""
    outputs: dict[str, object] = {}
    if filename is not None:
        outputs = {"9": {"images": [{"filename": filename, "subfolder": "", "type": "output"}]}}
    return {prompt_id: {"status": {"status_str": "completed", "completed": True}, "outputs": outputs}}


def error_history(prompt_id: str, exception: str) -> dict[str, object]:
    """Failed history entry for *prompt_id* carrying *exception*."""
    return {prompt_id: {"status": {"status_str": "error", "completed": True, "exception": exception}, "outputs": {}}}


@contextmanager
def patched_client(
    client: ComfyUIHttpClient,
    captured: list[dict[str, object]] | None = None,
    *,
    config: ComfyUIConfig | None = None,
    upload: dict[str, object] | None = None,
    filename: str = "out.png",
    image: bytes | None = None,
    result: dict[str, object] | list[dict[str, object]] | None = None,
) -> Iterator[tuple[MagicMock, MagicMock, MagicMock | None, MagicMock | None]]:
    """Patch config/upload/post/get/image so offline generations are captured and served."""
    posts = captured if captured is not None else []

    async def post(path: str, **kwargs: object) -> dict[str, object]:
        posts.append(cast("dict[str, object]", kwargs.get("json_data") or {}))
        return {"prompt_id": f"pid-{len(posts)}", "number": len(posts)}

    async def get(path: str, **kwargs: object) -> dict[str, object]:
        return completed_history(path.rsplit("/", 1)[-1], filename)

    with ExitStack() as stack:
        if config is not None:
            for module in _CLIENT_CONFIG_MODULES:
                stack.enter_context(patch(f"{module}.comfyui_config", config))
        upload_mock = stack.enter_context(patch.object(client, "_upload", return_value=upload)) if upload else None
        post_mock = stack.enter_context(patch.object(client, "_post", side_effect=post))
        get_mock = stack.enter_context(patch.object(client, "_get"))
        if isinstance(result, list):
            get_mock.side_effect = result
        elif result is not None:
            get_mock.return_value = result
        else:
            get_mock.side_effect = get
        image_mock = stack.enter_context(patch.object(client, "get_image", return_value=image)) if image else None
        yield post_mock, get_mock, upload_mock, image_mock


def inputs(raw: dict[str, object], node_id: str) -> dict[str, object]:
    """Narrow a raw API-format graph to one node’s inputs block."""
    node = cast("dict[str, object]", raw[node_id])
    return cast("dict[str, object]", node["inputs"])


def request_inputs(captured_request: dict[str, object], node_id: str) -> dict[str, object]:
    """Narrow a captured ``POST /prompt`` request to one node’s inputs block."""
    return inputs(cast("dict[str, object]", captured_request["prompt"]), node_id)


def assert_no_union_artifacts(graph: dict[str, object]) -> None:
    """Assert the graph carries no union-type node, link key, or serialized trace."""
    assert _FORBIDDEN_GRAPH_KEY not in graph
    for node in graph.values():
        serialized = cast("dict[str, object]", node)
        assert serialized["class_type"] != _FORBIDDEN_NODE_CLASS
    payload = json.dumps(graph)
    assert _FORBIDDEN_GRAPH_KEY not in payload
    assert _FORBIDDEN_NODE_CLASS not in payload


def request_no_union_artifacts(captured_request: dict[str, object]) -> None:
    """Assert a captured request’s prompt carries no union artifacts."""
    assert_no_union_artifacts(cast("dict[str, object]", captured_request["prompt"]))


def cn_spec(model: str = "openpose.safetensors", image: str = "pose.png", **overrides: object) -> ControlNetSpec:
    """ControlNetSpec for bundled-graph tests; defaults match the canonical openpose/pose pair."""
    return ControlNetSpec(model=model, image=image, **overrides)


def assert_raises(exc: type[BaseException], call: Callable[[], object], match: str | None = None) -> None:
    """Assert that calling *call* raises *exc*, optionally matching *match*."""
    with pytest.raises(exc, match=match):
        call()


def assert_controlnet_branch(captured_request: dict[str, object], model: str, image: str, strength: float) -> None:
    """Assert a captured request’s ControlNet loader/image/apply wiring."""
    assert request_inputs(captured_request, "controlnet_loader")["control_net_name"] == model
    assert request_inputs(captured_request, "controlnet_image")["image"] == image
    assert request_inputs(captured_request, "controlnet_apply")["strength"] == strength
    assert request_inputs(captured_request, "controlnet_apply")["control_net"] == ("controlnet_loader", 0)


def assert_controlnet_graph_wired(
    graph: BasePromptedGraph,
    raw: dict[str, object],
    spec: ControlNetSpec,
    vae_ref: tuple[str, int],
    sampler_model: tuple[str, int],
) -> None:
    """Assert a ControlNet-enabled graph wires the loader directly, emits no union node, and rewires samplers."""
    assert_no_union_artifacts(raw)
    assert cast("dict[str, object]", raw["controlnet_loader"])["class_type"] == "ControlNetLoader"
    assert inputs(raw, "controlnet_loader") == {"control_net_name": spec.model}
    assert cast("dict[str, object]", raw["controlnet_image"])["class_type"] == "LoadImage"
    assert inputs(raw, "controlnet_image") == {"image": spec.image}
    assert cast("dict[str, object]", raw["controlnet_apply"])["class_type"] == "ControlNetApplyAdvanced"
    assert inputs(raw, "controlnet_apply") == {
        "positive": ("positive", 0),
        "negative": ("negative", 0),
        "control_net": ("controlnet_loader", 0),
        "image": ("controlnet_image", 0),
        "strength": 1.0 if spec.strength is None else spec.strength,
        "start_percent": 0.0 if spec.start_percent is None else spec.start_percent,
        "end_percent": 1.0 if spec.end_percent is None else spec.end_percent,
        "vae": vae_ref,
    }
    for sampler_name in graph.sampler_fields():
        sampler_inputs = inputs(raw, sampler_name.value)
        assert sampler_inputs["positive"] == ("controlnet_apply", 0)
        assert sampler_inputs["negative"] == ("controlnet_apply", 1)
        assert sampler_inputs["model"] == sampler_model
