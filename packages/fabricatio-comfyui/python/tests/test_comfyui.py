"""Tests for the fabricatio-comfyui subpackage."""
# ruff: noqa: RUF002

import asyncio
import io
import threading
from collections.abc import Callable
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from _comfyui_support import completed_history, error_history, inputs, patched_client, replace, request_inputs
from fabricatio_comfyui.capabilities.comfyui import UseComfyUI
from fabricatio_comfyui.capabilities.loras import ChooseLoras
from fabricatio_comfyui.config import ComfyUIConfig, comfyui_config
from fabricatio_comfyui.http_client import ComfyUIHttpClient, get_comfyui_client
from fabricatio_comfyui.models.anima import AnimaGraph
from fabricatio_comfyui.models.catalog import LoraCatalog, LoraEntry, LoraPick, LoraSelection
from fabricatio_comfyui.models.comfyui import (
    ExecutionResult,
    HistoryEntry,
    OutputImage,
    PromptResponse,
    QueueInfo,
    UploadResponse,
)
from fabricatio_comfyui.models.graph import BaseGraph, Graph, GraphImg2Img, GraphSimple, LoraSpec, NodeRef
from fabricatio_comfyui.models.resolution import Prop, resolve_canvas
from fabricatio_comfyui.models.specs import SketchSpec
from PIL import Image
from pydantic import ValidationError

_COMPLETED_ENTRY = completed_history("pid-1", "img.png")["pid-1"]
_ERROR_ENTRY = {"status": {"status_str": "error", "completed": True, "exception": "CUDA OOM"}, "outputs": {}}


_MULTI_OUTPUT = {
    "outputs": {
        "9": [OutputImage(filename="img1.png"), OutputImage(filename="img2.png")],
        "12": [OutputImage(filename="img3.png")],
    },
    "status": "completed",
}


def _node_payload(raw: dict[str, object], node_id: str) -> dict[str, object]:
    """Narrow the raw API-format graph to one node’s mutable payload."""
    return cast("dict[str, object]", raw[node_id])


def _rejects(exc: type[BaseException], match: str | None, *calls: Callable[[], object]) -> None:
    """Assert every call raises *exc* whose message matches *match*."""
    for call in calls:
        with pytest.raises(exc, match=match):
            call()


async def _generate(
    method: str, *args: object, config: ComfyUIConfig | None = None, result: dict | list | None = None, **kwargs: object
) -> tuple[list[dict[str, object]], list[ExecutionResult]]:
    """Run ``client.<method>(*args, **kwargs)`` offline; return captured request bodies and results."""
    client, captured = ComfyUIHttpClient.create(None), []
    with patched_client(client, captured, config=config, result=result):
        results = await getattr(client, method)(*args, **kwargs)
    return captured, results


def _assert_lora_chain(graph: BaseGraph, index: int) -> None:
    """Assert every sampler and CLIP input of *graph*’s wire form receives LoRA number *index*."""
    api = graph.to_api()
    samplers = [name for name in api if _node_payload(api, name).get("class_type") == "KSamplerAdvanced"]
    assert samplers, f"{type(graph).__name__} serialized no sampler"
    for name in samplers:
        assert inputs(api, name)["model"] == (f"lora_{index}", 0), f"{type(graph).__name__}.{name} missed the LoRA"
    for field in graph.clip_inputs:
        assert inputs(api, field.value)["clip"] == (f"lora_{index}", 1), f"{field.value} missed the LoRA CLIP"


def _assert_lora_origins_match(graph: BaseGraph) -> None:
    """Assert lora_origins agrees with exactly what to_api emits for *graph*."""
    api = graph.to_api()
    for key, ref in graph.lora_origins().items():
        field_name, input_name = key.split(".")
        assert inputs(api, field_name)[input_name] == ref.model_dump(), f"{type(graph).__name__}.{key} disagreed"


class TestFactories:
    """Cached-factory and bundled-template construction paths."""

    async def test_client_factory_caches_per_url(self) -> None:
        """get_comfyui_client returns the same client per (loop, URL) pair, distinct per URL."""
        url = comfyui_config.base_url
        assert get_comfyui_client(url) is get_comfyui_client(url)
        assert get_comfyui_client("http://127.0.0.1:9999") is not get_comfyui_client(url)

    async def test_client_factory_scoped_to_event_loop(self) -> None:
        """Identity holds within one loop; another loop gets a distinct pool instance."""
        url = comfyui_config.base_url
        first = get_comfyui_client(url)
        assert get_comfyui_client(url) is first  # cached within this loop
        # A different event loop must not inherit this loop's client: run the
        # factory on its own loop in a side thread.
        seen: list[object] = []

        async def grab() -> None:
            seen.append(get_comfyui_client(url))

        worker = threading.Thread(target=lambda: asyncio.run(grab()))
        worker.start()
        worker.join()
        assert seen[0] is not first

    def test_default_builds_full_graph(self) -> None:
        """default() builds all eleven nodes in Python, no JSON asset."""
        api = Graph.default().to_api()
        assert len(api) == 11
        assert all(not name.startswith("lora_") for name in api)


# Graph tests — the Python-initialised typed graph and its wire format


