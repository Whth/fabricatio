"""Tests for the ``GenerateControlNetImage`` action."""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fabricatio_comfyui.actions import GenerateControlNetImage, GenerateImage
from fabricatio_comfyui.models.resolution import Prop
from pydantic import ValidationError

_GENERATE_TARGET = "fabricatio_comfyui.capabilities.comfyui.UseComfyUI.generate_image"


def _make_action(**overrides: object) -> GenerateControlNetImage:
    """Build a valid ControlNet action, replacing selected fields when provided."""
    values: dict[str, object] = {
        "prompt": "a cat",
        "controlnet_model": "openpose.safetensors",
        "controlnet_image": "pose.png",
    }
    values.update(overrides)
    return GenerateControlNetImage.model_validate(values)


class TestGenerateControlNetImage:
    """Structure, validation, and execution delegation of the ControlNet action."""

    def test_subclasses_generate_image(self) -> None:
        """The ControlNet action extends the plain image action."""
        assert issubclass(GenerateControlNetImage, GenerateImage)

    def test_base_action_excludes_controlnet_and_workflow_fields(self) -> None:
        """Plain ``GenerateImage`` does not expose ControlNet or workflow knobs."""
        excluded = {
            "controlnet_model",
            "controlnet_image",
            "controlnet_strength",
            "workflow",
        }
        assert excluded.isdisjoint(GenerateImage.model_fields)

    def test_child_extra_fields_are_exactly_controlnet_knobs(self) -> None:
        """The ControlNet action adds only model, image, and strength fields."""
        extra = set(GenerateControlNetImage.model_fields) - set(GenerateImage.model_fields)
        assert extra == {"controlnet_model", "controlnet_image", "controlnet_strength"}

    @pytest.mark.parametrize("missing_field", ["controlnet_model", "controlnet_image"])
    def test_required_controlnet_fields(self, missing_field: str) -> None:
        """Missing ControlNet model or image raises a validation error."""
        values: dict[str, object] = {
            "prompt": "a cat",
            "controlnet_model": "openpose.safetensors",
            "controlnet_image": "pose.png",
        }
        del values[missing_field]
        with pytest.raises(ValidationError):
            GenerateControlNetImage.model_validate(values)

    def test_controlnet_defaults(self) -> None:
        """ControlNet model/image are kept; strength defaults to 1.0."""
        action = _make_action()
        assert action.controlnet_model == "openpose.safetensors"
        assert action.controlnet_image == "pose.png"
        assert action.controlnet_strength == 1.0

    def test_negative_strength_rejected(self) -> None:
        """Non-negative ControlNet strength is enforced by pydantic validation."""
        with pytest.raises(ValidationError):
            _make_action(controlnet_strength=-0.1)

    async def test_execute_delegates_to_generate_image(self, tmp_path: Path) -> None:
        """Execution forwards prompt, download dir, and every ControlNet knob."""
        image_path = Path("pose.png")
        action = _make_action(
            prompt="a cat",
            download_dir=tmp_path,
            controlnet_model="openpose.safetensors",
            controlnet_image=image_path,
            controlnet_strength=0.75,
        )
        expected = tmp_path / "output.png"

        with patch(_GENERATE_TARGET, new_callable=AsyncMock) as generate_image:
            generate_image.return_value = expected
            result = await action._execute()

        assert result == expected
        generate_image.assert_awaited_once()
        kwargs = generate_image.await_args.kwargs
        assert kwargs["prompt"] == "a cat"
        assert kwargs["download_dir"] == tmp_path
        assert kwargs["controlnet_model"] == "openpose.safetensors"
        assert kwargs["controlnet_image"] == image_path
        assert kwargs["controlnet_strength"] == 0.75
        assert "net_" + "type" not in kwargs

    async def test_execute_forwards_inherited_fields(self, tmp_path: Path) -> None:
        """Seed, cfg, checkpoint, mp, prop, and remaining inherited knobs are forwarded."""
        action = _make_action(
            prompt="a cat",
            negative_prompt="blurry",
            download_dir=tmp_path,
            seed=123,
            steps=20,
            cfg=7.5,
            checkpoint="base.safetensors",
            mp=1.5,
            prop=Prop.prop_16_9,
            timeout=30.0,
        )

        with patch(_GENERATE_TARGET, new_callable=AsyncMock) as generate_image:
            await action._execute()

        kwargs = generate_image.await_args.kwargs
        assert kwargs["negative_prompt"] == "blurry"
        assert kwargs["seed"] == 123
        assert kwargs["steps"] == 20
        assert kwargs["cfg"] == 7.5
        assert kwargs["checkpoint"] == "base.safetensors"
        assert kwargs["mp"] == 1.5
        assert kwargs["prop"] == Prop.prop_16_9
        assert kwargs["timeout"] == 30.0
