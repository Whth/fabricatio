"""Tests for ControlNet graph wiring and ControlNetSpec validation."""

import json
from pathlib import Path
from typing import cast

import pytest
from fabricatio_comfyui.models.anima import AnimaGraph
from fabricatio_comfyui.models.controlnet import ControlNetSpec
from fabricatio_comfyui.models.graph import (
    BasePromptedGraph,
    ControlNetApplyAdvancedInputs,
    ControlNetApplyAdvancedNode,
    ControlNetLoaderInputs,
    ControlNetLoaderNode,
    Graph,
    GraphImg2Img,
    GraphSimple,
    LoadImageNode,
    NodeRef,
)
from pydantic import ValidationError

_FORBIDDEN_GRAPH_KEY = "controlnet_" + "type"
_FORBIDDEN_NODE_CLASS = "SetUnion" + "ControlNetType"
_FORBIDDEN_SPEC_KEY = "net_" + "type"


def _inputs(raw: dict[str, object], node_id: str) -> dict[str, object]:
    """Narrow the raw API-format graph to one node's inputs block."""
    node = cast("dict[str, object]", raw[node_id])
    return cast("dict[str, object]", node["inputs"])


def _assert_no_union_artifacts(raw: dict[str, object]) -> None:
    """Assert the graph has no union-type node or link field."""
    assert _FORBIDDEN_GRAPH_KEY not in raw
    for node in raw.values():
        serialized = cast("dict[str, object]", node)
        assert serialized["class_type"] != _FORBIDDEN_NODE_CLASS
    payload = json.dumps(raw)
    assert _FORBIDDEN_GRAPH_KEY not in payload
    assert _FORBIDDEN_NODE_CLASS not in payload


class TestControlNetSpec:
    """ControlNetSpec optional fields and validation."""

    def test_empty_spec(self) -> None:
        """A default spec has no fields set."""
        assert ControlNetSpec().is_empty

    @pytest.mark.parametrize(
        "values",
        [
            {"model": "openpose.safetensors"},
            {"image": "pose.png"},
            {"strength": 0.0},
            {"start_percent": 0.0},
            {"end_percent": 1.0},
        ],
    )
    def test_non_empty_when_any_field_set(self, values: dict[str, object]) -> None:
        """Any explicit field (including falsy 0.0) makes the spec non-empty."""
        assert not ControlNetSpec(**values).is_empty

    def test_extra_fields_rejected(self) -> None:
        """Unknown ControlNet fields are rejected because the spec forbids extras."""
        with pytest.raises(ValidationError):
            ControlNetSpec(**{_FORBIDDEN_SPEC_KEY: "openpose"})

    def test_path_image_accepted_by_spec(self) -> None:
        """Local Path images are representable; graph insertion rejects them later."""
        spec = ControlNetSpec(model="openpose.safetensors", image=Path("pose.png"))
        assert isinstance(spec.image, Path)
        assert not spec.is_empty

    @pytest.mark.parametrize(
        "values",
        [
            {"strength": -0.1},
            {"start_percent": -0.1},
            {"start_percent": 1.1},
            {"end_percent": -0.1},
            {"end_percent": 1.1},
            {"start_percent": 0.8, "end_percent": 0.2},
        ],
    )
    def test_invalid_strength_and_percent_values(self, values: dict[str, float]) -> None:
        """Out-of-range strength/window values and inverted windows fail validation."""
        with pytest.raises(ValidationError):
            ControlNetSpec(**values)

    def test_assignment_validates_ranges(self) -> None:
        """Assignment stays validated for the lifetime of the spec."""
        spec = ControlNetSpec(model="openpose.safetensors", image="pose.png")
        with pytest.raises(ValidationError):
            spec.strength = -1.0
        spec.start_percent = 0.9
        with pytest.raises(ValidationError):
            spec.end_percent = 0.1