class TestGraph:
    """Graph is initialised in Python and serializes to exact wire format."""

    def test_simple_graph_has_no_highres_branch(self) -> None:
        """The low-res template samples and decodes once — no upscale, no refine; with_sampler hits its sole sampler."""
        api = GraphSimple.default().to_api()
        assert {"upscale", "encode", "refine_decode", "sampler_refine"}.isdisjoint(api)
        assert inputs(api, "preview")["images"] == ("decode", 0)
        si = GraphSimple.default().with_sampler(seed=7, steps=25, cfg=6.0).sampler_base.inputs
        assert (si.noise_seed, si.steps, si.cfg) == (7, 25, 6.0)

    def test_simple_graph_output_is_the_latent_canvas(self) -> None:
        """With no upscale step the template reports scale 1.0, so mp sizes the output directly."""
        assert (GraphSimple.default().output_scale(), Graph.default().output_scale()) == (1.0, 2.3)

    def test_node_ref_serializes_to_api_tuple(self) -> None:
        """NodeRef serializes to the API pair form; NodeRef.first points at the source node’s first output."""
        ref = NodeRef(node_id="sampler_base", output_index=1)
        assert ref.model_dump() == ("sampler_base", 1)
        assert NodeRef.first("sampler_base").model_dump() == ("sampler_base", 0)

    def test_with_checkpoint_and_prompts(self) -> None:
        """with_checkpoint updates the loader’s ckpt_name; with_positive/negative_prompt set the typed nodes."""
        graph = Graph.default().with_checkpoint("model_v2.safetensors")
        assert graph.loader.inputs.ckpt_name == "model_v2.safetensors"
        graph = graph.with_positive_prompt("a landscape").with_negative_prompt("blurry")
        assert (graph.positive.inputs.text, graph.negative.inputs.text) == ("a landscape", "blurry")

    @pytest.mark.parametrize(
        ("kwargs", "expected"),
        [({"width": 1024, "height": 768}, (1024, 768)), ({"height": 640}, (768, 640))],
    )
    def test_with_resolution(self, kwargs: dict[str, object], expected: tuple[int, int]) -> None:
        """with_resolution updates the provided dimensions and keeps the rest."""
        graph = Graph.default().with_resolution(**kwargs)
        assert (graph.latent.inputs.width, graph.latent.inputs.height) == (expected[0], expected[1])

    def test_with_sampler_updates_both_stages(self) -> None:
        """with_sampler aligns the base and refine samplers; each pass keeps its own sampler/scheduler."""
        graph = Graph.default()
        schedules = (graph.sampler_base.inputs.scheduler, graph.sampler_refine.inputs.scheduler)
        graph.with_sampler(seed=999, steps=30, cfg=7.5)
        for sampler in (graph.sampler_base, graph.sampler_refine):
            assert (sampler.inputs.noise_seed, sampler.inputs.steps, sampler.inputs.cfg) == (999, 30, 7.5)
        assert (graph.sampler_base.inputs.scheduler, graph.sampler_refine.inputs.scheduler) == schedules

    def test_with_sampler_partial(self) -> None:
        """with_sampler only updates the provided parameters."""
        graph = Graph.default()
        original_steps = graph.sampler_base.inputs.steps
        graph.with_sampler(cfg=12.0)
        assert (graph.sampler_base.inputs.cfg, graph.sampler_base.inputs.steps) == (12.0, original_steps)

    def test_mutators_chain_and_accept_typed_knobs(self) -> None:
        """with_* builders return self so calls chain; typed values pass assignment validation."""
        graph = Graph.default()
        assert graph.with_checkpoint("x.safetensors").with_positive_prompt("chained") is graph
        graph.with_resolution(width=1024, height=768)
        graph.with_sampler(seed=42, steps=20, cfg=7.0)
        assert graph.loader.inputs.ckpt_name == "x.safetensors"
        assert graph.latent.inputs.width == 1024
        assert graph.sampler_base.inputs.noise_seed == 42

    def test_mutators_validate_assignment(self) -> None:
        """The typed contract holds for the whole lifetime, not just at load."""
        graph = Graph.default()
        with pytest.raises(ValidationError):
            graph.with_resolution(width=cast("int", "abc"))
        with pytest.raises(ValidationError):
            graph.with_sampler(steps=cast("int", "twenty"))
        with pytest.raises(ValidationError):
            graph.with_checkpoint(cast("str", 123))
        with pytest.raises(ValidationError):
            graph.positive.inputs.text = cast("str", None)

    def test_with_loras(self) -> None:
        """LoRAs chain into the model/CLIP path of the bundled graph."""
        graph = Graph.default().with_lora("a.safetensors", strength=0.5).with_lora("b.safetensors")
        api = graph.to_api()
        assert _node_payload(api, "lora_0")["class_type"] == "LoraLoader"
        l0 = inputs(api, "lora_0")
        assert (l0["model"], l0["clip"]) == (("loader", 0), ("loader", 1))
        assert (l0["lora_name"], l0["strength_model"]) == ("a.safetensors", 0.5)
        assert (inputs(api, "lora_1")["model"], inputs(api, "lora_1")["clip"]) == (("lora_0", 0), ("lora_0", 1))
        _assert_lora_chain(graph, 1)

    def test_every_template_chains_loras_into_every_sampler(self) -> None:
        """No bundled template can leave a sampler on the base model."""
        for graph in (Graph.default(), GraphSimple.default(), AnimaGraph.default(), GraphImg2Img.default()):
            graph.with_lora("a.safetensors")
            _assert_lora_chain(graph, 0)

    def test_lora_origins_matches_serialized_wiring(self) -> None:
        """lora_origins reports exactly what to_api emits, with and without a LoRA."""
        for graph in (Graph.default(), GraphSimple.default(), AnimaGraph.default(), GraphImg2Img.default()):
            _assert_lora_origins_match(graph)
            graph.with_lora("a.safetensors")
            _assert_lora_origins_match(graph)

    def test_with_sampler_rejects_schedule_knobs(self) -> None:
        """with_sampler cannot take sampler_name/scheduler — they are per-pass, not uniform."""
        graph = Graph.default()
        _rejects(
            TypeError,
            None,
            lambda: graph.with_sampler(sampler_name="er_sde"),
            lambda: graph.with_sampler(scheduler="karras"),
        )

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda raw: _node_payload(raw, "loader").setdefault("inputs", {}).update(bogus_knob=1),
            lambda raw: _node_payload(raw, "loader").update(class_type="KSampler"),
            lambda raw: raw.pop("sampler_refine"),
            lambda raw: raw.update(
                {"999": {"class_type": "PreviewImage", "inputs": {"images": ["15", 0]}, "_meta": {"title": "x"}}}
            ),
        ],
    )
    def test_invalid_graph_payloads_rejected(self, mutate: Callable[[dict[str, object]], object]) -> None:
        """A bogus input key, wrong class type, missing node, or unknown node id fails loudly at load."""
        raw = Graph.default().to_api()
        mutate(raw)
        with pytest.raises(ValidationError):
            Graph.model_validate(raw)


