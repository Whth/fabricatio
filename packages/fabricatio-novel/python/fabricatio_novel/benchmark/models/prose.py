"""How the prose is written, measured from the manuscript text alone.

Repetition across scene pairs and seams, sentence rhythm, and character
n-gram vocabulary are all language-neutral, so a Chinese and an English run
go through the same rules and their numbers stay comparable.
"""

import statistics
from collections.abc import Sequence
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, computed_field

from fabricatio_novel.benchmark.knobs import benchmark_knobs, duplicate_min_chars, long_sentence_chars
from fabricatio_novel.benchmark.models.artifacts import SceneRef
from fabricatio_novel.benchmark.models.scores import MetricValue, Tally
from fabricatio_novel.benchmark.text import sentences
from fabricatio_novel.rust import GramTable as ReportedGramTable
from fabricatio_novel.rust import measure_repetition, measure_vocabulary


class BoundaryEcho(BaseModel):
    """A scene seam where the next scene's opening repeats this scene's closing stretch.

    The pipeline strips a *verbatim* prefix a scene re-emits, so what survives here is
    the boundary written twice in slightly different words — the same moment staged at
    the end of one scene and again at the top of the next.
    """

    model_config = ConfigDict(frozen=True)

    scene: int
    next_scene: int
    title: str
    next_title: str
    overlap: float

    @computed_field
    @property
    def overlap_display(self) -> str:
        """The overlap as a report prints it."""
        return f"{self.overlap:.0%}"


class DuplicateSentence(BaseModel):
    """A sentence emitted verbatim in more than one scene."""

    model_config = ConfigDict(frozen=True)

    scenes: list[int]
    text: str


class RepetitionScore(BaseModel):
    """How much the prose repeats itself."""

    model_config = ConfigDict(frozen=True)

    shingle_size: int
    max_pair_overlap: float
    mean_pair_overlap: float
    median_pair_overlap: float = 0.0
    """Half the scene pairs repeat more than this, half less."""
    p90_pair_overlap: float = 0.0
    """The overlap nine pairs in ten stay under."""
    worst_pair_index: int = 0
    """The index of the worst pair: ``0`` is `(0, 1)`, and the pairs run on in run order."""
    loud_pairs: int = 0
    """How many pairs overlap more than the warning threshold."""
    boundary_echoes: list[BoundaryEcho] = Field(default_factory=list)
    loud_echoes: list[BoundaryEcho] = Field(default_factory=list)
    """The seams whose echo exceeds the warning threshold; filled when scoring, so no report re-filters them."""
    max_boundary_echo: float = 0.0
    mean_boundary_echo: float = 0.0
    """The mean echo over every seam."""
    loud_seams: int = 0
    """How many seams echo more than the warning threshold."""
    duplicate_sentences: list[DuplicateSentence] = Field(default_factory=list)
    metrics: list[MetricValue] = Field(default_factory=list, exclude=True)
    """Every number the repetition measure reported; merged into the scorecard's flat metric list."""

    @computed_field
    @property
    def max_echo_display(self) -> str:
        """The worst seam echo as a report prints it."""
        return f"{self.max_boundary_echo:.0%}"

    @computed_field
    @property
    def max_pair_display(self) -> str:
        """The worst cross-scene overlap as a report prints it."""
        return f"{self.max_pair_overlap:.2%}"

    @computed_field
    @property
    def median_pair_display(self) -> str:
        """The middle cross-scene overlap as a report prints it."""
        return f"{self.median_pair_overlap:.2%}"

    @computed_field
    @property
    def p90_pair_display(self) -> str:
        """The overlap nine scene pairs in ten stay under, as a report prints it."""
        return f"{self.p90_pair_overlap:.2%}"

    @classmethod
    def of(cls, refs: Sequence[SceneRef]) -> Self:
        """Measure how much the prose repeats itself: scene pairs, seams and verbatim sentences."""
        knobs = benchmark_knobs()
        proses = [ref.scene.content for ref in refs]
        measured = measure_repetition(proses, knobs)
        echoes = [
            BoundaryEcho(
                scene=refs[index].index,
                next_scene=refs[index + 1].index,
                title=refs[index].scene.title,
                next_title=refs[index + 1].scene.title,
                overlap=echo,
            )
            for index, echo in enumerate(measured.seams)
        ]
        seen: dict[str, list[int]] = {}
        for index, prose in enumerate(proses, start=1):
            for sentence in set(sentences(prose)):
                if len(sentence) >= duplicate_min_chars():
                    seen.setdefault(sentence, []).append(index)
        duplicates = [DuplicateSentence(scenes=scenes, text=text) for text, scenes in seen.items() if len(scenes) > 1]
        return cls(
            shingle_size=knobs.pair_size,
            max_pair_overlap=measured.max_pair,
            mean_pair_overlap=measured.mean_pair,
            median_pair_overlap=measured.median_pair,
            p90_pair_overlap=measured.p90_pair,
            worst_pair_index=measured.worst_pair_index,
            loud_pairs=measured.loud_pairs,
            boundary_echoes=echoes,
            loud_echoes=[echo for echo in echoes if echo.overlap > knobs.echo_warn],
            max_boundary_echo=measured.max_seam,
            mean_boundary_echo=measured.mean_seam,
            loud_seams=measured.loud_seams,
            duplicate_sentences=duplicates,
            metrics=MetricValue.collect(measured.metrics()),
        )


