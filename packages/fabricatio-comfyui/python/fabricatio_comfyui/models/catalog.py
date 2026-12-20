"""User-configured LoRA catalog with LLM-driven selection."""

from fabricatio_core.models.generic import ProposedAble
from pydantic import BaseModel, ConfigDict, Field

from fabricatio_comfyui.models.graph import LoraSpec

__all__ = ["LoraCatalog", "LoraEntry", "LoraPick", "LoraSelection"]


class LoraEntry(BaseModel):
    """A user-declared LoRA available on the ComfyUI server."""

    model_config = ConfigDict(frozen=True)
    lora_name: str
    """LoRA filename on the server (e.g. ``“anime-detail.safetensors”``)."""

    strength: float = Field(default=0.8, ge=-1.0, le=2.0)
    """Recommended strength for both the model and CLIP branches."""

    effect: str
    """What this LoRA does to the image, in one sentence — the LLM reads this to choose."""

    trigger_words: str = ""
    """Comma-separated trigger keywords to append to the prompt when this LoRA is used."""

    def augmented_prompt(self, prompt: str) -> str:
        """Return *prompt* with this entry’s trigger words appended (no-op when unset)."""  # noqa: RUF002
        if not self.trigger_words:
            return prompt
        return f"{prompt}, {self.trigger_words}"


class LoraCatalog(BaseModel):
    """An ordered set of user-declared LoRAs the LLM may choose from."""

    entries: list[LoraEntry] = Field(default_factory=list)
    """Declared LoRAs, most general first."""

    @classmethod
    def from_config(cls) -> "LoraCatalog":
        """Build a catalog from :data:`fabricatio_comfyui.config.comfyui_config.loras`."""
        from fabricatio_comfyui.config import comfyui_config

        return cls(entries=list(comfyui_config.loras))

    def entry(self, lora_name: str) -> LoraEntry:
        """Return the entry named *lora_name*; raises ``ValueError`` when unknown."""
        for entry in self.entries:
            if entry.lora_name == lora_name:
                return entry
        raise ValueError(f"Unknown LoRA {lora_name!r}; available: {[e.lora_name for e in self.entries]}")

    def brief(self) -> str:
        """Render the catalog as the selection brief the LLM reads."""
        lines = [f"- {e.lora_name} (recommended strength {e.strength}): {e.effect}" for e in self.entries]
        return "\n".join(lines)

    def resolve(self, picks: list["LoraPick"]) -> list[LoraSpec]:
        """Validate *picks* against the catalog and return wired :class:`LoraSpec` list."""
        return [LoraSpec(lora_name=p.lora_name, strength=self._strength(p)) for p in picks]

    def _strength(self, pick: "LoraPick") -> float:
        """Return the strength to apply for *pick*."""
        return pick.strength if pick.strength is not None else self.entry(pick.lora_name).strength

    def augment(self, prompt: str, loras: list[LoraSpec]) -> str:
        """Append the trigger words of every used entry to *prompt*."""
        for spec in loras:
            prompt = self.entry(spec.lora_name).augmented_prompt(prompt)
        return prompt


class LoraPick(BaseModel):
    """One LoRA the LLM chose, with an optional strength override."""

    lora_name: str
    """Exact ``lora_name`` copied from the catalog brief — never invented."""

    strength: float | None = Field(default=None, ge=-1.0, le=2.0)
    """Chosen strength; ``None`` uses the entry’s recommended strength."""


class LoraSelection(ProposedAble):
    """LoRA selection proposal — the target of :meth:`fabricatio_core.capabilities.propose.Propose.propose`."""

    picks: list[LoraPick] = Field(default_factory=list)
    """Chosen LoRAs in application order (the chain order on the server)."""