class TestAnimaGraph:
    """The anima template keeps model filenames as placeholders and serializes exactly."""

    def test_default(self) -> None:
        """Defaults hold placeholder model tokens and the anima wire shape."""
        graph = AnimaGraph.default()
        assert graph.loader.class_type == "CheckpointLoaderSimple"
        assert graph.loader.inputs.ckpt_name == "<anima_checkpoint>"
        assert (graph.clip.class_type, graph.clip.inputs.clip_name) == ("CLIPLoader", "<anima_clip>")
        assert (graph.vae.class_type, graph.vae.inputs.vae_name) == ("VAELoader", "<anima_vae>")
        assert (graph.latent.inputs.width, graph.latent.inputs.height) == (1344, 1024)
        smp = graph.sampler.inputs
        assert (smp.sampler_name, smp.scheduler, smp.steps, smp.cfg) == ("er_sde", "karras", 32, 7.0)
        assert (graph.positive.inputs.clip.node_id, smp.model.node_id) == ("clip", "loader")
        assert (graph.decode.inputs.vae.node_id, graph.preview.inputs.images.node_id) == ("vae", "decode")
        api = graph.to_api()
        assert all(not name.startswith("lora_") for name in api)

    def test_with_builders(self) -> None:
        """The typed builders resolve the model placeholders and knobs."""
        graph = (
            AnimaGraph.default()
            .with_checkpoint("anima-ckpt.safetensors")
            .with_clip("anima-clip.safetensors")
            .with_vae("anima-vae.safetensors")
            .with_positive_prompt("a cat")
            .with_resolution(width=1024, height=1024)
            .with_sampler(seed=7, steps=25, cfg=8.0)
        )
        assert graph.loader.inputs.ckpt_name == "anima-ckpt.safetensors"
        assert graph.clip.inputs.clip_name == "anima-clip.safetensors"
        assert graph.vae.inputs.vae_name == "anima-vae.safetensors"
        assert (graph.positive.inputs.text, graph.latent.inputs.width) == ("a cat", 1024)
        assert (graph.sampler.inputs.noise_seed, graph.sampler.inputs.steps, graph.sampler.inputs.cfg) == (7, 25, 8.0)

    def test_with_loras(self) -> None:
        """LoRAs chain between the anima loaders and the sampler, leaving decode untouched."""
        graph = (
            AnimaGraph.default()
            .with_checkpoint("ckpt.safetensors")
            .with_clip("clip.safetensors")
            .with_vae("vae.safetensors")
            .with_lora("anima-lora.safetensors")
        )
        api = graph.to_api()
        assert _node_payload(api, "lora_0")["class_type"] == "LoraLoader"
        l0 = inputs(api, "lora_0")
        assert (l0["model"], l0["clip"], l0["lora_name"]) == (("loader", 0), ("clip", 0), "anima-lora.safetensors")
        assert (inputs(api, "sampler")["model"], inputs(api, "positive")["clip"]) == (("lora_0", 0), ("lora_0", 1))
        assert inputs(api, "decode")["vae"] == ("vae", 0)
        with pytest.raises(ValidationError):
            graph.with_lora(cast("str", 123))

    def test_mutators_validate_assignment(self) -> None:
        """The typed contract holds for the whole lifetime, not just at load."""
        graph = AnimaGraph.default()
        with pytest.raises(ValidationError):
            graph.with_checkpoint(cast("str", 123))
        with pytest.raises(ValidationError):
            graph.sampler.inputs.steps = cast("int", "twenty")


class TestGraphImg2Img:
    """The img2img template upscales a server-side image and refines it at partial denoise."""

    def test_payload_wiring(self) -> None:
        """The graph chains image -> upscale -> encode -> sampler -> decode -> preview, with no latent."""
        graph = GraphImg2Img.default().with_image("input.png")
        api = graph.to_api()
        assert set(api) == {
            "loader",
            "positive",
            "negative",
            "load_image",
            "upscale",
            "encode",
            "sampler",
            "decode",
            "preview",
        }
        assert _node_payload(api, "load_image")["class_type"] == "LoadImage"
        assert inputs(api, "upscale")["image"] == ("load_image", 0)
        assert (inputs(api, "encode")["pixels"], inputs(api, "encode")["vae"]) == (("upscale", 0), ("loader", 2))
        smp = inputs(api, "sampler")
        assert (smp["latent_image"], smp["model"]) == (("encode", 0), ("loader", 0))
        assert (smp["start_at_step"], smp["scheduler"]) == (23, "karras")
        assert (inputs(api, "decode")["samples"], inputs(api, "decode")["vae"]) == (("sampler", 0), ("loader", 2))
        assert (inputs(api, "preview")["images"], inputs(api, "positive")["clip"]) == (("decode", 0), ("loader", 1))

    def test_with_target_mp_scales_to_budget(self) -> None:
        """The upscale factor lands the finished image at the megapixel budget."""
        graph = GraphImg2Img.default().with_target_mp(1.0, image_size=(512, 768))
        scale = graph.upscale.inputs.scale_by
        assert 512 * 768 / 1_000_000 * scale**2 == pytest.approx(1.0)
        assert graph.output_scale() == scale

    def test_with_target_mp_rejects_junk(self) -> None:
        """Non-positive budgets and image sizes fail loudly."""
        graph = GraphImg2Img.default()
        _rejects(ValueError, "mp", lambda: graph.with_target_mp(0.0, image_size=(512, 768)))
        _rejects(ValueError, "image_size", lambda: graph.with_target_mp(1.0, image_size=(0, 768)))

    def test_with_denoise_starts_the_pass_late(self) -> None:
        """Denoise maps to the start step over the CURRENT step count."""
        graph = GraphImg2Img.default().with_denoise(0.45)
        assert graph.sampler.inputs.start_at_step == round(40 * 0.55)
        graph.with_sampler(steps=30).with_denoise(0.5)
        assert graph.sampler.inputs.start_at_step == 15
        graph.with_denoise(1.0)
        assert graph.sampler.inputs.start_at_step == 0

    def test_with_denoise_rejects_junk(self) -> None:
        """Denoise outside (0.0, 1.0] fails loudly."""
        graph = GraphImg2Img.default()
        _rejects(ValueError, "denoise", lambda: graph.with_denoise(0.0), lambda: graph.with_denoise(1.5))


# Model tests