class TestControlNetNodes:
    """Typed ControlNet node classes and their fixed default wiring."""

    def test_input_defaults_wire_fixed_field_ids(self) -> None:
        """Node input defaults point at the bundled template's fixed node IDs."""
        assert ControlNetLoaderInputs().control_net_name == ""
        apply_inputs = ControlNetApplyAdvancedInputs()
        assert apply_inputs.positive == NodeRef.first("positive")
        assert apply_inputs.negative == NodeRef.first("negative")
        assert apply_inputs.control_net == NodeRef.first("controlnet_loader")
        assert apply_inputs.image == NodeRef.first("controlnet_image")
        assert apply_inputs.strength == 1.0
        assert apply_inputs.start_percent == 0.0
        assert apply_inputs.end_percent == 1.0
        assert apply_inputs.vae is None

    def test_node_classes_validate_and_serialize_meta(self) -> None:
        """Node classes expose ``_meta`` and reject unknown inputs/assignments."""
        loader = ControlNetLoaderNode.default()
        apply = ControlNetApplyAdvancedNode.default()
        assert loader.dump()["class_type"] == "ControlNetLoader"
        assert apply.dump()["class_type"] == "ControlNetApplyAdvanced"
        assert loader.dump()["_meta"] == {"title": "Load ControlNet Model"}
        assert "meta" not in loader.dump()
        assert "vae" not in cast("dict[str, object]", apply.dump()["inputs"])
        with pytest.raises(ValidationError):
            ControlNetLoaderInputs.model_validate({"control_net_name": "x", "bogus": 1})
        with pytest.raises(ValidationError):
            apply.inputs.strength = cast("float", "high")


