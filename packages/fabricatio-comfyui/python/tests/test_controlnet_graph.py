"""Tests for ControlNet graph wiring and ControlNetSpec validation."""
# ruff: noqa: RUF002

import json
from pathlib import Path
from typing import cast

import _comfyui_support as support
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


class TestControlNetSpec:
    """ControlNetSpec optional fields and validation."""

    def test_empty_spec(self) -> None:
        """A default spec has no fields set."""
        assert ControlNetSpec().is_empty

    def test_from_kwargs_builds_spec(self) -> None:
        """ControlNet kwargs unpack directly into a populated spec."""
        spec = ControlNetSpec.from_kwargs(
            controlnet_model="openpose.safetensors",
            controlnet_image=Path("pose.png"),
            controlnet_strength=0.5,
        )
        assert spec is not None
        assert (spec.model, spec.image, spec.strength) == ("openpose.safetensors", Path("pose.png"), 0.5)

    def test_from_kwargs_all_unset_returns_none(self) -> None:
        """All-unset kwargs produce no spec."""
        assert ControlNetSpec.from_kwargs() is None

    def test_from_kwargs_ignores_unrelated_keys(self) -> None:
        """Broader kwargs namespaces unpack without raising."""
        spec = ControlNetSpec.from_kwargs(controlnet_model="openpose.safetensors", checkpoint="model.safetensors")
        assert spec is not None
        assert spec.model == "openpose.safetensors"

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
            {support._FORBIDDEN_SPEC_KEY: "openpose"},
        ],
    )
    def test_invalid_strength_and_percent_values(self, values: dict[str, object]) -> None:
        """Out-of-range strength/window values and inverted windows fail validation.

        Unknown ControlNet fields are rejected because the spec forbids extras.
        """
        support.assert_raises(ValidationError, lambda: ControlNetSpec(**values))

    def test_assignment_validates_ranges(self) -> None:
        """Assignment stays validated for the lifetime of the spec."""
        spec = support.cn_spec()
        support.assert_raises(ValidationError, lambda: setattr(spec, "strength", -1.0))
        spec.start_percent = 0.9
        support.assert_raises(ValidationError, lambda: setattr(spec, "end_percent", 0.1))


class TestControlNetNodes:
    """Typed ControlNet node classes and their fixed default wiring."""

    def test_input_defaults_wire_fixed_field_ids(self) -> None:
        """Node input defaults point at the bundled template’s fixed node IDs."""
        assert ControlNetLoaderInputs().control_net_name == ""
        apply_inputs = ControlNetApplyAdvancedInputs()
        assert apply_inputs.positive == NodeRef.first("positive")
        assert apply_inputs.negative == NodeRef.first("negative")
        assert apply_inputs.control_net == NodeRef.first("controlnet_loader")
        assert apply_inputs.image == NodeRef.first("controlnet_image")
        assert (apply_inputs.strength, apply_inputs.start_percent, apply_inputs.end_percent) == (1.0, 0.0, 1.0)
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
        support.assert_raises(ValidationError, lambda: setattr(apply.inputs, "strength", cast("float", "high")))


class TestControlNetGraph:
    """Bundled graphs accept a ControlNet branch without disturbing LoRAs."""

    @pytest.mark.parametrize("template", [Graph, GraphSimple, GraphImg2Img, AnimaGraph])
    def test_default_templates_serialize_no_controlnet_nodes(self, template: type[BasePromptedGraph]) -> None:
        """Optional ControlNet nodes stay out of the wire payload until requested."""
        raw = template.default().to_api()
        assert not any(name.startswith("controlnet") for name in raw)
        assert all(value is not None for value in raw.values())
        support.assert_no_union_artifacts(raw)

    @pytest.mark.parametrize(
        ("model", "image", "strength", "start", "end"),
        [
            ("openpose.safetensors", "pose.png", 0.8, 0.1, 0.9),
            ("depth.safetensors", "depth.png", 1.0, 0.0, 1.0),
            ("depth.safetensors", "depth.png", 0.0, 0.0, 0.5),
        ],
    )
    def test_graph_controlnet_wiring(self, model: str, image: str, strength: float, start: float, end: float) -> None:
        """Graph wires loader -> apply and repoints samplers through apply; unset knobs keep defaults.

        Explicit zero values are not replaced by defaults.
        """
        spec = support.cn_spec(model=model, image=image, strength=strength, start_percent=start, end_percent=end)
        graph = Graph.default().with_controlnet(spec)
        raw = graph.to_api()
        support.assert_controlnet_graph_wired(graph, raw, spec, ("loader", 2), ("loader", 0))
        assert isinstance(graph.controlnet_loader, ControlNetLoaderNode)
        assert isinstance(graph.controlnet_image, LoadImageNode)
        assert isinstance(graph.controlnet_apply, ControlNetApplyAdvancedNode)
        assert graph.controlnet_apply.inputs.control_net == NodeRef.first("controlnet_loader")
        assert graph.controlnet_apply.inputs.positive == NodeRef.first("positive")

    @pytest.mark.parametrize("template", [GraphSimple, GraphImg2Img, AnimaGraph])
    def test_single_pass_templates_wire_controlnet(self, template: type[BasePromptedGraph]) -> None:
        """Single-pass and anima templates wire the ControlNet chain; anima sources its VAE from the VAE loader."""
        spec = support.cn_spec()
        graph = template.default().with_controlnet(spec)
        raw = graph.to_api()
        vae_ref = ("vae", 0) if template is AnimaGraph else ("loader", 2)
        support.assert_controlnet_graph_wired(graph, raw, spec, vae_ref, ("loader", 0))
        if template is AnimaGraph:
            assert support.inputs(raw, "decode")["vae"] == ("vae", 0)

    def test_lora_and_controlnet_combined(self) -> None:
        """LoRA keeps feeding sampler.model and prompt clip while apply owns sampler conditioning."""
        spec = support.cn_spec()
        graph = Graph.default().with_controlnet(spec).with_lora("style.safetensors", strength=0.5)
        raw = graph.to_api()
        support.assert_controlnet_graph_wired(graph, raw, spec, ("loader", 2), ("lora_0", 0))
        lora_inputs = support.inputs(raw, "lora_0")
        assert (lora_inputs["model"], lora_inputs["clip"]) == (("loader", 0), ("loader", 1))
        for field in graph.clip_inputs:
            prompt_inputs = support.inputs(raw, field.value)
            assert prompt_inputs["clip"] == ("lora_0", 1)
        for key, ref in graph.lora_origins().items():
            field_name, input_name = key.split(".")
            assert support.inputs(raw, field_name)[input_name] == ref.model_dump()

    def test_with_controlnet_vae_can_be_supplied(self) -> None:
        """An explicit VAE ref overrides the template default on the apply node."""
        graph = Graph.default().with_controlnet(support.cn_spec(), vae=NodeRef.first("loader"))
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
        spec = support.cn_spec("openpose.safetensors", "pose.png", strength=0.75, start_percent=0.2, end_percent=0.8)
        graph = Graph.default().with_controlnet(spec)
        raw = graph.to_api()
        support.assert_no_union_artifacts(raw)
        assert isinstance(raw, dict)
        validated = Graph.model_validate(raw)
        assert validated.to_api() == raw
        json_roundtrip = json.loads(json.dumps(raw))
        assert isinstance(json_roundtrip, dict)
        assert json_roundtrip["controlnet_apply"]["inputs"]["vae"] == ["loader", 2]
        assert json_roundtrip["controlnet_loader"]["class_type"] == "ControlNetLoader"