class TestModels:
    """Model unit tests."""

    def test_output_image_url_path(self) -> None:
        """Output image URL path encodes all fields."""
        img = OutputImage(filename="test.png", subfolder="sub", type="output")
        assert all(s in img.url_path() for s in ("filename=test.png", "subfolder=sub", "type=output"))

    @pytest.mark.parametrize(
        ("kwargs", "expected_succeeded", "expected_error", "expected_images"),
        [
            (_MULTI_OUTPUT, True, None, 3),
            ({"outputs": {"9": [OutputImage(filename="img.png")]}, "status": "success"}, True, None, 1),
            ({"status": "error", "error": "CUDA out of memory"}, False, "CUDA out of memory", 0),
            ({}, False, None, 0),
        ],
    )
    def test_execution_result_status_images_and_errors(
        self,
        kwargs: dict[str, object],
        expected_succeeded: bool,
        expected_error: str | None,
        expected_images: int,
    ) -> None:
        """ExecutionResult flattens images, accepts success statuses, and carries errors."""
        result = ExecutionResult(prompt_id="abc", **kwargs)
        assert result.succeeded() is expected_succeeded
        assert (result.error, len(result.all_images())) == (expected_error, expected_images)

    @pytest.mark.parametrize(
        ("raw", "status", "succeeded", "files", "completed", "exception", "file"),
        [
            (_COMPLETED_ENTRY, "completed", True, ["img.png"], True, None, "img.png"),
            (_ERROR_ENTRY, "error", False, [], True, "CUDA OOM", None),
            ({}, "unknown", False, [], False, None, None),
        ],
    )
    def test_history_and_result_from_raw(
        self,
        raw: dict[str, object],
        status: str,
        succeeded: bool,
        files: list[str],
        completed: bool,
        exception: str | None,
        file: str | None,
    ) -> None:
        """HistoryEntry.from_raw parses status, completion, exception, and output images.

        ExecutionResult.from_history builds a result carrying status, error message, and output images.
        """
        entry = HistoryEntry.from_raw(raw)
        result = ExecutionResult.from_history("pid-1", entry)
        assert entry.status.status_str == result.status == status
        assert result.prompt_id == "pid-1"
        assert (result.succeeded(), entry.status.completed) == (succeeded, completed)
        assert (result.error, entry.status.exception) == (exception, exception)
        assert [img.filename for img in result.all_images()] == files
        if file is not None:
            assert "9" in entry.outputs
            assert entry.outputs["9"].images[0].filename == file
        else:
            assert entry.outputs == {}

    def test_queue_info_from_raw(self) -> None:
        """Parse queue info with running and pending entries."""
        raw = {"queue_running": [[1, "pid-1", {}, {}, []]], "queue_pending": [[2, "pid-2", {}, {}, ["node1"]]]}
        info = QueueInfo.from_raw(raw)
        assert (len(info.queue_running), info.queue_running[0].prompt_id) == (1, "pid-1")
        assert (len(info.queue_pending), info.queue_pending[0].outputs_to_execute) == (1, ["node1"])

    def test_queue_info_from_raw_empty(self) -> None:
        """Empty raw dict yields empty queue lists."""
        info = QueueInfo.from_raw({})
        assert (info.queue_running, info.queue_pending) == ([], [])

    def test_upload_response_from_raw(self) -> None:
        """Parse upload response fields from raw dict."""
        resp = UploadResponse.from_raw({"name": "test.png", "subfolder": "input", "type": "input"})
        assert (resp.name, resp.subfolder) == ("test.png", "input")

    def test_prompt_response_fields(self) -> None:
        """PromptResponse carries id, number, and default empty errors."""
        resp = PromptResponse(prompt_id="uuid-123", number=5)
        assert (resp.prompt_id, resp.number, resp.node_errors) == ("uuid-123", 5, {})


# Resolution tests — Prop presets and the megapixel canvas resolver


class TestResolve:
    """Prop parsing and megapixel -> canvas resolution."""

    @pytest.mark.parametrize(
        ("kwargs", "expected"),
        [
            ({"mp": 1.0, "prop": Prop.prop_1_1, "base": (768, 512)}, (1024, 1024)),
            ({"mp": 0.25, "base": (768, 512)}, (640, 384)),
            ({"prop": Prop.prop_4_3, "base": (1344, 1024)}, (1344, 1024)),
            ({"base": (1056, 1056)}, (1088, 1088)),
            ({"mp": 1e-6, "prop": Prop.prop_1_1, "base": (768, 512)}, (64, 64)),
            ({"mp": 1.0, "prop": Prop.prop_1_1, "base": (1344, 1024)}, (1024, 1024)),
        ],
    )
    def test_resolve_canvas_resolution(self, kwargs: dict[str, object], expected: tuple[int, int]) -> None:
        """Single-knob canvas resolution: mp budgets area, ratios re-size it, half-grid snaps up, tiny clamps."""
        assert resolve_canvas(**kwargs) == expected

    def test_no_knobs_keeps_template_canvas(self) -> None:
        """No knobs returns the template base untouched."""
        assert (resolve_canvas(base=(768, 512)), resolve_canvas(base=(1344, 1024))) == ((768, 512), (1344, 1024))

    def test_prop_only_keeps_template_area(self) -> None:
        """A ratio alone re-sizes the template’s own pixel area."""
        assert resolve_canvas(prop="prop_16_9", base=(768, 512)) == (832, 448)
        assert resolve_canvas(prop=Prop.prop_16_9, base=(768, 512)) == (832, 448)

    @pytest.mark.parametrize(
        ("bad", "match"),
        [
            ([{"mp": 0.0, "base": (768, 512)}, {"mp": -1.0, "base": (768, 512)}], "mp must be positive"),
            (
                [
                    {"mp": 1.0, "base": (768, 512), "scale": 0.0},
                    {"mp": 1.0, "base": (768, 512), "scale": -2.0},
                ],
                "scale must be positive",
            ),
            ([{"prop": "7:4", "base": (768, 512)}], "not a valid Prop"),
        ],
    )
    def test_resolve_canvas_rejects_bad_knobs(self, bad: list[dict[str, object]], match: str) -> None:
        """Non-positive mp/scale budgets and unknown ratio spellings fail loudly."""
        for kwargs in bad:
            with pytest.raises(ValueError, match=match):
                resolve_canvas(**kwargs)

    def test_scale_divides_the_budget_off_the_base_canvas(self) -> None:
        """An upscaling template carries mp / scale**2 on its base canvas."""
        # Two-pass template: base 448x448, upscaled 2.3x -> ~1030x1030 ~= 1.06 MP final.
        assert resolve_canvas(mp=1.0, prop=Prop.prop_1_1, base=(768, 512), scale=2.3) == (448, 448)
        assert resolve_canvas(mp=1.5, prop=Prop.prop_3_2, base=(768, 512), scale=2.3) == (640, 448)

    def test_scale_ignored_without_budget(self) -> None:
        """Scale only reshapes a given budget; no-knob and prop-only calls ignore it."""
        assert resolve_canvas(base=(768, 512), scale=2.3) == (768, 512)
        assert resolve_canvas(prop="prop_16_9", base=(768, 512), scale=2.3) == (832, 448)

    def test_prop_members_and_values(self) -> None:
        """auto() makes the member name the value; value lookup fetches members."""
        assert Prop.prop_9_16.value == "prop_9_16"
        assert (Prop("prop_16_9") is Prop.prop_16_9, Prop("prop_9_21") is Prop.prop_9_21) == (True, True)


