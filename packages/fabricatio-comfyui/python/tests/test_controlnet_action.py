"""Tests for the ``GenerateControlNetImage`` action."""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from _comfyui_support import _FORBIDDEN_SPEC_KEY, assert_raises
from fabricatio_comfyui.actions import GenerateControlNetImage, GenerateImage
from fabricatio_comfyui.models.resolution import Prop
from pydantic import ValidationError

_GENERATE_TARGET = "fabricatio_comfyui.capabilities.comfyui.UseComfyUI.generate_image"


def _action_values() -> dict[str, object]:
    """Minimal valid ControlNet action field values."""
    return {
        "prompt": "a cat",
        "controlnet_model": "openpose.safetensors",
        "controlnet_image": "pose.png",
    }


def _make_action(**overrides: object) -> GenerateControlNetImage:
    """Build a valid ControlNet action, replacing selected fields when provided."""
    values = _action_values()
    values.update(overrides)
    return GenerateControlNetImage.model_validate(values)


class TestGenerateControlNetImage:
    """Structure, validation, and execution delegation of the ControlNet action."""

    def test_subclasses_generate_image(self) -> None:
        """The ControlNet action extends the plain image action."""
        assert issubclass(GenerateControlNetImage, GenerateImage)

    def test_base_action_excludes_controlnet_and_workflow_fields(self) -> None:
        """Plain ``GenerateImage`` does not expose ControlNet or workflow knobs."""
        excluded = {"controlnet_model", "controlnet_image", "controlnet_strength", "workflow"}
        assert excluded.isdisjoint(GenerateImage.model_fields)

    def test_child_extra_fields_are_exactly_controlnet_knobs(self) -> None:
        """The ControlNet action adds only model, image, and strength fields."""
        extra = set(GenerateControlNetImage.model_fields) - set(GenerateImage.model_fields)
        assert extra == {"controlnet_model", "controlnet_image", "controlnet_strength"}

    @pytest.mark.parametrize("missing_field", ["controlnet_model", "controlnet_image"])
    def test_required_controlnet_fields(self, missing_field: str) -> None:
        """Missing ControlNet model or image raises a validation error."""
        values = _action_values()
        del values[missing_field]
        assert_raises(ValidationError, lambda: GenerateControlNetImage.model_validate(values))

    def test_controlnet_defaults(self) -> None:
        """ControlNet model/image are kept; strength defaults to 1.0."""
        action = _make_action()
        assert (action.controlnet_model, action.controlnet_image) == ("openpose.safetensors", "pose.png")
        assert action.controlnet_strength == 1.0

    def test_negative_strength_rejected(self) -> None:
        """Non-negative ControlNet strength is enforced by pydantic validation."""
        assert_raises(ValidationError, lambda: _make_action(controlnet_strength=-0.1))

    @pytest.mark.parametrize(("strength", "seed"), [(0.75, 123), (0.25, 456)])
    async def test_execute_forwards_every_field(self, tmp_path: Path, strength: float, seed: int) -> None:
        """Execution forwards prompt, download dir, and every ControlNet and inherited knob."""
        action = _make_action(
            download_dir=tmp_path,
            controlnet_image=Path("pose.png"),
            controlnet_strength=strength,
            negative_prompt="blurry",
            seed=seed,
            steps=20,
            cfg=7.5,
            checkpoint="base.safetensors",
            mp=1.5,
            prop=Prop.prop_16_9,
            timeout=30.0,
        )
        expected = tmp_path / "output.png"
        with patch(_GENERATE_TARGET, new_callable=AsyncMock) as generate_image:
            generate_image.return_value = expected
            result = await action._execute()
        assert result == expected
        generate_image.assert_awaited_once()
        kwargs = generate_image.await_args.kwargs
        assert (kwargs["prompt"], kwargs["download_dir"]) == ("a cat", tmp_path)
        assert (kwargs["controlnet_model"], kwargs["controlnet_image"]) == ("openpose.safetensors", Path("pose.png"))
        assert kwargs["controlnet_strength"] == strength
        assert _FORBIDDEN_SPEC_KEY not in kwargs
        assert (kwargs["negative_prompt"], kwargs["seed"], kwargs["steps"], kwargs["cfg"]) == ("blurry", seed, 20, 7.5)
        assert (kwargs["checkpoint"], kwargs["mp"]) == ("base.safetensors", 1.5)
        assert (kwargs["prop"], kwargs["timeout"]) == (Prop.prop_16_9, 30.0)