class SentenceScore(BaseModel):
    """How long a run's sentences are and how much their lengths vary."""

    model_config = ConfigDict(frozen=True)

    count: int = 0
    mean_chars: float = 0.0
    median_chars: float = 0.0
    max_chars: int = 0
    variation: float = 0.0
    """The coefficient of variation (stdev / mean): how much long and short sentences mix."""
    long_ratio: float = 0.0
    """The share of sentences at or above the long-sentence threshold."""

    @classmethod
    def of(cls, text: str) -> Self:
        """Measure the sentence lengths of the composed prose.

        A sentence's length is its character count, the ender that closes it
        included; the splitter already collapsed every whitespace run to a single
        space, so an English word gap counts once and Chinese and English runs are
        counted by the same rule.
        """
        lengths = [len(sentence) for sentence in sentences(text)]
        mean = statistics.fmean(lengths) if lengths else 0.0
        return cls(
            count=len(lengths),
            mean_chars=mean,
            median_chars=statistics.median(lengths) if lengths else 0.0,
            max_chars=max(lengths, default=0),
            variation=statistics.pstdev(lengths) / mean if mean else 0.0,
            long_ratio=(
                sum(1 for length in lengths if length >= long_sentence_chars()) / len(lengths) if lengths else 0.0
            ),
        )

    @computed_field
    @property
    def mean_display(self) -> str:
        """The mean sentence length as a report prints it."""
        return f"{self.mean_chars:.1f}"

    @computed_field
    @property
    def median_display(self) -> str:
        """The median sentence length as a report prints it."""
        return f"{self.median_chars:.1f}"

    @computed_field
    @property
    def variation_display(self) -> str:
        """The length variation as a report prints it."""
        return f"{self.variation:.2f}"

    @computed_field
    @property
    def long_display(self) -> str:
        """The long-sentence share as a report prints it."""
        return f"{self.long_ratio:.0%}"