# Client tests


@pytest.mark.parametrize("img2img", [False, True])
async def test_generate_capability_flow(tmp_path: Path, img2img: bool) -> None:
    """End-to-end generation via the high-level capability: generate -> poll -> download."""
    client = get_comfyui_client(comfyui_config.base_url)
    source = tmp_path / "src.png"
    if img2img:
        with Image.new("RGB", (64, 32)) as img:
            img.save(source)
    with patched_client(
        client,
        filename="ComfyUI_00001_.png",
        image=b"fake-image-bytes",
        upload={"name": "src.png", "subfolder": "", "type": "input"} if img2img else None,
    ) as (_, _, _, mock_img):
        if img2img:
            path = await UseComfyUI().generate_img2img(
                "a mountain landscape", source, download_dir=tmp_path, denoise=0.45, seed=42
            )
        else:
            path = await UseComfyUI().generate_image("a mountain landscape", download_dir=tmp_path, seed=42, steps=20)
    assert path is not None
    assert (path, path.read_bytes()) == (tmp_path / "ComfyUI_00001_.png", b"fake-image-bytes")
    mock_img.assert_called_once()


@pytest.mark.parametrize("scope", ["config", "class", "instance"])
async def test_generate_image_download_dir_precedence(tmp_path: Path, scope: str) -> None:
    """download_dir resolves class-level and instance-level scopes over the config fallback."""
    client = get_comfyui_client(comfyui_config.base_url)
    config = replace(comfyui_config, download_dir=str(tmp_path if scope == "config" else tmp_path / "global"))
    scoped = type(
        "ScopedRole", (UseComfyUI,), {"download_dir": str(tmp_path), "__annotations__": {"download_dir": str}}
    )
    roles = {"config": UseComfyUI, "class": scoped, "instance": lambda: UseComfyUI(download_dir=str(tmp_path))}
    with (
        patch("fabricatio_comfyui.capabilities.comfyui.comfyui_config", config),
        patched_client(client, filename="ComfyUI_00001_.png", image=b"fake-image-bytes"),
    ):
        path = await roles[scope]().generate_image(prompt="a mountain landscape", seed=42)
    assert path is not None
    assert (path, path.read_bytes()) == (tmp_path / "ComfyUI_00001_.png", b"fake-image-bytes")
    assert not (tmp_path / "global").exists()


async def test_generate_image_requires_download_dir() -> None:
    """Missing download dir (param and config) is a loud misuse error, not a silent None."""
    with (
        patch("fabricatio_comfyui.capabilities.comfyui.comfyui_config", replace(comfyui_config, download_dir=None)),
        pytest.raises(ValueError, match="download directory"),
    ):
        await UseComfyUI().generate_image(prompt="a cat")


@pytest.mark.parametrize(
    ("histories", "expected_names"),
    [
        (
            [completed_history("pid-1", "ComfyUI_00001_.png"), completed_history("pid-2", "ComfyUI_00002_.png")],
            ["ComfyUI_00001_.png", "ComfyUI_00002_.png"],
        ),
        ([completed_history("pid-1", "ok.png"), error_history("pid-2", "CUDA out of memory")], ["ok.png", None]),
    ],
)
async def test_generate_image_list_generation(
    tmp_path: Path, histories: list[dict[str, object]], expected_names: list[str | None]
) -> None:
    """A prompt list yields one downloaded path per prompt, in order; a failed entry yields None."""
    client = get_comfyui_client(comfyui_config.base_url)
    with patched_client(client, result=histories, image=b"fake-image-bytes"):
        paths = await UseComfyUI().generate_image(["a mountain", "a river"], download_dir=tmp_path)
        assert await UseComfyUI().generate_image([], download_dir=tmp_path) == []
    expected = [tmp_path / name if name is not None else None for name in expected_names]
    assert paths == expected
    assert all(p.read_bytes() == b"fake-image-bytes" for p in paths if p is not None)


async def test_generate_image_returns_none_on_failure(tmp_path: Path) -> None:
    """Failed generation yields None from the seal, without downloading anything."""
    client = get_comfyui_client(comfyui_config.base_url)
    failed = error_history("pid-1", "CUDA out of memory")
    with patched_client(client, result=failed, image=b"fake-image-bytes") as (_p, _g, _u, mock_img):
        path = await UseComfyUI().generate_image(prompt="a cat", download_dir=tmp_path)
    assert path is None
    mock_img.assert_not_called()


async def test_generate_applies_knobs_to_bundled_graph() -> None:
    """Generate builds the internal graph and applies every knob."""
    client, captured = ComfyUIHttpClient.create(None), {}

    async def post_side_effect(path: str, **kwargs: object) -> dict[str, object]:
        captured["path"] = path
        captured.update(cast("dict[str, object]", kwargs.get("json_data") or {}))
        return {"prompt_id": "pid-1", "number": 1}

    with (
        patch.object(client, "_post", side_effect=post_side_effect),
        patch.object(client, "_get", return_value=completed_history("pid-1", filename=None)),
    ):
        await client.generate(
            prompt="a cat",
            negative_prompt="ugly",
            prop=Prop.prop_1_1,
            mp=1.0,
            seed=42,
            steps=20,
            cfg=7.0,
            checkpoint="custom.safetensors",
            front=True,
        )
    assert captured["path"] == "/prompt"
    prompt = cast("dict[str, object]", captured["prompt"])
    assert inputs(prompt, "loader")["ckpt_name"] == "custom.safetensors"
    assert (inputs(prompt, "positive")["text"], inputs(prompt, "negative")["text"]) == ("a cat", "ugly")
    # mp budgets the FINAL image; the two-pass template upscales the base canvas
    # by 2.3 before the refine pass, so the base latent carries mp / 2.3**2.
    assert (inputs(prompt, "latent")["width"], inputs(prompt, "latent")["height"]) == (448, 448)
    sb = inputs(prompt, "sampler_base")
    assert (sb["noise_seed"], sb["steps"], sb["cfg"]) == (42, 20, 7.0)
    assert (captured["front"], captured["client_id"]) == (True, client.client_id())


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [({}, (640, 448)), ({"prop": Prop.prop_1_1, "mp": 1.0}, (448, 448))],
)
async def test_generate_size_resolution_precedence(kwargs: dict[str, object], expected: tuple[int, int]) -> None:
    """[ext.comfyui] mp/prop default the canvas; per-call size knobs win over them."""
    captured, _ = await _generate(
        "generate", "a cat", config=replace(comfyui_config, mp=1.5, prop="prop_3_2"), **kwargs
    )
    assert request_inputs(captured[0], "latent")["width"] == expected[0]
    assert request_inputs(captured[0], "latent")["height"] == expected[1]