class TestControlNetGraph:
    """Bundled graphs accept a ControlNet branch without disturbing LoRAs."""

    @pytest.mark.parametrize("template", [Graph, GraphSimple, GraphImg2Img, AnimaGraph])
    def test_default_templates_serialize_no_controlnet_nodes(self, template: type[BasePromptedGraph]) -> None:
        """Optional ControlNet nodes stay out of the wire payload until requested."""
        raw = template.default().to_api()
        assert not any(name.startswith("controlnet") for name in raw)
        assert all(value is not None for value in raw.values())
        _assert_no_union_artifacts(raw)

    @pytest.mark.parametrize("template", [Graph, GraphSimple, GraphImg2Img, AnimaGraph])
    def test_graphs_never_emit_union_artifacts(self, template: type[BasePromptedGraph]) -> None:
        """A ControlNet branch wires the loader directly and never emits a union node."""
        raw = (
            template.default().with_controlnet(ControlNetSpec(model="openpose.safetensors", image="pose.png")).to_api()
        )
        _assert_no_union_artifacts(raw)
        assert _inputs(raw, "controlnet_apply")["control_net"] == ("controlnet_loader", 0)

    def test_graph_controlnet_wiring(self) -> None:
        """Graph wires loader -> apply and repoints samplers through apply."""
        spec = ControlNetSpec(
            model="openpose.safetensors",
            image="pose.png",
            strength=0.8,
            start_percent=0.1,
            end_percent=0.9,
        )
        graph = Graph.default().with_controlnet(spec)
        raw = graph.to_api()

        _assert_no_union_artifacts(raw)
        assert cast("dict[str, object]", raw["controlnet_loader"])["class_type"] == "ControlNetLoader"
        assert _inputs(raw, "controlnet_loader") == {"control_net_name": "openpose.safetensors"}
        assert cast("dict[str, object]", raw["controlnet_image"])["class_type"] == "LoadImage"
        assert _inputs(raw, "controlnet_image") == {"image": "pose.png"}
        assert cast("dict[str, object]", raw["controlnet_apply"])["class_type"] == "ControlNetApplyAdvanced"
        assert _inputs(raw, "controlnet_apply") == {
            "positive": ("positive", 0),
            "negative": ("negative", 0),
            "control_net": ("controlnet_loader", 0),
            "image": ("controlnet_image", 0),
            "strength": 0.8,
            "start_percent": 0.1,
            "end_percent": 0.9,
            "vae": ("loader", 2),
        }
        for sampler_name in graph.sampler_fields():
            sampler_inputs = _inputs(raw, sampler_name.value)
            assert sampler_inputs["positive"] == ("controlnet_apply", 0)
            assert sampler_inputs["negative"] == ("controlnet_apply", 1)
            assert sampler_inputs["model"] == ("loader", 0)
        assert isinstance(graph.controlnet_loader, ControlNetLoaderNode)
        assert isinstance(graph.controlnet_image, LoadImageNode)
        assert isinstance(graph.controlnet_apply, ControlNetApplyAdvancedNode)
        assert graph.controlnet_apply.inputs.control_net == NodeRef.first("controlnet_loader")
        assert graph.controlnet_apply.inputs.positive == NodeRef.first("positive")

    def test_graph_controlnet_defaults_use_loader_directly(self) -> None:
        """Unset strength/window fall back to defaults and apply consumes the loader output."""
        graph = Graph.default().with_controlnet(ControlNetSpec(model="depth.safetensors", image="depth.png"))
        raw = graph.to_api()

        _assert_no_union_artifacts(raw)
        apply_inputs = _inputs(raw, "controlnet_apply")
        assert apply_inputs["control_net"] == ("controlnet_loader", 0)
        assert apply_inputs["strength"] == 1.0
        assert apply_inputs["start_percent"] == 0.0
        assert apply_inputs["end_percent"] == 1.0
        assert apply_inputs["vae"] == ("loader", 2)
        for sampler_name in graph.sampler_fields():
            sampler_inputs = _inputs(raw, sampler_name.value)
            assert sampler_inputs["positive"] == ("controlnet_apply", 0)
            assert sampler_inputs["negative"] == ("controlnet_apply", 1)

    def test_controlnet_zero_strength_and_window_are_preserved(self) -> None:
        """Explicit zero values are not replaced by defaults."""
        graph = Graph.default().with_controlnet(
            ControlNetSpec(
                model="depth.safetensors",
                image="depth.png",
                strength=0.0,
                start_percent=0.0,
                end_percent=0.5,
            )
        )
        assert graph.controlnet_apply is not None
        inputs = graph.controlnet_apply.inputs
        assert inputs.strength == 0.0
        assert inputs.start_percent == 0.0
        assert inputs.end_percent == 0.5

    @pytest.mark.parametrize("template", [GraphSimple, GraphImg2Img])
    def test_other_templates_wire_controlnet(self, template: type[BasePromptedGraph]) -> None:
        """Single-pass txt2img and img2img templates wire the same ControlNet chain."""
        graph = template.default().with_controlnet(ControlNetSpec(model="openpose.safetensors", image="pose.png"))
        raw = graph.to_api()

        _assert_no_union_artifacts(raw)
        apply_inputs = _inputs(raw, "controlnet_apply")
        assert apply_inputs["control_net"] == ("controlnet_loader", 0)
        assert apply_inputs["vae"] == ("loader", 2)
        assert apply_inputs["positive"] == ("positive", 0)
        assert apply_inputs["negative"] == ("negative", 0)
        for sampler_name in graph.sampler_fields():
            sampler_inputs = _inputs(raw, sampler_name.value)
            assert sampler_inputs["positive"] == ("controlnet_apply", 0)
            assert sampler_inputs["negative"] == ("controlnet_apply", 1)
            assert sampler_inputs["model"] == ("loader", 0)

    def test_anima_controlnet_uses_vae_loader_output(self) -> None:
        """AnimaGraph overrides the ControlNet VAE source to its VAE loader node."""
        graph = AnimaGraph.default().with_controlnet(ControlNetSpec(model="openpose.safetensors", image="pose.png"))
        raw = graph.to_api()

        _assert_no_union_artifacts(raw)
        apply_inputs = _inputs(raw, "controlnet_apply")
        assert apply_inputs["vae"] == ("vae", 0)
        assert apply_inputs["control_net"] == ("controlnet_loader", 0)
        assert _inputs(raw, "decode")["vae"] == ("vae", 0)
        sampler_inputs = _inputs(raw, "sampler")
        assert sampler_inputs["positive"] == ("controlnet_apply", 0)
        assert sampler_inputs["negative"] == ("controlnet_apply", 1)
        assert sampler_inputs["model"] == ("loader", 0)

    def test_lora_and_controlnet_combined(self) -> None:
        """LoRA keeps feeding sampler.model and prompt clip while apply owns sampler conditioning."""
        graph = (
            Graph.default()
            .with_controlnet(
                ControlNetSpec(
                    model="openpose.safetensors",
                    image="pose.png",
                )
            )
            .with_lora("style.safetensors", strength=0.5)
        )
        raw = graph.to_api()

        _assert_no_union_artifacts(raw)
        lora_inputs = _inputs(raw, "lora_0")
        assert lora_inputs["model"] == ("loader", 0)
        assert lora_inputs["clip"] == ("loader", 1)
        for sampler_name in graph.sampler_fields():
            sampler_inputs = _inputs(raw, sampler_name.value)
            assert sampler_inputs["model"] == ("lora_0", 0)
            assert sampler_inputs["positive"] == ("controlnet_apply", 0)
            assert sampler_inputs["negative"] == ("controlnet_apply", 1)
        for field in graph.clip_inputs:
            prompt_inputs = _inputs(raw, field.value)
            assert prompt_inputs["clip"] == ("lora_0", 1)
        for key, ref in graph.lora_origins().items():
            field_name, input_name = key.split(".")
            assert _inputs(raw, field_name)[input_name] == ref.model_dump()

    def test_with_controlnet_vae_can_be_supplied(self) -> None:
        """An explicit VAE ref overrides the template default on the apply node."""
        graph = Graph.default().with_controlnet(
            ControlNetSpec(model="openpose.safetensors", image="pose.png"),
            vae=NodeRef.first("loader"),
        )
        assert graph.controlnet_apply is not None
        assert graph.controlnet_apply.inputs.vae == NodeRef.first("loader")

    def test_missing_model_image_and_path_image_raise_value_error(self) -> None:
        """Bundled graphs require a server-side model and image name."""
        with pytest.raises(ValueError, match="model"):
            Graph.default().with_controlnet(ControlNetSpec(image="pose.png"))
        with pytest.raises(ValueError, match="image"):
            Graph.default().with_controlnet(ControlNetSpec(model="openpose.safetensors"))
        with pytest.raises(ValueError, match="missing: model, image"):
            Graph.default().with_controlnet(ControlNetSpec())
        with pytest.raises(ValueError, match=r"upload.*server-side name"):
            Graph.default().with_controlnet(ControlNetSpec(model="openpose.safetensors", image=Path("pose.png")))

    def test_to_api_roundtrip_dict(self) -> None:
        """to_api emits a plain dict that validates back to an equivalent graph."""
        graph = Graph.default().with_controlnet(
            ControlNetSpec(
                model="openpose.safetensors",
                image="pose.png",
                strength=0.75,
                start_percent=0.2,
                end_percent=0.8,
            )
        )
        raw = graph.to_api()
        _assert_no_union_artifacts(raw)
        assert isinstance(raw, dict)
        validated = Graph.model_validate(raw)
        assert validated.to_api() == raw
        json_roundtrip = json.loads(json.dumps(raw))
        assert isinstance(json_roundtrip, dict)
        assert json_roundtrip["controlnet_apply"]["inputs"]["vae"] == ["loader", 2]
        assert json_roundtrip["controlnet_loader"]["class_type"] == "ControlNetLoader"
