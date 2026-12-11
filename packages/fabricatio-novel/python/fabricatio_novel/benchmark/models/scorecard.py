"""The run scorecard: the hard gates a run must satisfy and the card itself.

A gate failure is a binary invariant that sampling noise cannot explain; the
scorecard composes every score model into one artifact, so no measurement is
derived twice and a report reads the dump as-is.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, computed_field

from fabricatio_novel.benchmark.enums import Gate
from fabricatio_novel.benchmark.knobs import benchmark_knobs
from fabricatio_novel.benchmark.models.artifacts import SceneScore, StageArtifact, StoryScore
from fabricatio_novel.benchmark.models.prose import ProseScore, RepetitionScore
from fabricatio_novel.benchmark.models.scores import (
    ChannelScore,
    IntegrityScore,
    LanguageScore,
    MetricValue,
    ProbeScore,
)


class GateFailure(BaseModel):
    """A hard invariant the run violated."""

    model_config = ConfigDict(frozen=True)

    gate: Gate
    detail: str

    @classmethod
    def collect(cls, language: LanguageScore, integrity: IntegrityScore, probes: ProbeScore) -> list[Self]:
        """Collect the hard invariants a run must satisfy."""
        failures: list[Self] = []
        if language.expected_cjk != (language.prose_cjk_ratio >= 0.5):
            failures.append(
                cls(
                    gate=Gate.LANGUAGE,
                    detail=f"outline is {language.outline_cjk_ratio:.0%} CJK but the prose is {language.prose_cjk_ratio:.0%}",
                )
            )
        if integrity.concat_mismatches:
            failures.append(cls(gate=Gate.EXPORT_TEXT, detail="; ".join(integrity.concat_mismatches)))
        if integrity.empty_scenes:
            failures.append(cls(gate=Gate.EMPTY_SCENE, detail=f"scene(s) {integrity.empty_scenes} carry no prose"))
        if probes.gated:
            failures.append(
                cls(
                    gate=Gate.GATED_TERMS,
                    detail="probe terms that must not appear do: "
                    + ", ".join(f"{term}x{count}" for term, count in sorted(probes.gated.items())),
                )
            )
        return failures


LOW_SCENE_RATIO = 0.5


DUPLICATE_WARN = 1


WATCH_WARN_PER_1K = 2.0


class RunScorecard(BaseModel):
    """Everything the benchmark measured about one run."""

    model_config = ConfigDict(frozen=True)

    run: str
    run_dir: str
    scored_at: datetime
    started_at: datetime
    duration_s: float
    plan_fingerprint: str
    prose_fingerprint: str
    stages: dict[str, StageArtifact]

    chapters: int
    stories: list[StoryScore]
    scenes: list[SceneScore]
    scene_count: int
    target_words: int
    prose_words: int
    ratio: float
    scene_ratio_median: float
    scene_ratio_max: float

    repetition: RepetitionScore
    prose: ProseScore
    channel: ChannelScore
    language: LanguageScore
    integrity: IntegrityScore
    probes: ProbeScore

    gates_failed: list[GateFailure]
    warnings: list[str]

    metrics: list[MetricValue] = Field(default_factory=list)
    """Every number the measures reported for this run, in measure order.

    The sections above carry the readings a report prints; this is the flat list behind them, so a
    number a measure reports reaches the artifact without a change here.
    """

    @computed_field
    @property
    def minutes_display(self) -> str:
        """The wall time in minutes as a report prints it."""
        return f"{self.duration_s / 60:.1f}"

    @computed_field
    @property
    def ratio_display(self) -> str:
        """The prose-to-target ratio as a report prints it."""
        return f"{self.ratio:.2f}"

    @computed_field
    @property
    def scene_median_display(self) -> str:
        """The median scene ratio as a report prints it."""
        return f"{self.scene_ratio_median:.2f}"

    @computed_field
    @property
    def scene_max_display(self) -> str:
        """The largest scene ratio as a report prints it."""
        return f"{self.scene_ratio_max:.2f}"

    @property
    def passed(self) -> bool:
        """Whether every hard gate held."""
        return not self.gates_failed

    @property
    def board_row(self) -> tuple[str, ...]:
        """This run's cells on the board table, in column order."""
        return (
            self.run,
            self.minutes_display,
            str(self.scene_count),
            f"{self.ratio_display}x",
            self.repetition.max_echo_display,
            str(len(self.repetition.duplicate_sentences)),
            self.prose.sentences.mean_display,
            self.prose.vocabulary.recycled_display,
            str(self.probes.gated_total),
            self.probes.watch_display,
            "PASS" if self.passed else "FAIL",
        )

    @classmethod
    def warnings_of(cls, scenes: Sequence[SceneScore], repetition: RepetitionScore, probes: ProbeScore) -> list[str]:
        """Collect the soft signals that deserve a look but do not fail a run."""
        notes: list[str] = []
        short = [score for score in scenes if 0 < score.ratio < LOW_SCENE_RATIO]
        if short:
            notes.append(
                "scenes below half their target: " + ", ".join(f"{score.index} ({score.ratio:.2f}x)" for score in short)
            )
        if repetition.loud_echoes:
            notes.append(
                "seam echo: "
                + ", ".join(
                    f"scene {echo.scene}->{echo.next_scene} repeats {echo.overlap:.0%} of its closing stretch"
                    for echo in repetition.loud_echoes
                )
            )
        if len(repetition.duplicate_sentences) >= DUPLICATE_WARN:
            example = repetition.duplicate_sentences[0]
            notes.append(
                f"{len(repetition.duplicate_sentences)} sentence(s) repeated verbatim across scenes, e.g. scene(s) "
                f"{example.scenes}: {example.text[:60]}"
            )
        if repetition.max_pair_overlap > benchmark_knobs().echo_warn:
            notes.append(f"cross-scene {repetition.shingle_size}-gram overlap {repetition.max_pair_overlap:.2%}")
        if probes.watch_per_1k > WATCH_WARN_PER_1K:
            notes.append(f"probe watch rate {probes.watch_per_1k:.2f}/1k chars")
        return notes