async def test_generate_simple_omits_highres_branch() -> None:
    """The single-pass template submits one sampler and decodes straight to the preview."""
    captured, _ = await _generate("generate_simple", "a cat")
    prompt = cast("dict[str, object]", captured[0]["prompt"])
    assert {"upscale", "sampler_refine"}.isdisjoint(prompt)
    assert inputs(prompt, "preview")["images"] == ("decode", 0)


async def test_generate_anima_keeps_full_budget() -> None:
    """The single-pass anima template has no upscale, so mp sizes the latent directly."""
    captured, _ = await _generate(
        "generate_anima", "a cat", checkpoint="ckpt.safetensors", clip="clip.safetensors", vae="vae.safetensors", mp=1.0
    )
    assert request_inputs(captured[0], "latent")["width"] == 1152
    assert request_inputs(captured[0], "latent")["height"] == 896


async def test_generate_mp_only_keeps_template_ratio() -> None:
    """A megapixel knob alone sizes the template’s own 3:2 ratio."""
    captured, _ = await _generate("generate", "a cat", mp=0.25)
    assert request_inputs(captured[0], "latent")["width"] == 256
    assert request_inputs(captured[0], "latent")["height"] == 192


def test_config_rejects_unknown_prop() -> None:
    """An unparseable [ext.comfyui] prop fails loudly at config validation."""
    _rejects(ValidationError, "enum", lambda: ComfyUIConfig.model_validate({"mp": 1.0, "prop": "7:4"}))


async def test_generate_returns_typed_result() -> None:
    """Generate returns an ExecutionResult, not a raw dict."""
    _, results = await _generate("generate", "hi")
    assert len(results) == 1
    result = results[0]
    assert (isinstance(result, ExecutionResult), result.prompt_id, result.succeeded()) == (True, "pid-1", True)


async def test_generate_batch_prompts() -> None:
    """Generate accepts a prompt list and returns one result per prompt, in order."""
    history = {**completed_history("pid-1", filename="a.png"), **error_history("pid-2", "boom")}
    _, results = await _generate("generate", ["first", "second"], result=history)
    assert [r.prompt_id for r in results] == ["pid-1", "pid-2"]
    assert (results[0].succeeded(), results[1].succeeded()) == (True, False)


@pytest.mark.parametrize(
    ("call_kwargs", "expected_ckpt"),
    [({}, "anima-ckpt.safetensors"), ({"checkpoint": "override.safetensors"}, "override.safetensors")],
)
async def test_generate_anima_resolves_models(call_kwargs: dict[str, object], expected_ckpt: str) -> None:
    """The anima method submits configured model names; a per-call checkpoint wins over config."""
    config = replace(
        comfyui_config,
        checkpoint=None,
        anima_checkpoint="anima-ckpt.safetensors",
        anima_clip="anima-clip.safetensors",
        anima_vae="anima-vae.safetensors",
    )
    captured, _ = await _generate("generate_anima", "a cat", config=config, **call_kwargs)
    assert request_inputs(captured[0], "loader")["ckpt_name"] == expected_ckpt
    assert request_inputs(captured[0], "clip")["clip_name"] == "anima-clip.safetensors"
    assert request_inputs(captured[0], "vae")["vae_name"] == "anima-vae.safetensors"
    assert request_inputs(captured[0], "sampler")["steps"] == 32


async def test_generate_anima_requires_models() -> None:
    """Anima generation fails loudly while any model filename is unset."""
    client = ComfyUIHttpClient.create(None)
    missing_ckpt = replace(comfyui_config, checkpoint=None, anima_checkpoint=None, anima_clip=None, anima_vae=None)
    missing_clip = replace(comfyui_config, anima_checkpoint="anima-ckpt.safetensors", anima_clip=None, anima_vae=None)
    with patched_client(client, config=missing_ckpt), pytest.raises(ValueError, match="anima_checkpoint"):
        await client.generate_anima("a cat")
    with patched_client(client, config=missing_clip), pytest.raises(ValueError, match="anima_clip"):
        await client.generate_anima("a cat")


async def test_generate_applies_loras() -> None:
    """A loras list chains LoraLoader nodes into the submitted graph."""
    captured, _ = await _generate(
        "generate",
        "a cat",
        loras=[LoraSpec(lora_name="a.safetensors", strength=0.5), LoraSpec(lora_name="b.safetensors")],
    )
    assert request_inputs(captured[0], "lora_0")["lora_name"] == "a.safetensors"
    assert request_inputs(captured[0], "lora_0")["strength_model"] == 0.5
    assert request_inputs(captured[0], "sampler_base")["model"] == ("lora_1", 0)


async def test_generate_anima_applies_loras() -> None:
    """Anima generation chains loras after resolving its model filenames."""
    captured, _ = await _generate(
        "generate_anima",
        "a cat",
        checkpoint="anima-ckpt.safetensors",
        clip="anima-clip.safetensors",
        vae="anima-vae.safetensors",
        loras=[LoraSpec(lora_name="anima-lora.safetensors", strength=0.8)],
    )
    assert request_inputs(captured[0], "lora_0")["lora_name"] == "anima-lora.safetensors"
    assert request_inputs(captured[0], "lora_0")["strength_model"] == 0.8
    assert request_inputs(captured[0], "sampler")["model"] == ("lora_0", 0)
    assert request_inputs(captured[0], "positive")["clip"] == ("lora_0", 1)


async def test_generate_img2img_uploads_and_targets_mp(tmp_path: Path) -> None:
    """A local image is uploaded, named in LoadImage, and scaled to the mp budget."""
    client, captured = ComfyUIHttpClient.create(None), []
    source = tmp_path / "input.png"
    with Image.new("RGB", (512, 768)) as img:
        img.save(source)
    with patched_client(client, captured, upload={"name": "input.png", "subfolder": "", "type": "input"}):
        await client.generate_img2img("a cat", source, mp=1.0, denoise=0.45, seed=7, steps=21)
    prompt = cast("dict[str, object]", captured[0]["prompt"])
    assert "latent" not in prompt
    assert inputs(prompt, "load_image")["image"] == "input.png"
    scale_by = inputs(prompt, "upscale")["scale_by"]
    assert 512 * 768 / 1_000_000 * cast("float", scale_by) ** 2 == pytest.approx(1.0)
    smp = inputs(prompt, "sampler")
    assert (smp["start_at_step"], smp["noise_seed"], smp["steps"]) == (12, 7, 21)


