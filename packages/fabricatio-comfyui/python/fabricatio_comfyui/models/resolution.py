"""Megapixel + aspect-ratio canvas sizing for ComfyUI generations."""

from enum import StrEnum, auto
from math import floor, sqrt

__all__ = ["Prop", "resolve_canvas"]

_GRID = 64
_MIN_DIM = 64
_PIXELS_PER_MP = 1_000_000


class Prop(StrEnum):
    """Aspect-ratio presets offered to callers and LLM tool schemas."""

    prop_1_1 = auto()
    prop_4_3 = auto()
    prop_3_4 = auto()
    prop_3_2 = auto()
    prop_2_3 = auto()
    prop_16_9 = auto()
    prop_9_16 = auto()
    prop_5_4 = auto()
    prop_4_5 = auto()
    prop_21_9 = auto()
    prop_9_21 = auto()

    def w(self) -> int:
        """Return the width part of this preset."""
        return _PARTS[self.name][0]

    def h(self) -> int:
        """Return the height part of this preset."""
        return _PARTS[self.name][1]

    def ratio(self) -> float:
        """Return the width/height ratio of this preset."""
        return self.w() / self.h()

    def canvas(self, *, mp: float | None = None, base: tuple[int, int], scale: float = 1.0) -> tuple[int, int]:
        """Return the latent canvas ``(width, height)`` this preset sizes from *base*."""
        return _snap_by_ratio(_area(mp=mp, base=base, scale=scale), self.ratio())


_PARTS: dict[str, tuple[int, int]] = {m.name: (int(m.name.split("_")[1]), int(m.name.split("_")[2])) for m in Prop}


def resolve_canvas(
    *, mp: float | None = None, prop: Prop | str | None = None, base: tuple[int, int], scale: float = 1.0
) -> tuple[int, int]:
    """Compute a base latent canvas ``(width, height)`` from an image budget and an aspect preset."""
    if prop is None:
        return _snap_by_ratio(_area(mp=mp, base=base, scale=scale), base[0] / base[1])
    return Prop(prop).canvas(mp=mp, base=base, scale=scale)


def _snap(value: float) -> int:
    return max(_MIN_DIM, floor(value / _GRID + 0.5) * _GRID)


def _area(mp: float | None, base: tuple[int, int], scale: float) -> float:
    if mp is not None and scale <= 0:
        raise ValueError(f"scale must be positive, got {scale!r}")
    area = float(base[0] * base[1]) if mp is None else mp * _PIXELS_PER_MP / (scale * scale)
    if area <= 0:
        raise ValueError(f"mp must be positive, got {mp!r}")
    return area


def _snap_by_ratio(area: float, ratio: float) -> tuple[int, int]:
    return _snap(sqrt(area * ratio)), _snap(sqrt(area / ratio))