class GramTable(BaseModel):
    """The n-gram counts of one size and the grams a report names for it."""

    model_config = ConfigDict(frozen=True)

    size: int = 0
    """How many characters one n-gram of this size spans."""

    grams: int = 0
    """How many n-grams of this size the composed prose holds."""

    distinct: int = 0
    """How many of those n-grams are distinct."""

    repeated: int = 0
    """How many distinct n-grams occur more than once."""

    share: float = 0.0
    """How much of the distinct vocabulary this size repeats at all."""

    top: list[Tally] = Field(default_factory=list)
    """The most frequent n-grams of this size, ties in code point order; for reading, not for comparing."""

    @classmethod
    def of(cls, measured: ReportedGramTable) -> Self:
        """Read one size's table from the measure that reported it."""
        return cls(
            size=measured.size,
            grams=measured.grams,
            distinct=measured.distinct,
            repeated=measured.repeated,
            share=measured.share,
            top=[Tally(text=gram, count=count) for gram, count in measured.tops],
        )

    @computed_field
    @property
    def share_display(self) -> str:
        """How much of this size's distinct vocabulary repeats, as a report prints it."""
        return f"{self.share:.0%}"


class VocabularyScore(BaseModel):
    """How much short vocabulary the run recycles.

    Measured in character n-grams: unlike a word count this needs no word
    boundaries and no stopword list, so Chinese and English runs go through the
    same rule and the number stays a relative signal between runs of one corpus.
    Calibration against audited runs is why the compared number counts repeats
    *inside* a window rather than over the whole manuscript: over the whole
    manuscript the value mostly tracks the run's length, inside a window it moves
    with the prose (measured 82..106 per 1000 across one corpus).
    """

    model_config = ConfigDict(frozen=True)

    gram_size: int = 0
    """How many characters one n-gram spans."""

    grams: int = 0
    """How many n-grams the composed prose holds."""

    window_grams: int = 0
    """How many n-grams one measurement window holds."""

    recycled_per_1k: float = 0.0
    """The mean number of n-grams per 1000 that repeat inside their own window."""

    distinct_grams: int = 0
    """How many of those n-grams are distinct."""

    repeated_grams: int = 0
    """How many distinct n-grams occur more than once."""

    repeat_share: float = 0.0
    """How much of the distinct vocabulary the prose repeats at all."""

    windows: int = 0
    """How many windows the rate was measured over."""

    tables: list[GramTable] = Field(default_factory=list)
    """One table per n-gram size from 1 to 6, each naming its most frequent grams; for reading, not for comparing."""

    metrics: list[MetricValue] = Field(default_factory=list, exclude=True)
    """Every number the vocabulary measure reported; merged into the scorecard's flat metric list."""

    @classmethod
    def of(cls, text: str) -> Self:
        """Measure the n-gram vocabulary of the composed prose, one window at a time."""
        knobs = benchmark_knobs()
        measured = measure_vocabulary(text, knobs)
        return cls(
            gram_size=measured.size,
            grams=measured.grams,
            window_grams=knobs.vocab_window,
            recycled_per_1k=measured.recycled_per_1k,
            distinct_grams=measured.distinct,
            repeated_grams=measured.repeated,
            repeat_share=measured.repeat_share,
            windows=measured.windows,
            tables=[GramTable.of(table) for table in measured.tables],
            metrics=MetricValue.collect(measured.metrics()),
        )

    @computed_field
    @property
    def recycled_display(self) -> str:
        """The recycled n-gram rate as a report prints it."""
        return f"{self.recycled_per_1k:.1f}"

    @computed_field
    @property
    def repeat_share_display(self) -> str:
        """How much of the distinct vocabulary repeats, as a report prints it."""
        return f"{self.repeat_share:.0%}"


class ProseScore(BaseModel):
    """How the prose is written: sentence rhythm and vocabulary repeats.

    Both measures stay language-neutral: sentences are split at the enders both
    scripts share and counted in characters, and the vocabulary is character
    n-grams, so nothing here needs to know which language the run is in.
    """

    model_config = ConfigDict(frozen=True)

    sentences: SentenceScore = Field(default_factory=SentenceScore)
    vocabulary: VocabularyScore = Field(default_factory=VocabularyScore)

    @classmethod
    def of(cls, text: str) -> Self:
        """Measure the composed prose of a run."""
        return cls(sentences=SentenceScore.of(text), vocabulary=VocabularyScore.of(text))