async def test_image_dimensions_from_server_side_name() -> None:
    """A server-side image name is fetched from the input dir to read its size."""
    client = ComfyUIHttpClient.create(None)
    buf = io.BytesIO()
    with Image.new("RGB", (64, 32)) as img:
        img.save(buf, "PNG")
    with patch.object(client, "get_image", return_value=buf.getvalue()) as mock_get:
        size = await client._image_dimensions("sub/dir.png")
    assert size == (64, 32)
    mock_get.assert_called_once_with(filename="dir.png", subfolder="sub", image_type="input")


async def test_generate_img2img_image_argument_contract(tmp_path: Path) -> None:
    """A str naming an existing local file is rejected; a server-side name flows through."""
    local = tmp_path / "in.png"
    local.write_bytes(b"png")
    with pytest.raises(ValueError, match="Path"):
        await ComfyUIHttpClient.create(None).generate_img2img("a cat", str(local))
    captured, results = await _generate("generate_img2img", "a cat", "server-side-name.png")
    assert results[0].succeeded()
    assert request_inputs(captured[0], "load_image")["image"] == "server-side-name.png"


async def test_generate_timeout(tmp_path: Path) -> None:
    """Verify timeout raises when polling fails to complete."""
    client = get_comfyui_client(comfyui_config.base_url)
    with patched_client(client, result={}), pytest.raises(TimeoutError):
        await UseComfyUI().generate_image(prompt="anything", download_dir=tmp_path, timeout=0.2)


@pytest.mark.parametrize("interrupt_fails", [False, True])
async def test_generate_cancel_cleanup(interrupt_fails: bool) -> None:
    """Cancelling generate interrupts the job; a failed interrupt keeps the cancellation."""
    client = ComfyUIHttpClient.create(None)
    calls: list[str] = []

    async def post_side_effect(path: str, **kwargs: object) -> dict[str, object]:
        calls.append(path)
        if interrupt_fails and path != "/prompt":
            raise httpx.ConnectError("server down")
        return {"prompt_id": "pid-1", "number": 1}

    with (
        patch.object(client, "_post", side_effect=post_side_effect),
        patch.object(client, "_get", side_effect=asyncio.CancelledError),
        pytest.raises(asyncio.CancelledError),
    ):
        await client.generate("a cat")
    assert calls == ["/prompt", "/interrupt"]


@pytest.mark.parametrize(
    ("outputs", "expected"),
    [
        ({"9": [OutputImage(filename="a.png"), OutputImage(filename="b.png")]}, ["a.png", "b.png"]),
        ({"9": [OutputImage(filename="out.png")]}, ["out.png"]),
        ({}, []),
    ],
)
async def test_download_images_and_first_image(
    tmp_path: Path, outputs: dict[str, list[OutputImage]], expected: list[str]
) -> None:
    """download_images returns every local path; download_first_image returns the first or None."""
    client = ComfyUIHttpClient.create(None)
    result = ExecutionResult(prompt_id="pid", outputs=outputs)
    with patch.object(client, "get_image", return_value=b"png-bytes") as mock_img:
        paths = await client.download_images(result, tmp_path)
        first = await client.download_first_image(result, tmp_path)
    assert paths == [tmp_path / name for name in expected]
    assert all(p.read_bytes() == b"png-bytes" for p in paths)
    assert first == (paths[0] if paths else None)
    if not expected:
        mock_img.assert_not_called()


async def test_upload_image(tmp_path: Path) -> None:
    """Upload a local image file and verify the typed response."""
    client = ComfyUIHttpClient.create(None)
    fake_img = tmp_path / "test.png"
    fake_img.write_bytes(b"fake-png-content")
    with patch.object(client, "_upload", return_value={"name": "test.png", "subfolder": "input"}) as mock_upload:
        result = await client.upload_image(fake_img)
        assert (result.name, isinstance(result, UploadResponse)) == ("test.png", True)
        mock_upload.assert_called_once()


async def test_get_history_returns_typed() -> None:
    """get_history returns a HistoryEntry for a known prompt id."""
    client = ComfyUIHttpClient.create(None)
    with patched_client(client):
        entry = await client.get_history("pid-1")
    assert (isinstance(entry, HistoryEntry), entry.status.status_str) == (True, "completed")


async def test_get_history_missing() -> None:
    """get_history returns None for a nonexistent prompt id."""
    client = ComfyUIHttpClient.create(None)
    with patch.object(client, "_get", return_value={}):
        entry = await client.get_history("nonexistent")
    assert entry is None


async def test_queue_info_typed() -> None:
    """get_queue_info returns a typed QueueInfo object."""
    client = ComfyUIHttpClient.create(None)
    raw = {"queue_running": [], "queue_pending": [[1, "pid", {}, {}, []]]}
    with patch.object(client, "_get", return_value=raw):
        info = await client.get_queue_info()
        assert (isinstance(info, QueueInfo), len(info.queue_pending)) == (True, 1)


async def test_client_id_uses_base_url() -> None:
    """client_id is derived from the configured base_url."""
    c1 = ComfyUIHttpClient.create(None)
    c2 = ComfyUIHttpClient.create(None)
    assert c1.client_id() == c2.client_id()
    assert c1.client_id() == comfyui_config.base_url.rstrip("/").lower()


async def test_wait_for_completion_polling() -> None:
    """wait_for_completion uses HTTP polling."""
    client = ComfyUIHttpClient.create(None)
    with patched_client(client):
        result = await client.wait_for_completion("pid-1", poll_interval=0.01, timeout=5.0)
    assert (result.prompt_id, result.status) == ("pid-1", "completed")


# ======================================================================
# Integration tests (require live ComfyUI server at 127.0.0.1:8188)
# ======================================================================


def _live_json(path: str) -> object:
    """GET *path* from the live ComfyUI server; None when unreachable or not 200."""
    try:
        response = httpx.get(f"http://127.0.0.1:8188{path}", timeout=3.0)
        return response.json() if response.status_code == 200 else None
    except (httpx.RequestError, ValueError):
        return None


def _comfyui_available() -> bool:
    """Check if ComfyUI server is reachable."""
    return _live_json("/system_stats") is not None


def _first_checkpoint() -> str | None:
    """Return the first available checkpoint filename on the live server, or None."""
    models = _live_json("/models/checkpoints")
    return models[0] if isinstance(models, list) and models else None


_requires_comfyui = pytest.mark.skipif(not _comfyui_available(), reason="ComfyUI server not running")
_requires_checkpoint = pytest.mark.skipif(
    _first_checkpoint() is None,
    reason="No checkpoints installed on ComfyUI server",
)


@_requires_comfyui
@_requires_checkpoint
async def test_integration_generate(tmp_path: Path) -> None:
    """Integration: generate via the bundled workflow against a real server."""
    client = get_comfyui_client(comfyui_config.base_url)
    results = await client.generate(prompt="a cute cat", checkpoint=_first_checkpoint(), timeout=180.0)
    assert len(results) == 1
    assert results[0].succeeded() is True
    assert len(results[0].all_images()) >= 1


@_requires_comfyui
@_requires_checkpoint
async def test_integration_generate_with_download(tmp_path: Path) -> None:
    """Integration: end-to-end generate with download against a real server."""
    path = await UseComfyUI().generate_image(
        prompt="a cute cat", checkpoint=_first_checkpoint(), download_dir=tmp_path, timeout=180.0
    )
    assert path is not None
    assert path.stat().st_size > 0


class TestSketchSpec:
    """The propose-able generation spec bundles prompt, negative prompt, and canvas."""

    def test_prop_value_coercion(self) -> None:
        """``prop_16_9``-style member values coerce natively; ``“16:9”`` spellings are not accepted."""
        assert SketchSpec(prompt="a cat", prop="prop_16_9").prop is Prop.prop_16_9
        _rejects(ValidationError, None, lambda: SketchSpec(prompt="a cat", prop="16:9"))

    def test_defaults_keep_fallback_chain(self) -> None:
        """Size fields default to None so generation falls back to config and template."""
        spec = SketchSpec(prompt="a cat")
        assert (spec.negative_prompt, spec.prop, spec.mp) == ("", None, None)

    def test_rejects_unknown_prop_and_nonpositive_mp(self) -> None:
        """Unknown aspect presets and non-positive budgets fail validation loudly."""
        _rejects(ValidationError, None, lambda: SketchSpec.model_validate({"prompt": "a cat", "prop": "prop_3_7"}))
        _rejects(
            ValidationError, None, lambda: SketchSpec(prompt="a cat", mp=0), lambda: SketchSpec(prompt="a cat", mp=-2.0)
        )

    def test_json_round_trip_preserves_spec(self) -> None:
        """model_dump_json emits member-value prop (“prop_3_2”) that revalidates to the same spec."""
        spec = SketchSpec(prompt="a lone rider at dawn", negative_prompt="text", prop="prop_3_2", mp=1.5)
        assert SketchSpec.model_validate_json(spec.model_dump_json()) == spec


# LoRA catalog — manual declaration + LLM selection


def _catalog() -> LoraCatalog:
    return LoraCatalog(
        entries=[
            LoraEntry(lora_name="detail.safetensors", strength=0.7, effect="detail.", trigger_words="detailed lineart"),
            LoraEntry(lora_name="soft.safetensors", strength=0.8, effect="Softens lighting."),
        ]
    )


class TestLoraCatalog:
    """Manual catalog declaration, loud resolution, and trigger-word augmentation."""

    def test_resolve_falls_strength_back_to_recommendation(self) -> None:
        """Missing strengths fall back to each entry’s recommendation; overrides win."""
        picks = [LoraPick(lora_name="detail.safetensors"), LoraPick(lora_name="soft.safetensors", strength=0.5)]
        specs = _catalog().resolve(picks)
        assert specs == [
            LoraSpec(lora_name="detail.safetensors", strength=0.7),
            LoraSpec(lora_name="soft.safetensors", strength=0.5),
        ]

    def test_resolve_unknown_name_raises(self) -> None:
        """A pick naming an undeclared LoRA raises instead of wiring a bogus node."""
        with pytest.raises(ValueError, match="Unknown LoRA"):
            _catalog().resolve([LoraPick(lora_name="nope.safetensors")])

    def test_augment_appends_trigger_words_in_chain_order(self) -> None:
        """Trigger words append in chain order; entries without triggers contribute nothing."""
        specs = _catalog().resolve([LoraPick(lora_name="soft.safetensors"), LoraPick(lora_name="detail.safetensors")])
        assert _catalog().augment("a cat", specs) == "a cat, detailed lineart"

    def test_augmented_prompt_noop_without_triggers(self) -> None:
        """An entry without trigger words leaves the prompt untouched."""
        entry = LoraEntry(lora_name="soft.safetensors", strength=0.8, effect="Softens lighting.")
        assert entry.augmented_prompt("a cat") == "a cat"

    def test_brief_lists_every_entry(self) -> None:
        """The brief names every declared entry for the LLM to choose from."""
        brief = _catalog().brief()
        assert all(s in brief for s in ("detail.safetensors", "soft.safetensors"))


class TestChooseLoras:
    """LLM selection resolves strictly against the catalog."""

    async def test_choose_loras_resolves_selection(self) -> None:
        """Role under test with a mocked LLM."""
        role = ChooseLoras()
        payload = LoraSelection(picks=[LoraPick(lora_name="detail.safetensors", strength=0.9)])
        with patch.object(ChooseLoras, "aask_validate", new=AsyncMock(return_value=payload)):
            specs = await role.choose_loras("a knight in ornate armor", catalog=_catalog())
        assert specs == [LoraSpec(lora_name="detail.safetensors", strength=0.9)]

    async def test_choose_loras_empty_catalog_short_circuits(self) -> None:
        """Role under test against an empty catalog."""
        role = ChooseLoras()
        assert await role.choose_loras("anything", catalog=LoraCatalog()) == []

    async def test_choose_loras_forwards_send_to(self) -> None:
        """The send_to routing group reaches the selection proposal."""
        role = ChooseLoras()
        propose = AsyncMock(return_value=LoraSelection(picks=[]))
        with patch.object(ChooseLoras, "propose", new=propose):
            specs = await role.choose_loras("a knight", catalog=_catalog(), send_to="custom")
        assert propose.await_args is not None
        assert propose.await_args.kwargs.get("send_to") == "custom"
        assert specs == []
